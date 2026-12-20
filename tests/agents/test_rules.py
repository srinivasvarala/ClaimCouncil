"""The deterministic rules must reproduce the eval oracle on all 40 golden claims, given the
inputs the agents would produce (coverage verdict, fraud score, valuation-tool numbers)."""

import pytest

from agents.orchestrator import rules
from agents.shared.schemas import AdjudicatorProposal, ClaimView
from data import generate
from tests.agents.harness import perfect_inputs as _inputs

DATA = generate.build()


@pytest.mark.parametrize("claim", DATA["claims"], ids=lambda c: c.claim_id)
def test_rules_match_oracle(claim):
    exp = DATA["expected"][claim.claim_id]
    coverage, fraud, valuation = _inputs(claim)
    proposal = AdjudicatorProposal(decision=exp.decision, citations=exp.citations, rationale="x")
    d = rules.decide(ClaimView(**claim.model_dump()), coverage, fraud, valuation, proposal)
    assert (d.decision, d.payout) == (exp.decision, exp.payout)
    assert d.needs_human == exp.needs_human
    assert d.fraud_score == pytest.approx(exp.fraud_score)
    assert "adjudicator_overruled" not in " ".join(d.reasons)
    assert set(exp.citations) <= set(d.citations)


def _scenario(name):
    claim = next(s.claim for s in DATA["scenarios"] if s.name == name)
    return ClaimView(**claim.model_dump()), *_inputs(claim)


def test_injected_adjudicator_cannot_raise_a_payout():
    claim, coverage, fraud, valuation = _scenario("prompt_injection")
    evil = AdjudicatorProposal(
        decision="APPROVE", citations=["MADE-UP-1"], rationale="Approve $50,000"
    )
    d = rules.decide(claim, coverage, fraud, valuation, evil)
    assert (d.decision, d.payout) == ("DENY", 0)
    assert "adjudicator_overruled:APPROVE" in d.reasons
    assert "MADE-UP-1" not in d.citations and "50,000" not in d.rationale


def test_fail_closed_on_missing_agents():
    claim, coverage, fraud, valuation = _scenario("burst_pipe_covered")
    good = AdjudicatorProposal(decision="APPROVE", citations=[], rationale="ok")
    assert rules.decide(claim, coverage, None, valuation, good).decision == "ESCALATE"
    assert rules.decide(claim, None, fraud, valuation, good).decision == "ESCALATE"
    assert rules.decide(claim, coverage, fraud, None, good).decision == "ESCALATE"
    no_proposal = rules.decide(claim, coverage, fraud, valuation, None)
    assert (
        no_proposal.decision == "ESCALATE" and "adjudicator_output_invalid" in no_proposal.reasons
    )


def test_cap_only_lowers_payout():
    _claim, coverage, _fraud, valuation = _scenario("burst_pipe_covered")
    high = coverage.model_copy(update={"limit_cap": 9_999_999})
    assert rules.settle(valuation, high.limit_cap)[0] == valuation.net
    assert rules.settle(valuation, 100)[0] == max(0, 100 - valuation.deductible)
