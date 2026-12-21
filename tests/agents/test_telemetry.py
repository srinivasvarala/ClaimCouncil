"""Tracing (spec 4.8): one trace per request with node, tool and guardrail spans, ids and numbers
as attributes, and never claim text. Uses an in-memory exporter; no AWS."""

import httpx
import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agents.shared import gateway as gw
from agents.shared import telemetry
from agents.shared.guardrail import BedrockGuardrail
from evals.harness import Service, claimant, scenario_claim, seed
from tests.mcp.conftest import db  # noqa: F401

EXPORTER = InMemorySpanExporter()
_provider = TracerProvider()
_provider.add_span_processor(SimpleSpanProcessor(EXPORTER))
trace.set_tracer_provider(_provider)


@pytest.fixture(autouse=True)
def clear():
    EXPORTER.clear()


def test_a_claim_is_one_trace_with_a_span_per_node_and_no_claim_text(db):  # noqa: F811
    seed(db)
    claim = scenario_claim("burst_pipe_covered")
    out = Service(claim).call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert out["status"] == "completed"
    spans = EXPORTER.get_finished_spans()
    names = {s.name for s in spans}
    assert {
        "claim.request",
        "node.intake",
        "node.coverage",
        "node.fraud",
        "node.valuation",
    } <= names
    assert {"node.adjudicate", "node.commit_decision", "node.pay_or_close", "node.comms"} <= names
    assert len({s.context.trace_id for s in spans}) == 1  # one trace per claim request
    root = next(s for s in spans if s.name == "claim.request")
    assert root.attributes["claim.id"] == claim.claim_id
    assert root.attributes["decision.value"] == "APPROVE"
    assert root.attributes["claim.outcome"] == "PAID"
    adjudicate = next(s for s in spans if s.name == "node.adjudicate")
    assert adjudicate.attributes["decision.value"] == "APPROVE"
    # Privacy: attributes are ids, codes and numbers; the narrative never appears in any of them.
    values = [v for s in spans for v in (s.attributes or {}).values()]
    assert all(not isinstance(v, str) or len(v) <= telemetry.MAX_ATTR_CHARS for v in values)
    assert not any(claim.description[:30] in str(v) for v in values)


def test_a_review_pause_is_not_recorded_as_an_error(db):  # noqa: F811
    seed(db)
    claim = scenario_claim("suspicious_theft")
    out = Service(claim).call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert out["status"] == "pending_review"
    review = [s for s in EXPORTER.get_finished_spans() if s.name == "node.human_review"]
    assert review and all(s.status.is_ok or s.status.status_code.name == "UNSET" for s in review)


def test_a_denied_tool_call_records_the_policy_decision_not_the_data():
    def handler(_req):
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32002, "message": "Tool Execution Denied"},
            },
        )

    client = gw.GatewayClient(
        "https://gw.example/mcp",
        lambda: "t",
        "user-token",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    result = client.call(gw.ISSUE_PAYMENT, {"claim_id": "C-1"})
    assert isinstance(result, gw.ToolDenied)
    sp = next(s for s in EXPORTER.get_finished_spans() if s.name == "tool.issue_payment")
    assert sp.attributes["tool.name"] == gw.ISSUE_PAYMENT
    assert (sp.attributes["policy.decision"], sp.attributes["policy.source"]) == ("deny", "cedar")
    assert "user-token" not in str(dict(sp.attributes))


def test_a_guardrail_call_records_the_action_not_the_text():
    class Client:
        def apply_guardrail(self, **_):
            return {"action": "NONE", "assessments": [], "outputs": []}

    BedrockGuardrail("g-1", "3", client=Client()).screen_input("my secret narrative about a fire")
    sp = next(s for s in EXPORTER.get_finished_spans() if s.name == "guardrail.apply")
    assert dict(sp.attributes) == {"guardrail.source": "INPUT", "guardrail.action": "NONE"}


def test_safe_attrs_drops_prose_and_unsupported_types():
    assert telemetry.safe_attrs({"a": "x" * 200, "b": {"k": 1}, "c": 2, "d": None, "e": "ok"}) == {
        "c": 2,
        "e": "ok",
    }


def test_feedback_is_a_span_on_the_claims_session_with_codes_only(db):  # noqa: F811
    seed(db)
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    EXPORTER.clear()
    svc.call(
        {"action": "feedback", "thread_id": out["thread_id"], "value": "down", "reason": "slow"},
        claimant(claim),
    )
    spans = EXPORTER.get_finished_spans()
    vote = next(s for s in spans if s.name == "claim.feedback")
    assert dict(vote.attributes) == {
        "claim.id": claim.claim_id,
        "session.id": out["thread_id"],
        "feedback.value": "down",
        "feedback.score": -1,
        "feedback.reason": "slow",
        "feedback.role": "claimant",
    }
    root = next(s for s in spans if s.name == "claim.request")
    assert vote.parent.span_id == root.context.span_id  # nests under the request
