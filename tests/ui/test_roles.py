"""Each role sees only what the server gives it, and the session never mixes the views."""

import io

from ui.backends import OfflineBackend
from ui.cli import repl
from ui.client import review_card, trace_rows
from ui.session import Session


def _fraud(resp):
    return {k for r in trace_rows(resp) for k in r.detail} & {"score", "signals", "fraud_score"}


def test_the_claimant_view_has_no_card_or_fraud_numbers_and_the_staff_view_does(world):
    s = Session(OfflineBackend())
    out = s.file_claim("C-1003")  # suspicious theft: escalates
    tid = out["thread_id"]
    assert review_card(s.view(tid)) is None and _fraud(s.view(tid)) == set()

    s.set_role("adjuster")
    staff = s.view(tid)
    assert review_card(staff)["fraud_score"] > 0 and {"score", "signals"} <= _fraud(staff)

    s.set_role("claimant")  # switching back must not leak the staff view
    assert review_card(s.view(tid)) is None and _fraud(s.view(tid)) == set()


def test_after_a_senior_decides_the_claimant_sees_the_outcome_without_the_card(world):
    s = Session(OfflineBackend())
    tid = s.file_claim("C-1003")["thread_id"]
    assert s.pending() == [tid]
    done = s.resume(tid, True, role="senior")
    assert done["outcome"] == "PAID" and s.pending() == []
    claimant_view = s.view(tid)  # re-read as the claimant
    assert claimant_view["status"] == "completed" and claimant_view["paid_amount"] == 2990
    assert review_card(claimant_view) is None and _fraud(claimant_view) == set()


def test_cli_trace_shows_fraud_numbers_to_staff_only(world):
    out = io.StringIO()
    s = Session(OfflineBackend())
    repl(
        s,
        ["file suspicious_theft", "trace", "role adjuster", "trace", "role claimant", "trace"],
        out,
    )
    parts = out.getvalue().split("\n")
    fraud_lines = [i for i, ln in enumerate(parts) if " fraud " in ln]
    assert len(fraud_lines) == 3
    assert "score=" not in parts[fraud_lines[0]]  # claimant
    assert "score=" in parts[fraud_lines[1]]  # adjuster
    assert "score=" not in parts[fraud_lines[2]]  # claimant again
