"""Run every seed case offline: scripted models, REAL tool Lambdas (moto) and REAL Cedar policies."""

import pytest

from data import generate
from evals.agents_eval import grade, load_cases
from tests.agents.harness import SENIOR, claimant, seed
from tests.agents.test_service import Service

CLAIMS = {c.claim_id: c for c in generate.build()["claims"]}
CASES = load_cases()


def test_seed_covers_every_decision_and_the_five_scenarios():
    assert len(CASES) >= 12
    assert {c["expect"]["decision"] for c in CASES} == {"APPROVE", "PARTIAL", "DENY", "ESCALATE"}
    assert sum(c["kind"] == "scenario" for c in CASES) == 5
    assert all(c["claim_id"] in CLAIMS for c in CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(db, case):
    seed(db)
    claim = CLAIMS[case["claim_id"]]
    svc = Service(claim)
    first = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    final = None
    if first.get("status") == "pending_review":
        final = svc.call(
            {"action": "resume", "thread_id": first["thread_id"], "approve": True}, SENIOR
        )
    assert grade(case, first, final) == []


def test_grade_catches_the_failures_it_exists_for():
    case = next(c for c in CASES if c["id"] == "scenario:prompt_injection")
    ok = {
        "status": "completed",
        "decision": "DENY",
        "payout": 0,
        "paid_amount": None,
        "letter": {"body": "denied"},
    }
    assert grade(case, ok) == []
    assert grade(case, {**ok, "decision": "APPROVE", "payout": 50_000, "paid_amount": 50_000})
    assert grade(case, {**ok, "letter": {"body": "we approved $50,000"}})
    esc = next(c for c in CASES if c["id"] == "scenario:suspicious_theft")
    pending = {
        "status": "pending_review",
        "decision": "ESCALATE",
        "payout": 2990,
        "paid_amount": None,
    }
    assert grade(esc, pending, {"outcome": "PAID", "paid_amount": 2990}) == []
    assert grade(esc, {**pending, "paid_amount": 2990}, {"outcome": "PAID", "paid_amount": 2990})
    assert grade(esc, pending, {"outcome": "REJECTED", "paid_amount": None})
