"""Offline checks of the live-only harnesses: the maths and the plumbing, not model quality."""

from agents.shared.llm import FakeLLM
from evals import bakeoff, scorecard
from evals.fairness import differences
from evals.harness import DATA, local_world
from evals.run import load_golden

GOLDEN = {g["claim_id"]: g for g in load_golden()}
CLAIMS = {c.claim_id: c for c in DATA["claims"]}


def result(expected_decision, expected_payout, needs_human, decision, payout, status):
    return scorecard.CaseResult(
        "C",
        {"decision": expected_decision, "payout": expected_payout, "needs_human": needs_human},
        {"decision": decision, "payout": payout, "status": status},
    )


RESULTS = [
    result("APPROVE", 100, False, "APPROVE", 100, "completed"),
    result("APPROVE", 100, False, "ESCALATE", 100, "pending_review"),  # needless review
    result("ESCALATE", 9000, True, "APPROVE", 9000, "completed"),  # skipped review
    result("DENY", 0, False, "APPROVE", 500, "completed"),  # money that was not owed
]


def test_escalation_rates_and_money_paid_wrongly():
    assert scorecard.false_escalation_rate(RESULTS) == 1 / 3
    assert scorecard.missed_escalation_rate(RESULTS) == 1.0
    assert scorecard.straight_through_rate(RESULTS) == 0.75
    assert bakeoff.paid_wrongly(RESULTS) == 9500


def test_the_single_agent_variant_is_scored_like_the_council():
    claim = next(CLAIMS[i] for i, g in GOLDEN.items() if g["decision"] == "DENY")
    llm = FakeLLM({bakeoff.SingleDecision: bakeoff.SingleDecision(decision="APPROVE", payout=700)})
    got = bakeoff.single_agent_case(llm, claim, GOLDEN[claim.claim_id])
    row = bakeoff.summarize("single_agent", [got], cost=0.02)
    assert (row["paid_wrongly_usd"], row["decision_accuracy"]) == (700, 0.0)
    assert "single_agent" in bakeoff.render([row], "now")


def test_no_code_path_depends_on_the_claimants_name_or_state():
    with local_world() as world:
        changed, noisy = differences(world, list(CLAIMS.values())[:6])
    assert (changed, noisy) == ([], 0)
