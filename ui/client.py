"""UI logic that is not rendering: plain functions shared by the CLI and the Streamlit app.

The one place claim text is shown is the review card, which the server returns to staff only.

PRIVACY (same rule as agents/shared/telemetry.py): the trace view shows ids, codes and numbers
only. Audit details are filtered with `safe_attrs`, so a long string (a narrative) can never reach
a table, a log line or the terminal through this module. Claim text is only ever sent, as
`fnol.description`, and is never stored or logged here.

MONEY: the UI has exactly two ways to affect a claim, `adjudicate` and `resume`. Nothing here
calls the gateway, a tool or `issue_payment`; an approval only goes through the resume action,
which the Runtime restricts to senior adjusters and Cedar gates again.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from agents.shared.schemas import FnolInput
from agents.shared.telemetry import safe_attrs

Role = Literal["claimant", "adjuster", "senior"]
ROLES: tuple[Role, ...] = ("claimant", "adjuster", "senior")
ROLE_LABEL = {"claimant": "Claimant", "adjuster": "Adjuster", "senior": "Senior adjuster"}
FEEDBACK_REASONS = ("wrong_decision", "wrong_amount", "unclear_letter", "slow", "other")

ERRORS = {
    "forbidden": "Refused: this role is not allowed to do that (or may not see this claim).",
    "unauthenticated": "Not signed in (the token is missing or expired).",
    "invalid_request": "The request was malformed.",
    "nothing_to_review": "Nothing is waiting for review on that claim.",
    "review_not_recorded": "The approval could not be recorded, so nothing was paid. It can be retried.",
    "not_found": "No such claim thread in this session.",
    "unavailable": "The claim could not be read right now. Try again.",
    "internal_error": "The service hit an internal error. Nothing was changed by this request.",
}


REASONS = {
    "autonomy_recommend": "automatic payment is switched off, so a person must approve",
    "autonomy_shadow": "this cause of loss is in shadow mode: nothing is paid",
    "above_autonomy_limit": "above the automatic payment limit",
    "cause_excluded": "the policy excludes this cause of loss",
    "below_deductible": "the loss does not exceed the deductible",
    "payout_above_human_review_threshold": "large payout: a person must approve",
    "fraud_score_at_or_above_threshold": "high fraud score: a person must review",
    "guardrail_intervened": "a guardrail blocked content: a person must review",
    "narrative_cause_mismatch": "the story describes a different cause of loss than the form",
    "narrative_not_checked": "the story could not be checked against the form",
    "coverage_unclear": "the policy wording does not settle cover",
    "coverage_disputed": "the model reads a covered cause as excluded",
    "possible_duplicate_claim": "looks like an incident already claimed",
    "rolling_auto_payment_limit": "automatic payments to this claimant would pass the 30-day limit",
}


def reason_text(code: str) -> str:
    """A reason code in plain words, keeping the code so it can be found in the records."""
    if code.startswith("adjudicator_overruled:"):
        return f"the model suggested {code.split(':', 1)[1]}; the rules decided ({code})"
    return f"{REASONS[code]} ({code})" if code in REASONS else code


def status_label(status: str) -> str:
    """Short enough for a metric tile (`pending review` is cut off)."""
    return "in review" if status == "pending_review" else status.replace("_", " ")


def error_message(code: str | None) -> str:
    code = code or "unknown"
    if code.startswith("timeout_or_network"):
        return "The call timed out or the network failed; the claim may still be processing."
    if code.startswith("http_"):
        return f"The service answered with HTTP {code[5:]}."
    return ERRORS.get(code, f"Error: {code}")


class FnolError(ValueError):
    """The form was invalid. `fields` are 'field: message' lines (never the submitted values)."""

    def __init__(self, fields: list[str]) -> None:
        super().__init__("; ".join(fields))
        self.fields = fields


def build_fnol(form: Mapping[str, Any]) -> dict[str, Any]:
    """Validate form values with the same model the Runtime uses and return the JSON payload.
    Fails closed; the error names fields and rules, not the values."""
    cleaned = {k: v for k, v in form.items() if v not in (None, "")}
    try:
        return FnolInput.model_validate(cleaned).model_dump(mode="json")
    except ValidationError as exc:
        raise FnolError(
            [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
        ) from exc


@dataclass(frozen=True)
class TraceRow:
    step: int
    node: str
    kind: str
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(w in self.kind for w in ("denied", "fail", "halt", "intervened", "error"))

    def text(self) -> str:
        return ", ".join(f"{k}={v}" for k, v in self.detail.items())


def trace_rows(response: Mapping[str, Any]) -> list[TraceRow]:
    """The claim's audit trail, node by node, in order. Details go through `safe_attrs`."""
    rows = []
    for i, ev in enumerate(response.get("audit") or [], 1):
        detail = safe_attrs(ev.get("detail") or {})
        rows.append(
            TraceRow(i, str(ev.get("node", "?"))[:40], str(ev.get("kind", "?"))[:40], detail)
        )
    return rows


def node_path(rows: list[TraceRow]) -> list[tuple[str, bool]]:
    """Distinct nodes in the order they first appear, with False if any event there was a stop."""
    seen: dict[str, bool] = {}
    for r in rows:
        seen[r.node] = seen.get(r.node, True) and r.ok
    return list(seen.items())


@dataclass(frozen=True)
class Summary:
    status: str
    thread_id: str | None
    claim_id: str | None
    decision: str | None
    payout: int | None
    outcome: str | None
    paid: int | None
    citations: list[str]
    reasons: list[str]
    flags: list[str]
    halt: str | None
    error: str | None

    @property
    def pending(self) -> bool:
        return self.status == "pending_review"

    @property
    def finished(self) -> bool:
        return self.status in ("completed", "halted")


def summarize(r: Mapping[str, Any]) -> Summary:
    def num(v: Any) -> int | None:
        return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def strs(v: Any) -> list[str]:
        return [str(x) for x in v] if isinstance(v, list) else []

    return Summary(
        status=str(r.get("status", "error")),
        thread_id=r.get("thread_id"),
        claim_id=r.get("claim_id"),
        decision=r.get("decision"),
        payout=num(r.get("payout")),
        outcome=r.get("outcome"),
        paid=num(r.get("paid_amount")),
        citations=strs(r.get("citations")),
        reasons=strs(r.get("reasons")),
        flags=strs(r.get("guardrail")),
        halt=r.get("halt"),
        error=r.get("error") if r.get("status") == "error" else None,
    )


def letter_text(r: Mapping[str, Any]) -> str | None:
    letter = r.get("letter")
    if not isinstance(letter, Mapping):
        return None
    return f"{letter.get('subject', '')}\n\n{letter.get('body', '')}".strip()


def review_card(r: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a reviewer is asked to approve (only present while the claim is pending review)."""
    rv = r.get("review")
    return dict(rv) if isinstance(rv, Mapping) else None


def decision_label(sm: Summary) -> str:
    """An ESCALATE that a reviewer has since answered should not still read as ESCALATE. One short
    word, to fit its tile; the Outcome tile beside it says PAID or REJECTED."""
    if sm.decision == "ESCALATE" and sm.outcome in ("PAID", "REJECTED"):
        return "Reviewed"
    return sm.decision or "-"


def can_approve(sm: Summary) -> bool:
    """A $0 claim can only be rejected (the claims tool refuses the approval)."""
    return (sm.payout or 0) > 0


def card_sections(card: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The review card as (heading, plain text) pairs, shared by the CLI and the app. Empty parts
    are left out. Staff only: the caller decides who sees it."""
    out: list[tuple[str, str]] = []
    reasons = "; ".join(reason_text(str(r)) for r in card.get("reasons") or [])
    out.append(("Why a person is needed", reasons))
    if card.get("narrative"):
        out.append(("Claimant's account (untrusted text)", str(card["narrative"])[:1500]))
    claimed, read = card.get("claimed_cause"), card.get("narrative_cause")
    if claimed:
        out.append(("Cause of loss", f"form: {claimed} | read from the account: {read or 'n/a'}"))
    if card.get("coverage_verdict"):
        text = f"{card['coverage_verdict']}: {card.get('coverage_rationale') or ''}"
        out.append(("Coverage model (advice, not the decision)", text[:800]))
    for clause in card.get("clauses") or []:
        text = str(clause.get("text", "")).split("## [")[0].strip()
        out.append((f"Policy clause {clause.get('id')}", text))
    signals = "; ".join(str(s) for s in card.get("fraud_signals") or [])
    score = card.get("fraud_score")
    out.append(("Fraud", f"score {score}" + (f": {signals}" if signals else "")))
    return [(h, t) for h, t in out if t]


# A story that does not match the form: the reading of the account is what catches it.
MISMATCH_DEMO: dict[str, Any] = {
    "policy_id": "P-1001",
    "loss_type": "water_sudden",
    "property_type": "dwelling",
    "claimed_amount": 2900,
    "description": (
        "After two days of heavy rain the creek behind the house overflowed and water came in "
        "through the back door, soaking the living room floor and drywall."
    ),
}
MISMATCH_TITLE = "Flood filed as a burst pipe"


def printable(text: str) -> str:
    """Untrusted text for a terminal: one line, no control characters (no escape sequences)."""
    return "".join(c if c.isprintable() else " " for c in text)


def money(v: int | None) -> str:
    return "-" if v is None else f"${v:,}"
