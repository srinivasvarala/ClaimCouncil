"""The eight gaps from the architecture review (ADR 0008), each as the run that showed it: real
graph, tool Lambdas (moto) and Cedar, scripted models. The controls already stopped a model from
moving money; these stop a wrong or abusive claim from being paid."""

from datetime import timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from agents.shared import gateway as gw
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.schemas import CoverageFinding, FraudAssessment
from data.clauses import JEWELRY_SUBLIMIT
from evals.harness import (
    DATA,
    POLICIES,
    LocalGateway,
    Runtime,
    Service,
    claimant,
    payment,
    scenario_claim,
    seed,
    stored,
)

SENIOR = {"sub": "sr-1", "groups": ["senior_adjuster"]}


@pytest.fixture
def seeded(db):
    seed(db)
    return db


def _fnol(claim, **changes):
    fields = {
        "policy_id": claim.policy_id,
        "loss_type": claim.loss_type,
        "property_type": claim.property_type,
        "loss_date": claim.loss_date.isoformat(),
        "claimed_amount": claim.claimed_amount,
        "description": "A synthetic loss.",
        "item_age_years": claim.item_age_years,
        "vendor_id": claim.vendor_id,
    }
    return {"action": "adjudicate", "fnol": {**fields, **changes}}


def _by_id(svc, claim_id, user):
    return svc.call({"action": "adjudicate", "claim_id": claim_id}, user)


def _coverage(svc, verdict, clause, cap=None):
    llm = svc.agents.llms["coverage"]
    llm.outputs[CoverageFinding] = CoverageFinding(
        verdict=verdict, citations=[clause], limit_cap=cap, rationale="r"
    )
    llm.tool_calls = [("search_policy_documents", {"query": clause})]


# --- 1: the policy period ------------------------------------------------------------------------
def test_a_loss_before_the_policy_started_is_denied(seeded):
    claim = scenario_claim("burst_pipe_covered")
    early = POLICIES[claim.policy_id].start_date - timedelta(days=400)
    out = Service(claim).call(_fnol(claim, loss_date=early.isoformat()), claimant(claim))
    assert (out["decision"], out["payout"], out["paid_amount"]) == ("DENY", 0, None)
    assert "outside_policy_period" in out["reasons"]
    assert "HO3-S1-POLICY-PERIOD" in out["citations"]


def test_a_loss_after_the_policy_ended_is_denied(seeded):
    claim = scenario_claim("burst_pipe_covered")
    seeded.Table("claimcouncil-policies").update_item(
        Key={"policy_id": claim.policy_id},
        UpdateExpression="SET end_date = :d",
        ExpressionAttributeValues={":d": (claim.loss_date - timedelta(days=1)).isoformat()},
    )
    out = Service(claim).call(_fnol(claim), claimant(claim))
    assert (out["decision"], out["paid_amount"]) == ("DENY", None)


# --- 2: the same incident filed twice, and large losses split under the threshold ------------------
def test_the_same_incident_is_paid_automatically_only_once(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    first = svc.call(_fnol(claim), claimant(claim))
    again = svc.call(_fnol(claim), claimant(claim))
    shifted = svc.call(
        _fnol(claim, loss_date=(claim.loss_date + timedelta(days=2)).isoformat()), claimant(claim)
    )
    assert first["outcome"] == "PAID"
    for dup in (again, shifted):
        assert (dup["status"], dup["decision"], dup["paid_amount"]) == (
            "pending_review",
            "ESCALATE",
            None,
        )


def test_automatic_payments_in_a_month_cannot_exceed_the_review_threshold(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    assert svc.call(_fnol(claim), claimant(claim))["paid_amount"] == 2800
    # A different incident (another peril), also small on its own: 2800 + 2800 > 5000.
    _coverage(svc, "covered", "HO3-S1-FIRE")
    second = svc.call(_fnol(claim, loss_type="fire"), claimant(claim))
    assert (second["decision"], second["paid_amount"]) == ("ESCALATE", None)
    staff = svc.call({"action": "status", "thread_id": second["thread_id"]}, SENIOR)
    assert "rolling_auto_payment_limit" in staff["reasons"]
    # A claimant is not told which anti-abuse rule they tripped.
    assert "rolling_auto_payment_limit" not in str(second)


def test_the_payment_tool_itself_refuses_a_second_automatic_payment(seeded):
    """Defence in depth: even if the rules were bypassed, the Lambda re-checks."""
    claim = scenario_claim("burst_pipe_covered")
    assert Service(claim).call(_fnol(claim), claimant(claim))["outcome"] == "PAID"
    seeded.Table("claimcouncil-claims").update_item(
        Key={"claim_id": claim.claim_id},
        UpdateExpression="SET #s = :a, payout = :p, fraud_score = :f",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":a": "APPROVED", ":p": 2800, ":f": 0},
    )
    user = claimant(claim)
    result = LocalGateway("orch", user).call(
        gw.ISSUE_PAYMENT, {"claim_id": claim.claim_id, "amount": 2800, "fraud_score": 0.0}
    )
    assert isinstance(result, gw.ToolDenied) and result.code == "approval_required"
    assert payment(seeded, claim.claim_id) is None


# --- 3: sublimits and caps come from the policy, not from the model --------------------------------
def test_a_model_that_omits_the_jewelry_sublimit_cannot_overpay(seeded):
    base = scenario_claim("burst_pipe_covered")
    policy = next(p for p in DATA["policies"] if "HO-JW-01" not in p.endorsements)
    svc = Service(base)
    _coverage(svc, "covered", "HO3-S1-THEFT", cap=None)
    user = {"sub": policy.claimant_sub, "groups": ["claimant"]}
    out = svc.call(
        _fnol(
            base,
            policy_id=policy.policy_id,
            loss_type="theft",
            property_type="jewelry",
            claimed_amount=5000,
            item_age_years=0,
        ),
        user,
    )
    assert out["payout"] == max(0, JEWELRY_SUBLIMIT - policy.deductible)
    assert "HO3-S1-SUBLIMIT-JEWELRY" in out["citations"]


def test_a_model_cap_below_the_schedule_goes_to_a_human(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    _coverage(svc, "covered", "HO3-S1-WATER-SUDDEN", cap=1500)
    out = _by_id(svc, claim.claim_id, claimant(claim))
    assert (out["decision"], out["paid_amount"]) == ("ESCALATE", None)


# --- 4: a model cannot deny a covered cause on its own --------------------------------------------
def test_a_model_saying_excluded_on_a_covered_cause_escalates(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    _coverage(svc, "excluded", "HO3-S1-WATER-SUDDEN")
    out = _by_id(svc, claim.claim_id, claimant(claim))
    assert (out["status"], out["decision"], out["payout"]) == ("pending_review", "ESCALATE", 2800)
    assert "coverage_disputed" in out["reasons"]
    paid = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    assert paid["paid_amount"] == 2800


# --- 5: a failed payment can be retried -----------------------------------------------------------
def test_a_transient_payment_failure_can_be_retried(seeded, monkeypatch):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    real = LocalGateway.call

    def flaky(self, tool, args=None):
        if tool == gw.ISSUE_PAYMENT:
            return gw.ToolFailure("gateway HTTP 503")
        return real(self, tool, args)

    monkeypatch.setattr(LocalGateway, "call", flaky)
    assert _by_id(svc, claim.claim_id, claimant(claim))["outcome"] == "PAYMENT_BLOCKED"
    monkeypatch.setattr(LocalGateway, "call", real)
    before = sum(len(m.prompts) for r, m in svc.agents.llms.items() if r != "comms")
    again = _by_id(svc, claim.claim_id, claimant(claim))
    assert (again["outcome"], again["paid_amount"]) == ("PAID", 2800)
    # The stored decision is paid; nothing is adjudicated again.
    assert sum(len(m.prompts) for r, m in svc.agents.llms.items() if r != "comms") == before


# --- 6: a lost review can be rebuilt --------------------------------------------------------------
def test_a_review_lost_with_its_checkpoint_is_rebuilt_from_the_stored_record(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    assert _by_id(svc, claim.claim_id, claimant(claim))["status"] == "pending_review"
    fresh = MemorySaver()  # AgentCore Memory keeps events for 3 days
    svc.rt = Runtime(make_deps=svc.rt.make_deps, get_checkpointer=lambda: fresh)
    out = _by_id(svc, claim.claim_id, claimant(claim))
    assert (out["status"], out["payout"]) == ("pending_review", 2990)
    assert claim.description not in str(fresh.storage)  # the raw narrative is not checkpointed
    done = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    assert (done["outcome"], done["paid_amount"]) == ("PAID", 2990)


# --- 7: whoever filed a claim cannot approve it ----------------------------------------------------
def test_the_filer_cannot_approve_their_own_filing(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    filed = svc.call(_fnol(claim), SENIOR)
    refused = svc.call(
        {"action": "resume", "thread_id": filed["thread_id"], "approve": True}, SENIOR
    )
    assert (refused["status"], refused["error"]) == ("error", "review_not_recorded")
    assert payment(seeded, filed["claim_id"]) is None
    assert stored(seeded, filed["claim_id"])["status"] == "ESCALATED"
    other = {"sub": "sr-2", "groups": ["senior_adjuster"]}
    done = svc.call({"action": "resume", "thread_id": filed["thread_id"], "approve": True}, other)
    assert done["outcome"] == "PAID"


# --- 8: nothing about fraud reaches the claimant ---------------------------------------------------
@pytest.mark.parametrize(
    "fraud",
    [GuardrailIntervened("content:MISCONDUCT"), FraudAssessment(score=0.9, signals=["x"])],
    ids=["guardrail-flag", "high-score"],
)
def test_a_claimant_response_says_nothing_about_fraud(seeded, fraud):
    claim = scenario_claim("burst_pipe_covered")
    out = _by_id(Service(claim, fraud=fraud), claim.claim_id, claimant(claim))
    assert out["status"] == "pending_review"
    shown = str({k: out[k] for k in ("audit", "guardrail", "reasons", "review")})
    assert "fraud" not in shown.lower()
