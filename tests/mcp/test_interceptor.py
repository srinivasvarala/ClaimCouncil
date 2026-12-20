import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from mcp_servers.gateway_interceptor.handler import TokenError, transform, verify_user_token

ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TEST"
CLIENT = "ui-client-id"


@pytest.fixture(scope="module")
def keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048), rsa.generate_private_key(
        public_exponent=65537, key_size=2048
    )


def token(key, **over):
    claims = {
        "sub": "claimant-001",
        "iss": ISSUER,
        "client_id": CLIENT,
        "token_use": "access",
        "cognito:groups": ["claimant"],
        "exp": int(time.time()) + 600,
    } | over
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


def resolver(key):
    pub = key.public_key()
    return lambda _tok: pub


def make_event(tool, args, headers=None, method="tools/call"):
    return {
        "interceptorInputVersion": "1.0",
        "mcp": {
            "gatewayRequest": {
                "headers": headers or {},
                "body": {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": method,
                    "params": {"name": f"claims-system___{tool}", "arguments": args},
                },
            }
        },
    }


def run(event, key):
    return transform(event, key_resolver=resolver(key), issuer=ISSUER, client_id=CLIENT)


def sent_args(out):
    return out["mcp"]["transformedGatewayRequest"]["body"]["params"]["arguments"]


def test_valid_token_injects_verified_identity(keys):
    good, _ = keys
    out = run(make_event("get_claim", {"claim_id": "C-1"}, {"X-User-Token": token(good)}), good)
    assert sent_args(out) == {
        "claim_id": "C-1",
        "acting_user": {"sub": "claimant-001", "groups": ["claimant"]},
    }


def test_forged_acting_user_is_overwritten(keys):
    good, _ = keys
    forged = {"claim_id": "C-1", "acting_user": {"sub": "x", "groups": ["senior_adjuster"]}}
    out = run(make_event("get_claim", forged, {"x-user-token": "Bearer " + token(good)}), good)
    assert sent_args(out)["acting_user"] == {"sub": "claimant-001", "groups": ["claimant"]}


def test_forged_acting_user_without_token_is_denied(keys):
    good, _ = keys
    forged = {"claim_id": "C-1", "acting_user": {"sub": "x", "groups": ["senior_adjuster"]}}
    out = run(make_event("get_claim", forged), good)
    assert "transformedGatewayRequest" not in out["mcp"]
    assert out["mcp"]["transformedGatewayResponse"]["body"]["error"]["code"] == -32001
    assert out["mcp"]["transformedGatewayResponse"]["body"]["id"] == 7


@pytest.mark.parametrize(
    "over",
    [
        {"exp": int(time.time()) - 10},
        {"client_id": "other-client"},
        {"token_use": "id"},
        {"iss": "https://evil.example.com"},
        {"exp": None},
    ],
)
def test_bad_tokens_are_denied_for_user_tools(keys, over):
    good, _ = keys
    out = run(make_event("issue_payment", {}, {"X-User-Token": token(good, **over)}), good)
    assert "transformedGatewayResponse" in out["mcp"]


def test_token_signed_by_another_key_is_denied(keys):
    good, evil = keys
    out = run(make_event("get_claim", {}, {"X-User-Token": token(evil)}), good)
    assert "transformedGatewayResponse" in out["mcp"]


def test_alg_none_token_is_denied(keys):
    good, _ = keys
    unsigned = jwt.encode(
        {"sub": "a", "iss": ISSUER, "exp": int(time.time()) + 60}, None, algorithm="none"
    )
    out = run(make_event("get_claim", {}, {"X-User-Token": unsigned}), good)
    assert "transformedGatewayResponse" in out["mcp"]


def test_fraud_tools_pass_without_a_user_but_identity_is_stripped(keys):
    good, _ = keys
    args = {"claimant_sub": "c1", "acting_user": {"sub": "x", "groups": ["siu"]}}
    out = run(make_event("claim_history", args), good)
    assert sent_args(out) == {"claimant_sub": "c1"}


def test_non_tool_calls_pass_through_unchanged(keys):
    good, _ = keys
    event = make_event("x", {}, method="tools/list")
    out = run(event, good)
    assert out["mcp"]["transformedGatewayRequest"]["body"]["method"] == "tools/list"


def test_verify_raises_token_error(keys):
    good, _ = keys
    with pytest.raises(TokenError):
        verify_user_token("garbage", key_resolver=resolver(good), issuer=ISSUER, client_id=CLIENT)


def test_acting_user_is_not_injected_into_tools_that_do_not_declare_it(keys):
    good, _ = keys
    event = make_event("x", {"property_type": "contents", "amount": 1})
    event["mcp"]["gatewayRequest"]["body"]["params"]["name"] = "valuation___depreciate"
    event["mcp"]["gatewayRequest"]["headers"] = {"X-User-Token": token(good)}
    out = run(event, good)
    assert sent_args(out) == {"property_type": "contents", "amount": 1}


def test_a_forged_acting_user_is_stripped_even_for_undeclared_tools(keys):
    good, _ = keys
    event = make_event("x", {"amount": 1, "acting_user": {"sub": "evil", "groups": ["siu"]}})
    event["mcp"]["gatewayRequest"]["body"]["params"]["name"] = "valuation___depreciate"
    assert "acting_user" not in sent_args(run(event, good))
