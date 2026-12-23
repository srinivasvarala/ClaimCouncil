"""Communications: Haiku drafts the letter from VALIDATED facts only (never the claim narrative or
the model-written rationale). The draft is checked in code: no SSN/card-like numbers and no dollar
figure that is not one of our computed amounts; if it fails, or the model errors, a fixed template
is used instead."""

import re
from typing import Any

from agents.orchestrator import rules
from agents.orchestrator.state import ClaimState, Deps, event, why
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.schemas import ClaimView, FinalDecision, Letter, Policy, Valuation

SYSTEM = (
    "You write short, plain-language claim letters for a homeowners insurer. Address the reader as "
    "'Dear policyholder'. Use ONLY the facts provided. State the outcome, the amount (if any) and "
    "the reasons in everyday words, cite the listed clause IDs, and say what happens next. "
    "Describe the decision accurately: for PARTIAL say the claim was partially approved and why the "
    "amount is reduced; for a denial name the exclusion and, when the facts name an endorsement the "
    "policy does not include, say plainly that the policy does not include it. Do not state "
    "timeframes, deadlines or procedures that are not in the facts. Never mention any other dollar "
    "figure, never include personal identifiers, never give legal advice."
)
REASON_TEXT = {
    "cause_excluded": "the cause of loss is excluded under your policy",
    "outside_policy_period": "the loss did not happen during your policy period",
    "below_deductible": "the loss does not exceed your deductible",
    "limited_by_policy_limit_or_cap": "the payment is limited by a policy limit",
    "payout_above_human_review_threshold": "a senior adjuster reviewed the claim because of its size",
    "fraud_score_at_or_above_threshold": "a senior adjuster reviewed the claim as a routine safeguard",
}
PII = re.compile(r"\b\d{3}-\d{2}-\d{4}\b|\b(?:\d[ -]?){13,19}\b")
DOLLARS = re.compile(r"\$\s?([\d,]+(?:\.\d{2})?)")


def _facts(state: ClaimState, claim: ClaimView, d: FinalDecision) -> str:
    outcome = state.get("outcome") or "HALTED"
    # A person has already decided a reviewed claim: the letter must not say it is still escalated.
    decision: str = d.decision
    if decision == "ESCALATE" and outcome in ("PAID", "REJECTED"):
        verb = "approved" if outcome == "PAID" else "declined"
        decision = f"a senior adjuster reviewed the claim and {verb} it; the review is complete"
    reasons = [REASON_TEXT[r] for r in d.reasons if r in REASON_TEXT]
    if state.get("valuation") and Valuation.model_validate(state["valuation"]).depreciation > 0:
        reasons.append("the payment was reduced for depreciation")
    paid = state.get("paid_amount")
    lines = [
        f"Claim {claim.claim_id}, cause of loss: {claim.loss_type}.",
        (
            f"Decision: {decision}. Outcome: {outcome}. Amount paid: "
            f"{paid if paid is not None else 'none'}."
        ),
        f"Reasons: {'; '.join(reasons) or 'none'}.",
        f"Policy clauses: {', '.join(d.citations) or 'none'}.",
    ]
    if "cause_excluded" in d.reasons and state.get("policy"):
        hit = rules.excluded_by_policy(claim, Policy.model_validate(state["policy"]))
        if hit and len(hit) > 1:
            lines.append(
                f"Your policy does not include endorsement {hit[1]}, which would have covered this."
            )
    return "\n".join(lines)


def _template(claim: ClaimView, state: ClaimState, d: FinalDecision) -> Letter:
    outcome = state.get("outcome")
    if outcome == "PAID":
        word = "partially approved" if d.decision == "PARTIAL" else "approved"
        line = f"Your claim has been {word} and ${state.get('paid_amount')} has been paid."
    elif outcome in ("DENIED", "REJECTED"):
        line = "After review, we are unable to pay this claim."
    else:
        line = "Your claim is still under review. We will contact you with an update."
    cites = f" Policy references: {', '.join(d.citations)}." if d.citations else ""
    return Letter(
        subject=f"Your claim {claim.claim_id}",
        body=f"Dear policyholder,\n\n{line}{cites}\n\nSincerely,\nClaims Department",
    )


def _acceptable(letter: Letter, allowed: set[int]) -> bool:
    text = f"{letter.subject}\n{letter.body}"
    if PII.search(text):
        return False
    return all(int(float(m.replace(",", ""))) in allowed for m in DOLLARS.findall(text))


def make_comms(deps: Deps):
    def comms(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        d = FinalDecision.model_validate(state["decision"])
        allowed = {d.payout, int(state.get("paid_amount") or 0)}
        if state.get("valuation"):
            v = Valuation.model_validate(state["valuation"])
            allowed |= {v.gross, v.depreciation, v.depreciated_value, v.limit, v.deductible, v.net}
        try:
            letter = deps.llm("comms").structured(Letter, SYSTEM, _facts(state, claim, d))
            if _acceptable(letter, allowed):
                return {"letter": letter.model_dump(), **event("comms", "ok")}
            reason = "letter_failed_check"
        except GuardrailIntervened as exc:
            # The decision is already recorded, so the letter cannot escalate; it falls back to the
            # fixed template (never retried) and the intervention is audited.
            return {
                "letter": _template(claim, state, d).model_dump(),
                "guardrail": [f"comms:{exc.code}"],
                **event("comms", "guardrail_intervened", code=exc.code),
            }
        except Exception as exc:  # noqa: BLE001 - fall back to the template
            reason = why(exc)
        return {
            "letter": _template(claim, state, d).model_dump(),
            **event("comms", "fallback_template", reason=reason),
        }

    return comms
