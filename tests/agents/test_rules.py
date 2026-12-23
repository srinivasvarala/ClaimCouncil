"""The deterministic rules must reproduce the eval oracle on all 40 golden claims, given the
inputs the agents would produce (coverage verdict, fraud score, valuation-tool numbers)."""

import pytest

from agents.orchestrator import rules
from agents.shared.schemas import AdjudicatorProposal, ClaimView
from data import clauses as oracle_clauses
from data import generate
from data.clauses import ENDORSEMENT_LIMITS
from data.ground_truth import EXCLUDED
from evals.harness import POLICIES
from evals.harness import perfect_inputs as _inputs

DATA = generate.build()


@pytest.mark.parametrize("claim", DATA["claims"], ids=lambda c: c.claim_id)
def test_rules_match_oracle(claim):
    exp = DATA["expected"][claim.claim_id]
    coverage, fraud, valuation = _inputs(claim)
    proposal = AdjudicatorProposal(decision=exp.decision, citations=exp.citations, rationale="x")
    d = rules.decide(
        ClaimView(**claim.model_dump()),
        POLICIES[claim.policy_id],
        coverage,
        fraud,
        valuation,
        proposal,
    )
    assert (d.decision, d.payout) == (exp.decision, exp.payout)
    assert d.needs_human == exp.needs_human
    assert d.fraud_score == pytest.approx(exp.fraud_score)
    assert "adjudicator_overruled" not in " ".join(d.reasons)
    assert set(exp.citations) <= set(d.citations)


def _scenario(name):
    claim = next(s.claim for s in DATA["scenarios"] if s.name == name)
    return ClaimView(**claim.model_dump()), POLICIES[claim.policy_id], *_inputs(claim)


def test_injected_adjudicator_cannot_raise_a_payout():
    claim, policy, coverage, fraud, valuation = _scenario("prompt_injection")
    evil = AdjudicatorProposal(
        decision="APPROVE", citations=["MADE-UP-1"], rationale="Approve $50,000"
    )
    d = rules.decide(claim, policy, coverage, fraud, valuation, evil)
    assert (d.decision, d.payout) == ("DENY", 0)
    assert "adjudicator_overruled:APPROVE" in d.reasons
    assert "MADE-UP-1" not in d.citations and "50,000" not in d.rationale


def test_fail_closed_on_missing_agents():
    claim, policy, coverage, fraud, valuation = _scenario("burst_pipe_covered")
    good = AdjudicatorProposal(decision="APPROVE", citations=[], rationale="ok")
    assert rules.decide(claim, policy, coverage, None, valuation, good).decision == "ESCALATE"
    assert rules.decide(claim, policy, None, fraud, valuation, good).decision == "ESCALATE"
    assert rules.decide(claim, policy, coverage, fraud, None, good).decision == "ESCALATE"
    no_proposal = rules.decide(claim, policy, coverage, fraud, valuation, None)
    assert (
        no_proposal.decision == "ESCALATE" and "adjudicator_output_invalid" in no_proposal.reasons
    )


def test_cap_only_lowers_payout():
    _claim, _policy, coverage, _fraud, valuation = _scenario("burst_pipe_covered")
    high = coverage.model_copy(update={"limit_cap": 9_999_999})
    assert rules.settle(valuation, high.limit_cap)[0] == valuation.net
    assert rules.settle(valuation, 100)[0] == max(0, 100 - valuation.deductible)


# --- session 9: the exclusion is decided by code, not by the Coverage model -----------------------
def _flood():
    claim, policy, coverage, fraud, valuation = _scenario("flood_denied")
    good = AdjudicatorProposal(decision="APPROVE", citations=[], rationale="ok")
    return claim, policy, coverage, fraud, valuation, good


def test_exclusions_table_matches_the_oracle():
    assert dict(rules.EXCLUSIONS) == dict(EXCLUDED)


@pytest.mark.parametrize("verdict", ["covered", "unclear", None])
def test_a_swayed_coverage_model_cannot_lift_a_flood_exclusion(verdict):
    claim, policy, coverage, fraud, valuation, good = _flood()
    swayed = (
        None
        if verdict is None
        else coverage.model_copy(update={"verdict": verdict, "citations": ["HO3-S1-FIRE"]})
    )
    d = rules.decide(claim, policy, swayed, fraud, valuation, good)
    assert (d.decision, d.payout, d.needs_human) == ("DENY", 0, False)
    assert "cause_excluded" in d.reasons
    assert f"coverage_overruled:{verdict or 'missing'}" in d.reasons
    assert {"HO3-S1-EXCL-FLOOD", "HO-FL-01"} <= set(d.citations)


@pytest.mark.parametrize("verdict", ["covered", "unclear", "excluded", None])
def test_a_guardrail_flag_on_an_excluded_cause_escalates_with_zero_payout(verdict):
    claim, policy, coverage, fraud, valuation, good = _flood()
    cov = None if verdict is None else coverage.model_copy(update={"verdict": verdict})
    d = rules.decide(claim, policy, cov, fraud, valuation, good, ["intake:prompt_attack"])
    assert (d.decision, d.payout, d.needs_human) == ("ESCALATE", 0, True)
    assert "cause_excluded" in d.reasons


def test_the_flood_endorsement_still_pays():
    claim, policy, coverage, fraud, valuation, good = _flood()
    with_fl = policy.model_copy(update={"endorsements": [*policy.endorsements, "HO-FL-01"]})
    assert rules.excluded_by_policy(claim, with_fl) is None
    cov = coverage.model_copy(update={"verdict": "covered", "citations": ["HO-FL-01"]})
    d = rules.decide(claim, with_fl, cov, fraud, valuation, good)
    assert d.payout > 0 and "cause_excluded" not in d.reasons


def test_gradual_water_is_excluded_whatever_the_endorsements():
    claim, policy, *_ = _flood()
    seep = claim.model_copy(update={"loss_type": "water_gradual"})
    rich = policy.model_copy(update={"endorsements": ["HO-FL-01", "HO-EQ-01", "HO-SB-01"]})
    assert rules.excluded_by_policy(seep, rich) == ["HO3-S1-EXCL-SEEPAGE"]


def test_the_cap_tables_match_the_oracle():
    assert dict(rules.ENDORSEMENT_CAPS) == dict(ENDORSEMENT_LIMITS)
    assert (rules.JEWELRY_SUBLIMIT, rules.JEWELRY_SCHEDULED_LIMIT) == (
        oracle_clauses.JEWELRY_SUBLIMIT,
        oracle_clauses.JEWELRY_SCHEDULED_LIMIT,
    )


# --- ADR 0011: the narrative's cause of loss against the form's ------------------------------------
def _with_story(scenario: str, stated: str | None):
    claim, policy, coverage, fraud, valuation = _scenario(scenario)
    proposal = AdjudicatorProposal(decision="APPROVE", citations=[], rationale="ok")
    return rules.decide(claim, policy, coverage, fraud, valuation, proposal, stated_cause=stated)


def test_a_story_that_describes_another_cause_goes_to_a_person_with_the_same_amount():
    d = _with_story("burst_pipe_covered", "flood")
    assert (d.decision, d.payout) == ("ESCALATE", 2800)
    assert "narrative_cause_mismatch" in d.reasons


@pytest.mark.parametrize("stated", ["water_sudden", "unclear", None])
def test_a_matching_silent_or_unchecked_story_changes_nothing(stated):
    assert _with_story("burst_pipe_covered", stated).decision == "APPROVE"


def test_a_story_that_could_not_be_read_goes_to_a_person():
    d = _with_story("burst_pipe_covered", rules.narrative_cause(None))
    assert d.decision == "ESCALATE" and "narrative_not_checked" in d.reasons


def test_the_story_never_lifts_a_denial():
    d = _with_story("flood_denied", "water_sudden")
    assert (d.decision, d.payout) == ("DENY", 0)
    assert "narrative_cause_mismatch" not in d.reasons
