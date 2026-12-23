"""UI logic that is not rendering. Pure functions: no AWS, no Streamlit."""

import pytest

from ui.client import (
    FnolError,
    build_fnol,
    error_message,
    letter_text,
    money,
    node_path,
    review_card,
    summarize,
    trace_rows,
)

FORM = {
    "policy_id": "POL-1001",
    "loss_type": "water_sudden",
    "property_type": "dwelling",
    "loss_date": "2026-11-20",
    "claimed_amount": 2800,
    "description": "A pipe burst under the kitchen sink.",
    "item_age_years": 0,
    "vendor_id": "",
}


def test_build_fnol_accepts_a_valid_form_and_drops_blank_optionals():
    out = build_fnol(FORM)
    assert out["claimed_amount"] == 2800 and out["loss_date"] == "2026-11-20"
    assert out.get("vendor_id") is None


@pytest.mark.parametrize(
    "bad",
    [
        {"claimed_amount": 0},
        {"loss_type": "meteor"},
        {"description": ""},
        {"policy_id": "has spaces!"},
        {"loss_date": "not-a-date"},
    ],
)
def test_build_fnol_fails_closed_and_never_echoes_the_values(bad):
    secret = "SECRET-NARRATIVE-DO-NOT-ECHO"
    with pytest.raises(FnolError) as exc:
        build_fnol({**FORM, **bad, "policy_id": bad.get("policy_id", "POL-1001")} | {"x": secret})
    assert exc.value.fields and secret not in str(exc.value)


def test_trace_rows_keep_order_and_drop_anything_that_looks_like_prose():
    prose = "The claimant says the pipe burst while they were away and wants everything paid."
    resp = {
        "audit": [
            {"node": "intake", "kind": "read", "detail": {"injection_suspected": False, "n": 3}},
            {"node": "coverage", "kind": "ok", "detail": {"narrative": prose, "code": "C1"}},
            {"node": "human_review", "kind": "denied", "detail": {"reason": "denied:conflict"}},
        ]
    }
    rows = trace_rows(resp)
    assert [r.node for r in rows] == ["intake", "coverage", "human_review"]
    assert rows[1].detail == {"code": "C1"} and prose not in rows[1].text()
    assert [ok for _n, ok in node_path(rows)] == [True, True, False]


def test_summarize_a_pending_a_completed_and_an_error_response():
    pend = summarize({"status": "pending_review", "thread_id": "t", "payout": 2990})
    assert pend.pending and not pend.finished and money(pend.payout) == "$2,990"
    done = summarize({"status": "completed", "decision": "APPROVE", "paid_amount": 2800})
    assert done.finished and done.paid == 2800 and done.error is None
    err = summarize({"status": "error", "error": "forbidden"})
    assert err.error == "forbidden" and err.paid is None
    assert money(None) == "-"


def test_error_messages_are_plain_and_cover_the_runtime_codes():
    for code in (
        "forbidden",
        "nothing_to_review",
        "review_not_recorded",
        "not_found",
        "unauthenticated",
    ):
        assert not error_message(code).startswith("Error:")
    assert "timed out" in error_message("timeout_or_network:WallClockTimeout")
    assert "HTTP 403" in error_message("http_403")
    assert error_message(None) == "Error: unknown"


def test_letter_and_review_views():
    assert letter_text({"letter": {"subject": "S", "body": "B"}}) == "S\n\nB"
    assert letter_text({}) is None
    assert review_card({"review": {"payout": 5}}) == {"payout": 5} and review_card({}) is None


def test_status_and_reasons_are_shown_in_plain_words():
    from ui.client import reason_text, status_label

    assert status_label("pending_review") == "in review"
    assert status_label("completed") == "completed"
    assert "a person must approve (autonomy_recommend)" in reason_text("autonomy_recommend")
    assert "suggested PARTIAL" in reason_text("adjudicator_overruled:PARTIAL")
    assert reason_text("something_new") == "something_new"
