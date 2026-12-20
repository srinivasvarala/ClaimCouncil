import json

import httpx
import pytest

from agents.shared import gateway as gw


def _rpc(text=None, error=None, is_error=False):
    if error:
        return {"jsonrpc": "2.0", "id": 1, "error": error}
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": text}], "isError": is_error},
    }


def test_parse_ok_denied_and_raw():
    ok = gw.parse_response(200, _rpc(json.dumps({"ok": True, "data": {"a": 1}})))
    assert ok == gw.ToolOk({"a": 1})
    no = gw.parse_response(
        200, _rpc(json.dumps({"ok": False, "error": "forbidden", "message": "m"}))
    )
    assert no == gw.ToolDenied("forbidden", "m", "tool")
    assert gw.parse_response(200, _rpc(json.dumps({"estimated_cost": 5}))) == gw.ToolOk(
        {"estimated_cost": 5}
    )


def test_parse_cedar_interceptor_and_auth_denials():
    cedar = gw.parse_response(
        200, _rpc(error={"code": -32002, "message": "Tool Execution Denied: x"})
    )
    assert isinstance(cedar, gw.ToolDenied) and cedar.source == "cedar"
    icp = gw.parse_response(
        200, _rpc(error={"code": -32001, "message": "verified user identity required"})
    )
    assert isinstance(icp, gw.ToolDenied) and icp.source == "interceptor"
    assert isinstance(gw.parse_response(403, {}), gw.ToolDenied)
    assert isinstance(gw.parse_response(401, {}), gw.ToolDenied)


@pytest.mark.parametrize(
    "status,body",
    [
        (200, {}),
        (200, {"result": {"content": []}}),
        (200, _rpc("not json")),
        (200, _rpc("{}", is_error=True)),
        (500, {}),
    ],
)
def test_unparseable_fails_closed(status, body):
    assert isinstance(gw.parse_response(status, body), gw.ToolFailure)


def _client(handler, **kw):
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return gw.GatewayClient(
        "https://gw.example/mcp", lambda: "M2M", "USER", http=http, backoff=0, **kw
    )


def test_headers_and_acting_user_is_stripped():
    seen = {}

    def handler(request):
        seen["h"], seen["body"] = request.headers, json.loads(request.content)
        return httpx.Response(200, json=_rpc(json.dumps({"ok": True, "data": 1})))

    out = _client(handler).call(gw.GET_CLAIM, {"claim_id": "C-1", "acting_user": {"sub": "evil"}})
    assert out == gw.ToolOk(1)
    assert seen["h"]["authorization"] == "Bearer M2M" and seen["h"]["x-user-token"] == "USER"
    assert seen["body"]["params"] == {"name": gw.GET_CLAIM, "arguments": {"claim_id": "C-1"}}


def test_denials_are_never_retried_but_transport_errors_are():
    calls = {"n": 0}

    def denied(request):
        calls["n"] += 1
        return httpx.Response(
            200, json=_rpc(error={"code": -32002, "message": "Tool Execution Denied"})
        )

    assert isinstance(_client(denied).call(gw.ISSUE_PAYMENT, {}), gw.ToolDenied)
    assert calls["n"] == 1

    calls["n"] = 0

    def flaky(request):
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ConnectError("boom")
        return httpx.Response(200, json=_rpc(json.dumps({"ok": True, "data": "fine"})))

    assert _client(flaky).call(gw.GET_CLAIM, {}) == gw.ToolOk("fine")
    assert calls["n"] == 3

    calls["n"] = 0
    assert isinstance(
        _client(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))).call("t"), gw.ToolFailure
    )


def test_unwrap_raises_for_denial_and_repr_hides_user_token():
    with pytest.raises(gw.GatewayError) as err:
        gw.unwrap(gw.ToolDenied("forbidden", "m", "tool"))
    assert err.value.denied
    assert "USER" not in repr(_client(lambda r: None))


def test_null_arguments_are_not_sent():
    seen = {}

    def handler(request):
        seen["args"] = json.loads(request.content)["params"]["arguments"]
        return httpx.Response(200, json=_rpc(json.dumps({"ok": True, "data": 1})))

    _client(handler).call(gw.RECORD_APPROVAL, {"claim_id": "C-1", "note": None})
    assert seen["args"] == {"claim_id": "C-1"}
