"""The Runtime request path: JWT claims -> per-request graph -> checkpointed pause -> resume by a
different person. Models are scripted; tools and Cedar are real (see harness)."""

import json

import pytest

from agents.orchestrator.service import handle
from evals.harness import Service, claimant, payment, scenario_claim, seed, stored

SENIOR = {"sub": "sr-1", "groups": ["senior_adjuster"]}


@pytest.fixture
def seeded(db):
    seed(db)
    return db


def test_a_clean_claim_completes_in_one_request(seeded):
    claim = scenario_claim("burst_pipe_covered")
    out = Service(claim).call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert (out["status"], out["outcome"], out["paid_amount"]) == ("completed", "PAID", 2800)
    assert out["thread_id"] == claim.claim_id and "$2800" in out["letter"]["body"]


def test_escalation_pauses_and_a_senior_adjuster_resumes_it_later(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert out["status"] == "pending_review" and out["payout"] == 2990
    assert out["review"] is None and out["paid_amount"] is None  # the claimant gets no review card
    card = svc.call({"action": "status", "thread_id": out["thread_id"]}, SENIOR)["review"]
    assert card["payout"] == 2990 and card["claim_id"] == claim.claim_id

    # Asking again must not start a second run (that would discard the pending review).
    again = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert again["status"] == "pending_review"

    done = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    assert (done["status"], done["outcome"], done["paid_amount"]) == ("completed", "PAID", 2990)
    assert payment(seeded, claim.claim_id)["approver"] == "sr-1"


@pytest.mark.parametrize(
    "who",
    [
        {"sub": "claimant-003", "groups": ["claimant"]},
        {"sub": "adj-9", "groups": ["adjuster"]},
        {"sub": "x", "groups": []},
    ],
)
def test_only_a_senior_adjuster_may_resume_and_the_review_stays_pending(seeded, who):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    refused = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, who)
    assert refused == {"status": "error", "error": "forbidden"}
    assert (
        payment(seeded, claim.claim_id) is None
        and stored(seeded, claim.claim_id)["status"] == "ESCALATED"
    )
    ok = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": False}, SENIOR)
    assert ok["outcome"] == "REJECTED"  # still resumable by the right person


def test_resume_with_nothing_pending_is_refused(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    out = svc.call({"action": "resume", "thread_id": claim.claim_id, "approve": True}, SENIOR)
    assert out == {"status": "error", "error": "nothing_to_review"}


def test_a_new_claim_from_fnol_gets_a_thread_that_can_be_resumed(seeded):
    base = scenario_claim("wrong_math_limit")
    svc = Service(base)
    fnol = {
        "policy_id": base.policy_id,
        "loss_type": base.loss_type,
        "property_type": base.property_type,
        "loss_date": "2026-11-20",
        "claimed_amount": base.claimed_amount,
        "description": "A fire destroyed most of the house.",
        "vendor_id": base.vendor_id,
    }
    out = svc.call({"action": "adjudicate", "fnol": fnol}, claimant(base))
    assert out["status"] == "pending_review" and out["thread_id"].startswith("fnol-")
    assert out["claim_id"] != base.claim_id and out["payout"] == 297_500
    done = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    assert done["paid_amount"] == 297_500


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"action": "adjudicate"},  # neither claim_id nor fnol
        {"action": "adjudicate", "claim_id": "C-1", "fnol": {}},
        {"action": "adjudicate", "claim_id": "C-1'; DROP"},
        {"action": "adjudicate", "claim_id": "C-1", "extra": 1},
        {"action": "resume", "thread_id": "t"},
        {"action": "delete_everything"},
        "not a dict",
    ],
)
def test_malformed_requests_are_rejected_before_anything_runs(seeded, payload):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    assert svc.call(payload, claimant(claim)) == {"status": "error", "error": "invalid_request"}
    assert not any(m.prompts for m in svc.agents.llms.values())


def test_missing_or_malformed_credentials_are_rejected(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    body = {"action": "adjudicate", "claim_id": claim.claim_id}
    for auth in (None, "", "Basic abc", "Bearer ", "Bearer not.a.jwt"):
        assert handle(body, auth, svc.rt)["status"] == "error"
    assert not any(m.prompts for m in svc.agents.llms.values())


def test_a_rerun_after_a_finished_run_starts_clean_and_a_pending_one_is_not_restarted(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    ask = {"action": "adjudicate", "claim_id": claim.claim_id}
    first = svc.call(ask, claimant(claim))
    assert first["thread_id"] == claim.claim_id and first["status"] == "pending_review"
    # A pending review is reported, not restarted.
    assert svc.call(ask, claimant(claim))["thread_id"] == claim.claim_id
    done = svc.call({"action": "resume", "thread_id": first["thread_id"], "approve": False}, SENIOR)
    assert done["outcome"] == "REJECTED"

    seed(seeded)  # the claim is NEW again (the demo does this between runs)
    again = svc.call(ask, claimant(claim))
    # Fresh thread, and nothing from the rejected run (outcome, halt, audit) leaked in.
    assert (
        again["thread_id"].startswith(claim.claim_id + "-") and again["thread_id"] != claim.claim_id
    )
    assert (
        again["status"] == "pending_review" and again["outcome"] is None and again["halt"] is None
    )
    assert len(again["audit"]) < len(done["audit"])
    ok = svc.call({"action": "resume", "thread_id": again["thread_id"], "approve": True}, SENIOR)
    assert ok["outcome"] == "PAID" and ok["paid_amount"] == 2990


def test_a_stale_pending_checkpoint_is_replaced_when_the_claim_is_no_longer_escalated(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    ask = {"action": "adjudicate", "claim_id": claim.claim_id}
    first = svc.call(ask, claimant(claim))
    assert first["status"] == "pending_review"
    seed(seeded)  # claim reset to NEW while the old checkpoint still waits at human_review
    again = svc.call(ask, claimant(claim))
    assert again["thread_id"] != first["thread_id"] and again["status"] == "pending_review"
    assert stored(seeded, claim.claim_id)["status"] == "ESCALATED"


def test_a_failed_resume_reports_why_and_the_review_can_be_retried(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    # A senior adjuster who is also the claimant is refused by the tool (no self-approval).
    self_review = {"sub": claim.claimant_sub, "groups": ["senior_adjuster"]}
    bad = svc.call(
        {"action": "resume", "thread_id": out["thread_id"], "approve": True}, self_review
    )
    assert bad["status"] == "error" and bad["error"] == "review_not_recorded"
    assert stored(seeded, claim.claim_id)["status"] == "ESCALATED"
    good = svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    assert good["outcome"] == "PAID"


def test_another_claimants_pending_review_is_never_revealed(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert out["status"] == "pending_review"
    snoop = {"sub": "claimant-999", "groups": ["claimant"]}
    leaked = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, snoop)
    assert leaked == {"status": "error", "error": "forbidden"}
    assert "payout" not in json.dumps(leaked)
    # The owner still sees it, and the snooper changed nothing.
    again = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert again["status"] == "pending_review" and again["thread_id"] == claim.claim_id


# --- feedback (thumbs up/down on the trace) -----------------------------------------------------
def _finished(svc, claim):
    return svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))


@pytest.mark.parametrize(
    "who",
    [None, SENIOR, {"sub": "adj-9", "groups": ["adjuster"]}],
    ids=["owner", "senior", "adjuster"],
)
def test_feedback_is_recorded_for_the_owner_and_for_staff(seeded, who):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    out = _finished(svc, claim)
    vote = {"action": "feedback", "thread_id": out["thread_id"], "value": "down"}
    got = svc.call({**vote, "reason": "unclear_letter"}, who or claimant(claim))
    assert got == {"status": "recorded", "thread_id": out["thread_id"], "claim_id": claim.claim_id}


def test_feedback_never_changes_the_claim_or_a_payment(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = _finished(svc, claim)
    before = stored(seeded, claim.claim_id)["status"]
    svc.call({"action": "feedback", "thread_id": out["thread_id"], "value": "up"}, claimant(claim))
    assert stored(seeded, claim.claim_id)["status"] == before == "ESCALATED"
    assert payment(seeded, claim.claim_id) is None


def test_another_claimant_cannot_vote_on_a_claim_they_cannot_read(seeded):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    out = _finished(svc, claim)
    other = {"sub": "claimant-003", "groups": ["claimant"]}
    got = svc.call({"action": "feedback", "thread_id": out["thread_id"], "value": "up"}, other)
    assert got == {"status": "error", "error": "forbidden"}


@pytest.mark.parametrize(
    "extra",
    [{"comment": "free text"}, {"reason": "free text"}, {"value": "sideways"}],
    ids=["extra-field", "free-text-reason", "bad-value"],
)
def test_feedback_accepts_codes_only(seeded, extra):
    claim = scenario_claim("burst_pipe_covered")
    svc = Service(claim)
    out = _finished(svc, claim)
    payload = {"action": "feedback", "thread_id": out["thread_id"], "value": "up", **extra}
    assert svc.call(payload, claimant(claim)) == {"status": "error", "error": "invalid_request"}


def test_feedback_on_an_unknown_thread_is_not_found(seeded):
    claim = scenario_claim("burst_pipe_covered")
    got = Service(claim).call(
        {"action": "feedback", "thread_id": "no-such-thread", "value": "up"}, claimant(claim)
    )
    assert got == {"status": "error", "error": "not_found"}


# --- what each caller may see (the review card and fraud numbers are staff only) ---------------------
def _fraud_keys(resp):
    return {k for ev in resp["audit"] for k in ev["detail"]} & {"score", "fraud_score", "signals"}


def test_a_claimant_never_receives_the_review_card_or_fraud_numbers(seeded):
    claim = scenario_claim("suspicious_theft")  # fraud score is high and the claim escalates
    out = _finished(Service(claim), claim)
    assert out["review"] is None and _fraud_keys(out) == set()
    assert not any("fraud" in r for r in out["reasons"] or [])
    assert (
        out["status"] == "pending_review" and out["decision"] == "ESCALATE"
    )  # still useful to them


@pytest.mark.parametrize("group", ["adjuster", "senior_adjuster", "siu"])
def test_staff_get_the_full_view(seeded, group):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = _finished(svc, claim)
    staff = svc.call(
        {"action": "status", "thread_id": out["thread_id"]}, {"sub": "s", "groups": [group]}
    )
    assert staff["review"]["fraud_score"] > 0 and {"score", "signals"} <= _fraud_keys(staff)
    assert any("fraud" in r for r in staff["reasons"])


def test_status_is_read_only_and_limited_to_claims_the_caller_may_read(seeded):
    claim = scenario_claim("suspicious_theft")
    svc = Service(claim)
    out = _finished(svc, claim)
    before = (stored(seeded, claim.claim_id)["status"], payment(seeded, claim.claim_id))
    own = svc.call({"action": "status", "thread_id": out["thread_id"]}, claimant(claim))
    assert own["status"] == "pending_review" and own["review"] is None
    other = {"sub": "claimant-099", "groups": ["claimant"]}
    assert svc.call({"action": "status", "thread_id": out["thread_id"]}, other) == {
        "status": "error",
        "error": "forbidden",
    }
    assert svc.call({"action": "status", "thread_id": "nope"}, claimant(claim)) == {
        "status": "error",
        "error": "not_found",
    }
    assert svc.call({"action": "status", "thread_id": out["thread_id"], "x": 1}, SENIOR) == {
        "status": "error",
        "error": "invalid_request",
    }
    assert (stored(seeded, claim.claim_id)["status"], payment(seeded, claim.claim_id)) == before


def test_redact_for_leaves_everything_else_untouched():
    from agents.orchestrator.service import redact_for

    out = {"status": "completed", "payout": 5, "review": {"x": 1}, "reasons": None, "audit": []}
    got = redact_for(["claimant"], out)
    assert got["review"] is None and got["payout"] == 5 and got["reasons"] is None
    assert redact_for([], out)["review"] is None  # no group at all is not staff
    assert redact_for(["adjuster"], out) is out
