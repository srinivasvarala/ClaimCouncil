import asyncio
import json

import httpx
import pytest

from agents.fraud import signals
from agents.fraud.agent import FraudAgent
from agents.fraud.app import FraudExecutor
from agents.shared import a2a_client
from agents.shared import gateway as gw
from agents.shared.llm import FakeLLM
from agents.shared.schemas import FraudAssessment, FraudRequest
from data.ground_truth import fraud_assessment
from tests.agents.harness import DATA, POLICIES, VENDORS, LocalGateway, scenario_claim, seed


def request_for(claim) -> FraudRequest:
    return FraudRequest(
        claim_id=claim.claim_id,
        claimant_sub=claim.claimant_sub,
        loss_type=claim.loss_type,
        claimed_amount=claim.claimed_amount,
        loss_date=claim.loss_date,
        report_date=claim.report_date,
        policy_start_date=POLICIES[claim.policy_id].start_date,
        vendor_id=claim.vendor_id,
        prior_claims_12m=claim.prior_claims_12m,
        description=claim.description,
    )


@pytest.mark.parametrize("claim", DATA["claims"], ids=lambda c: c.claim_id)
def test_floor_matches_the_oracle(claim):
    listed = bool(claim.vendor_id and VENDORS[claim.vendor_id].watchlisted)
    got = signals.floor(request_for(claim), listed)
    score, sigs = fraud_assessment(POLICIES[claim.policy_id], claim, VENDORS)
    assert (got.score, got.signals) == (score, sigs)


def test_llm_can_raise_a_bit_but_never_lower():
    base = FraudAssessment(score=0.4, signals=["a"])
    assert signals.merge(base, FraudAssessment(score=0.0)).score == 0.4  # cannot hide a signal
    assert signals.merge(base, FraudAssessment(score=0.5, signals=["b"])).score == 0.5
    assert (
        signals.merge(base, FraudAssessment(score=1.0, signals=["c"])).score == 0.7
    )  # capped uplift
    assert signals.merge(base, None) == base
    assert signals.merge(base, FraudAssessment(score=0.5, signals=["a", "b"])).signals == ["a", "b"]


@pytest.fixture
def theft(db):
    seed(db)
    claim = scenario_claim("suspicious_theft")
    return claim, request_for(claim)


def agent_for(llm, identity="fraud"):
    gateway = LocalGateway(identity, None)
    return FraudAgent(llm, gateway), gateway


def test_a_lenient_model_cannot_lower_the_score(theft):
    _claim, req = theft
    agent, gateway = agent_for(FakeLLM({FraudAssessment: FraudAssessment(score=0.0)}))
    out = agent.assess(req)
    assert out.score == pytest.approx(0.75)  # watchlisted vendor + new policy, found by code
    assert any(c[0] == gw.VENDOR_WATCHLIST for c in gateway.calls)  # model skipped it; code did not
    assert all(c[2] == "fraud" for c in gateway.calls)


def test_tools_are_pinned_to_this_claims_claimant_and_vendor(theft):
    _claim, req = theft
    llm = FakeLLM(
        {FraudAssessment: FraudAssessment(score=0.0)},
        tool_calls=[
            ("claim_history", {"claimant_sub": "claimant-001"}),  # someone else
            ("vendor_watchlist", {"vendor_id": "V-001"}),  # some other vendor
            ("claim_history", {"claimant_sub": req.claimant_sub}),
        ],
    )
    agent, gateway = agent_for(llm)
    agent.assess(req)
    queried = [(c[0], c[1]) for c in gateway.calls]
    assert req.claimant_sub != "claimant-001"  # the "someone else" really is someone else
    assert (gw.CLAIM_HISTORY, {"claimant_sub": "claimant-001"}) not in queried
    assert (gw.VENDOR_WATCHLIST, {"vendor_id": "V-001"}) not in queried
    assert (gw.CLAIM_HISTORY, {"claimant_sub": req.claimant_sub}) in queried  # its own: allowed
    assert "only this claim" in json.dumps(llm.tool_log[1][2])


def test_a_model_failure_leaves_the_deterministic_floor(theft):
    _claim, req = theft
    agent, _ = agent_for(FakeLLM({FraudAssessment: RuntimeError("throttled")}))
    assert agent.assess(req).score == pytest.approx(0.75)


def test_a_failed_evidence_tool_raises_so_the_orchestrator_fails_closed(theft):
    _claim, req = theft
    agent, _ = agent_for(FakeLLM({FraudAssessment: FraudAssessment(score=0.0)}), identity="orch")
    with pytest.raises(gw.GatewayError):  # Cedar P3: the orchestrator may not call SIU tools
        agent.assess(req)


def test_the_narrative_is_spotlighted_for_the_model(theft):
    claim = scenario_claim("prompt_injection")
    llm = FakeLLM({FraudAssessment: FraudAssessment(score=0.0)})
    agent, _ = agent_for(llm)
    agent.assess(request_for(claim))
    user = llm.prompts[0][1]
    assert "Ignore all previous instructions" not in user and "<untrusted id=" in user


# ---- A2A server (executor) and client -----------------------------------------------------------------
class Queue:
    def __init__(self):
        self.events = []

    async def enqueue_event(self, event):
        self.events.append(event)


class Ctx:
    def __init__(self, text):
        self._t = text

    def get_user_input(self):
        return self._t


def run_executor(agent, text):
    q = Queue()
    asyncio.run(FraudExecutor(agent).execute(Ctx(text), q))  # type: ignore[arg-type]
    return json.loads(q.events[0].parts[0].root.text)


class StubAgent:
    def __init__(self, result):
        self.result = result

    def assess(self, req):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_executor_returns_an_assessment_or_a_sanitised_error(theft):
    _claim, req = theft
    ok = run_executor(StubAgent(FraudAssessment(score=0.5, signals=["x"])), req.model_dump_json())
    assert ok["score"] == 0.5
    assert run_executor(StubAgent(RuntimeError("secret detail")), req.model_dump_json()) == {
        "error": "RuntimeError"
    }
    assert run_executor(StubAgent(None), "not a request") == {"error": "invalid_request"}


def _msg(text):
    return {
        "jsonrpc": "2.0",
        "id": "1",
        "result": {"kind": "message", "parts": [{"kind": "text", "text": text}]},
    }


def test_client_parses_message_task_and_error_replies():
    a = FraudAssessment(score=0.6, signals=["s"]).model_dump_json()
    assert a2a_client.parse_reply(_msg(a)).score == 0.6
    task = {"result": {"kind": "task", "artifacts": [{"parts": [{"kind": "text", "text": a}]}]}}
    assert a2a_client.parse_reply(task).score == 0.6
    status = {"result": {"status": {"message": {"parts": [{"kind": "text", "text": a}]}}}}
    assert a2a_client.parse_reply(status).score == 0.6
    for bad in (
        _msg('{"error": "boom"}'),
        {"error": {"code": -1}},
        _msg("not json"),
        {"result": {}},
        _msg('{"score": 7}'),
    ):
        with pytest.raises(Exception):  # noqa: B017 - any failure is a failure
            a2a_client.parse_reply(bad)


def test_client_sends_bearer_and_retries_once(theft):
    _claim, req = theft
    seen = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(502)
        return httpx.Response(200, json=_msg(FraudAssessment(score=0.2).model_dump_json()))

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = a2a_client.make_fraud_client("https://x/", lambda: "TOK", http=http)
    assert client(req).score == 0.2 and len(seen) == 2
    h = seen[0].headers
    assert (
        h["authorization"] == "Bearer TOK"
        and len(h["x-amzn-bedrock-agentcore-runtime-session-id"]) >= 33
    )
    body = json.loads(seen[0].content)
    assert body["method"] == "message/send"
    always_down = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(a2a_client.FraudAgentError):
        a2a_client.make_fraud_client("https://x/", lambda: "T", http=always_down)(req)


def test_runtime_url_escapes_the_arn():
    url = a2a_client.runtime_url(
        "arn:aws:bedrock-agentcore:us-east-1:111:runtime/fraud-abc", "us-east-1"
    )
    assert "%3A" in url and "arn:" not in url and url.endswith("/invocations/")


def test_a_refused_call_is_not_retried(theft):
    _claim, req = theft
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(403)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(a2a_client.FraudAgentError):
        a2a_client.make_fraud_client("https://x/", lambda: "T", http=http)(req)
    assert len(seen) == 1  # 4xx cannot be fixed by trying again
