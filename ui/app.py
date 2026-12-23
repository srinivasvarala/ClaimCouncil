"""ClaimCouncil Streamlit UI (spec FR-11). Rendering only: all logic is in ui/client.py,
ui/session.py and ui/backends.py, which have unit tests.

Run locally against the deployed stack: `make ui` (live, real models, costs cents per claim) or
`make ui-offline` (scripted models on moto, free). No always-on compute: it is a local process.
The trace tab shows ids, codes and numbers only; the claim text is never echoed or logged.
"""

import atexit
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, get_args

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # `streamlit run ui/app.py` puts ui/ on the path, not the repo root
    sys.path.insert(0, str(ROOT))

import streamlit as st

from agents.shared.schemas import CauseOfLoss, PropertyType
from ui import backends
from ui.backends import Backend, scenarios
from ui.client import (
    FEEDBACK_REASONS,
    MISMATCH_DEMO,
    MISMATCH_TITLE,
    ROLE_LABEL,
    ROLES,
    FnolError,
    can_approve,
    card_sections,
    decision_label,
    error_message,
    letter_text,
    money,
    node_path,
    reason_text,
    review_card,
    status_label,
    summarize,
    trace_rows,
)
from ui.session import Session

OFFLINE = os.environ.get("CLAIMCOUNCIL_UI_OFFLINE") == "1"
st.set_page_config(page_title="ClaimCouncil", page_icon="🏛️", layout="wide")


@st.cache_resource
def offline_backend() -> Backend:
    return backends.open_offline()  # moto tables live as long as this process


@st.cache_resource
def live_backend() -> Backend:
    from ui.backends import LiveBackend

    backend = LiveBackend().open()
    atexit.register(backend.close)  # restore seeded claims, delete the temporary users
    return backend


def end_live_session() -> None:
    backend = live_backend()
    backend.close()
    live_backend.clear()
    st.session_state.pop("session", None)


def backend_or_gate() -> Backend | None:
    if OFFLINE:
        return offline_backend()
    if st.session_state.get("live_ok"):
        return live_backend()
    st.warning(
        "**Live mode.** Every claim runs real Bedrock models in the deployed stack (about 2-5 cents "
        "per claim). Starting creates temporary Cognito users (random passwords, never shown) and "
        "points the five seeded scenario claims at them; ending the session restores and deletes "
        "everything. For a free run use `make ui-offline`."
    )
    if st.button("Start live session", type="primary"):
        st.session_state["live_ok"] = True
        st.rerun()
    return None


def flash(kind: str, text: str) -> None:
    st.session_state["flash"] = (kind, text)


def show_flash() -> None:
    if msg := st.session_state.pop("flash", None):
        {"ok": st.success, "err": st.error, "info": st.info}[msg[0]](msg[1])


def decision_card(resp: dict[str, Any], role: str) -> None:
    sm = summarize(resp)
    if sm.error:
        st.error(error_message(sm.error))
        return
    cols = st.columns(5)
    cols[0].metric("Status", status_label(sm.status))
    cols[1].metric("Decision", decision_label(sm))
    cols[2].metric("Computed payout", money(sm.payout))
    cols[3].metric("Outcome", sm.outcome or "-")
    cols[4].metric("Paid", money(sm.paid))
    if sm.pending:
        st.info(
            "Waiting for a senior adjuster. Open the **Reviews** tab and act as a senior adjuster."
        )
    if sm.flags:
        st.warning("Guardrail flags: " + ", ".join(sm.flags))
    if sm.citations:
        st.caption("Cited clauses: " + ", ".join(sm.citations))
    if sm.reasons:
        st.caption("Why: " + "; ".join(reason_text(r) for r in sm.reasons))
    if role != "claimant" and (card := review_card(resp)):
        st.caption(f"Reviewer view: fraud score {card.get('fraud_score')}")
    if letter := letter_text(resp):
        with st.expander("Letter to the claimant", expanded=sm.finished):
            st.text(letter)


def tab_file(s: Session) -> None:
    st.subheader("File a claim")
    with st.expander("Run a seeded scenario", expanded=True):
        for sc in scenarios():
            if st.button(f"{sc.title} ({sc.claim_id})", key=f"sc-{sc.id}"):
                with st.spinner("Adjudicating (about a minute live)..."):
                    out = s.file_claim(sc.claim_id)
                st.session_state["current"] = out.get("thread_id")
                flash(
                    "err" if out.get("status") == "error" else "ok",
                    error_message(out.get("error"))
                    if out.get("error")
                    else f"Filed {sc.claim_id}.",
                )
                st.rerun()
        if st.button(f"{MISMATCH_TITLE} (new claim)", key="sc-mismatch"):
            form = {**MISMATCH_DEMO, "loss_date": date.today() - timedelta(days=7)}
            with st.spinner("Adjudicating (about a minute live)..."):
                out = s.file_fnol(form)
            st.session_state["current"] = out.get("thread_id")
            flash(
                "err" if out.get("status") == "error" else "ok",
                error_message(out.get("error")) if out.get("error") else "Claim filed.",
            )
            st.rerun()
    with st.form("fnol"):
        st.markdown("**New claim (first notice of loss)**")
        c1, c2, c3 = st.columns(3)
        policy = c1.selectbox("Policy", s.backend.policies())
        loss = c2.selectbox("Cause of loss", list(get_args(CauseOfLoss)))
        prop = c3.selectbox("Property type", list(get_args(PropertyType)))
        c4, c5, c6 = st.columns(3)
        when = c4.date_input("Loss date", date.today() - timedelta(days=7))
        amount = c5.number_input("Claimed amount ($)", min_value=1, value=2500, step=100)
        age = c6.number_input("Item age (years)", min_value=0, max_value=100, value=0)
        vendor = st.text_input("Repair vendor id (optional)", max_chars=40)
        text = st.text_area("What happened?", max_chars=4000, help="Treated as untrusted text.")
        submitted = st.form_submit_button("File claim", type="primary")
    if submitted:
        form = {
            "policy_id": policy,
            "loss_type": loss,
            "property_type": prop,
            "loss_date": when,
            "claimed_amount": int(amount),
            "item_age_years": int(age),
            "vendor_id": vendor,
            "description": text,
        }
        try:
            with st.spinner("Adjudicating (about a minute live)..."):
                out = s.file_fnol(form)
            st.session_state["current"] = out.get("thread_id")
            flash(
                "err" if out.get("status") == "error" else "ok",
                error_message(out.get("error")) if out.get("error") else "Claim filed.",
            )
            st.rerun()
        except FnolError as exc:
            st.error("Fix these fields: " + "; ".join(exc.fields))
    if tid := st.session_state.get("current"):
        st.divider()
        st.markdown(f"**Latest: thread `{tid}`**")
        decision_card(s.view(tid), s.role)


def pick_thread(s: Session, key: str) -> str | None:
    if not s.threads:
        st.info("File a claim first.")
        return None
    ids = list(s.threads)
    cur = st.session_state.get("current")
    return st.selectbox(
        "Claim thread", ids, index=ids.index(cur) if cur in ids else len(ids) - 1, key=key
    )


def tab_trace(s: Session) -> None:
    st.subheader("Trace")
    if not (tid := pick_thread(s, "trace-thread")):
        return
    rows = trace_rows(s.view(tid))
    st.write(" → ".join(f"{'✅' if ok else '⛔'} {n}" for n, ok in node_path(rows)))
    st.dataframe(
        [{"#": r.step, "node": r.node, "event": r.kind, "detail": r.text()} for r in rows],
        hide_index=True,
        use_container_width=True,
    )
    st.caption(
        "From the response audit trail: ids, codes and numbers only, never claim text. "
        "Full spans are in CloudWatch (dashboard `ClaimCouncil`)."
    )


def tab_reviews(s: Session) -> None:
    st.subheader("Human review")
    st.caption(
        f"You are acting as **{ROLE_LABEL[s.role]}**. Only a senior adjuster can approve; "
        "switch role in the sidebar to see the refusal. An approval is checked again by Cedar."
    )
    pending = s.pending()
    if not pending:
        st.info("Nothing is waiting for review.")
    for tid in pending:
        resp = s.view(tid)
        sm = summarize(resp)
        with st.container(border=True):
            st.markdown(
                f"**{sm.claim_id}** · proposed payout **{money(sm.payout)}** · thread `{tid}`"
            )
            if s.role != "claimant" and (card := review_card(resp)):
                for heading, text in card_sections(card):
                    st.markdown(f"**{heading}**")
                    st.text(text)  # never markdown: it holds claimant and model text
            note = st.text_input(
                "Note (optional, stored with the approval)", key=f"note-{tid}", max_chars=500
            )
            a, b, _ = st.columns([1, 1, 4])
            if not can_approve(sm):
                a.caption("Nothing payable: this claim can only be rejected.")
            for col, approve, label in ((a, True, "Approve"), (b, False, "Reject")):
                if (not approve or can_approve(sm)) and col.button(label, key=f"{label}-{tid}"):
                    out = s.resume(tid, approve, note or None)
                    if out.get("status") == "error":
                        flash("err", error_message(out.get("error")))
                    else:
                        st.session_state["current"] = tid
                        flash(
                            "ok",
                            f"{'Approved' if approve else 'Rejected'}: outcome {out.get('outcome')}, paid {money(summarize(out).paid)}.",
                        )
                    st.rerun()


def tab_feedback(s: Session) -> None:
    st.subheader("Feedback")
    if not (tid := pick_thread(s, "fb-thread")):
        return
    st.caption("Stored as a `claim.feedback` span on the claim's trace (codes only, no free text).")
    value = st.radio(
        "How was this claim handled?",
        ["up", "down"],
        format_func=lambda v: "👍 good" if v == "up" else "👎 not good",
        horizontal=True,
    )
    reason = st.selectbox("Reason (optional)", [""] + list(FEEDBACK_REASONS))
    if st.button("Send feedback", type="primary"):
        out = s.feedback(tid, value, reason or None)
        if out.get("status") == "recorded":
            flash("ok", "Feedback recorded on the trace.")
        else:
            flash("err", error_message(out.get("error")))
        st.rerun()


# Smaller result tiles, so "completed" and "REJECTED" are not cut off in a fifth of the width.
TILE_CSS = '<style>[data-testid="stMetricValue"] { font-size: 1.5rem; }</style>'


def main() -> None:
    st.markdown(TILE_CSS, unsafe_allow_html=True)  # a constant: no user or model text
    st.title("🏛️ ClaimCouncil")
    backend = backend_or_gate()
    if backend is None:
        return
    s: Session = st.session_state.setdefault("session", Session(backend))
    with st.sidebar:
        st.caption(f"Backend: {backend.label}")
        role = st.radio("Act as", ROLES, format_func=ROLE_LABEL.get, index=ROLES.index(s.role))
        s.set_role(role)
        st.caption(
            {
                "claimant": "Files and reads their own claims.",
                "adjuster": "Reads claims; cannot approve payments.",
                "senior": "Can approve or reject pending reviews.",
            }[role]
        )
        if not OFFLINE and st.button("End live session"):
            end_live_session()
            st.session_state["live_ok"] = False
            st.rerun()
    show_flash()
    t1, t2, t3, t4 = st.tabs(["File a claim", "Trace", "Reviews", "Feedback"])
    with t1:
        tab_file(s)
    with t2:
        tab_trace(s)
    with t3:
        tab_reviews(s)
    with t4:
        tab_feedback(s)


main()
