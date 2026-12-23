"""Letter facts: the decision, the real reasons and the missing endorsement reach the model, and the
fallback template names a partial payment as partial."""

import pytest

from agents.orchestrator.nodes import comms
from agents.shared.schemas import ClaimView, FinalDecision
from evals.harness import POLICIES, scenario_claim


def _state(name, **extra):
    claim = scenario_claim(name)
    return claim, {
        "claim": claim.model_dump(mode="json"),
        "policy": POLICIES[claim.policy_id].model_dump(mode="json"),
        **extra,
    }


def _decision(claim, decision, payout, reasons, citations):
    return FinalDecision(
        claim_id=claim.claim_id,
        decision=decision,
        payout=payout,
        fraud_score=0.0,
        citations=citations,
        rationale="r",
        needs_human=decision == "ESCALATE",
        reasons=reasons,
    )


def test_a_denied_flood_letter_is_told_which_endorsement_the_policy_lacks():
    claim, state = _state("flood_denied", outcome="DENIED")
    d = _decision(claim, "DENY", 0, ["cause_excluded"], ["HO-FL-01", "HO3-S1-EXCL-FLOOD"])
    facts = comms._facts(state, ClaimView(**claim.model_dump()), d)
    assert "Decision: DENY" in facts
    assert "does not include endorsement HO-FL-01" in facts


def test_a_paid_partial_decision_is_called_partial_in_the_template_and_the_facts():
    claim, state = _state("burst_pipe_covered", outcome="PAID", paid_amount=977)
    d = _decision(claim, "PARTIAL", 977, [], ["HO3-S1-THEFT"])
    view = ClaimView(**claim.model_dump())
    assert "Decision: PARTIAL" in comms._facts(state, view, d)
    assert "partially approved" in comms._template(view, state, d).body
    assert "timeframe" in comms.SYSTEM and "Do not state" in comms.SYSTEM


@pytest.mark.parametrize(("outcome", "verb"), [("PAID", "approved"), ("REJECTED", "declined")])
def test_a_reviewed_claim_is_not_described_as_still_escalated(outcome, verb):
    claim, state = _state(
        "burst_pipe_covered",
        outcome=outcome,
        paid_amount=2000 if outcome == "PAID" else None,
    )
    d = _decision(claim, "ESCALATE", 2000, ["autonomy_recommend"], [])
    facts = comms._facts(state, ClaimView(**claim.model_dump()), d)
    assert "ESCALATE" not in facts
    assert f"reviewed the claim and {verb} it" in facts
