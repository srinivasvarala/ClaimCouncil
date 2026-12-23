"""The reviewer's evidence, the two UI fixes and the mislabelled-flood demo, over the real request path."""

import io

from agents.orchestrator.nodes.review import cited_clauses
from ui.backends import OfflineBackend
from ui.cli import execute
from ui.client import (
    MISMATCH_DEMO,
    can_approve,
    card_sections,
    decision_label,
    printable,
    review_card,
    summarize,
)
from ui.session import Session


def file_mismatch() -> tuple[Session, str]:
    s = Session(OfflineBackend())
    out = s.file_fnol({**MISMATCH_DEMO, "loss_date": "2026-12-01"})
    return s, out["thread_id"]


def test_a_flood_filed_as_a_burst_pipe_waits_for_a_person(world):
    s, tid = file_mismatch()
    sm = summarize(s.view(tid))
    assert sm.pending and sm.decision == "ESCALATE" and sm.paid is None and sm.payout == 1900


def test_the_claimant_gets_no_evidence_and_no_hint_of_the_check(world):
    s, tid = file_mismatch()
    mine = s.view(tid)
    assert review_card(mine) is None
    assert "narrative_cause_mismatch" not in str(mine)
    assert "loss_type_matches_form" not in str(mine)
    assert MISMATCH_DEMO["description"] not in str(mine)


def test_a_reviewer_sees_the_account_both_causes_and_the_clause_text(world):
    s, tid = file_mismatch()
    s.set_role("senior")
    card = review_card(s.view(tid))
    assert card is not None
    assert card["narrative"] == MISMATCH_DEMO["description"]
    assert (card["claimed_cause"], card["narrative_cause"]) == ("water_sudden", "flood")
    assert any(c["id"] == "HO3-S1-WATER-SUDDEN" and c["text"] for c in card["clauses"])
    text = dict(card_sections(card))
    assert "different cause of loss" in text["Why a person is needed"]
    assert "read from the account: flood" in text["Cause of loss"]


def test_the_cli_review_command_is_staff_only(world):
    s = Session(OfflineBackend())
    out = io.StringIO()
    execute(s, "mislabelled", out)
    execute(s, "review", out)
    assert "nothing to review for this role" in out.getvalue()
    assert "creek" not in out.getvalue()
    execute(s, "role senior", out)
    execute(s, "review", out)
    assert "creek" in out.getvalue()


def test_an_answered_escalation_is_labelled_by_what_the_reviewer_did(world):
    s, tid = file_mismatch()
    paid = summarize(s.resume(tid, True, role="senior"))
    assert decision_label(paid) == "Reviewed"
    s2 = Session(OfflineBackend())
    out = s2.file_claim("C-1004")
    pending = summarize(out)
    assert not can_approve(pending)  # $0: only a rejection makes sense
    rejected = summarize(s2.resume(out["thread_id"], False, role="senior"))
    assert decision_label(rejected) == "Reviewed"


def test_clause_text_is_cut_at_the_next_clause_and_missing_ones_are_left_out():
    passages = [{"source": "s", "text": "## [A-1] First.\n## [B-2] Second."}]
    assert cited_clauses(passages, ["A-1", "Z-9"]) == [{"id": "A-1", "text": "First."}]


def test_terminal_output_of_untrusted_text_has_no_escape_sequences():
    assert "\x1b" not in printable("a\x1b[2Jb\nc")


def test_a_clause_stops_before_the_next_section_heading():
    card = {"clauses": [{"id": "A", "text": "Cover the dwelling. ## [B] Next section"}]}
    assert ("Policy clause A", "Cover the dwelling.") in card_sections(card)
