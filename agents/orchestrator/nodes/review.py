"""Human-in-the-loop and settlement.

human_review pauses the graph with `interrupt` (state is checkpointed; nothing runs before the
interrupt except reading state, because LangGraph re-runs the node from the top on resume). When a
senior adjuster resumes, CODE relays their answer through record_approval using THEIR user token;
the gateway interceptor, Cedar (P8) and the Lambda decide whether they may.

pay_or_close is the only node that can move money, and only through issue_payment (Cedar P1 plus
the Lambda's stored-state checks). A denial is recorded as the outcome and never retried.
"""

from typing import Any

from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.orchestrator.state import ClaimState, Deps, event, why
from agents.shared import gateway as gw
from agents.shared.gateway import GatewayError, ToolDenied
from agents.shared.schemas import FinalDecision


class ReviewAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approve: bool
    note: str | None = Field(default=None, max_length=500)


TERMINAL_DENIALS = {"denied:not_escalated", "denied:conflict"}
CLAUSE_CHARS = 500


def cited_clauses(evidence: list[dict[str, str]], citations: list[str]) -> list[dict[str, str]]:
    """The wording of each cited clause, cut from the passages Coverage actually retrieved. A clause
    that code cited without Coverage retrieving it has no text here."""
    out = []
    for clause in citations:
        marker = f"[{clause}]"
        for passage in evidence:
            start = passage.get("text", "").find(marker)
            if start >= 0:
                body = passage["text"][start + len(marker) :].split("\n## [")[0]
                out.append({"id": clause, "text": " ".join(body.split())[:CLAUSE_CHARS]})
                break
    return out


def review_evidence(state: ClaimState, d: FinalDecision) -> dict[str, Any]:
    """What the reviewer needs to judge the claim. Shown to STAFF only (service.redact_for drops
    the whole card for anyone else). The narrative is the screened one in state: masked, or
    withheld if the guardrail blocked it."""
    claim = state.get("claim") or {}
    coverage = state.get("coverage") or {}
    return {
        "claim_id": d.claim_id,
        "decision": d.decision,
        "payout": d.payout,
        "fraud_score": d.fraud_score,
        "reasons": d.reasons,
        "citations": d.citations,
        "rationale": d.rationale,
        "narrative": claim.get("description"),
        "claimed_cause": claim.get("loss_type"),
        "narrative_cause": (state.get("intake") or {}).get("loss_type"),
        "claimed_amount": claim.get("claimed_amount"),
        "coverage_verdict": coverage.get("verdict"),
        "coverage_rationale": coverage.get("rationale"),
        "clauses": cited_clauses(state.get("evidence") or [], d.citations),
        "fraud_signals": (state.get("fraud") or {}).get("signals") or [],
    }


class ReviewNotRecorded(Exception):
    """The reviewer's answer could not be recorded; the review is still pending."""


def make_human_review(deps: Deps):
    def human_review(state: ClaimState) -> dict[str, Any]:
        d = FinalDecision.model_validate(state["decision"])
        # The graph stops here until a reviewer resumes it.
        answer = interrupt(review_evidence(state, d))
        try:
            review = ReviewAnswer.model_validate(answer)
            result = deps.gw.data(
                gw.RECORD_APPROVAL,
                {
                    "claim_id": d.claim_id,
                    "approve": review.approve,
                    "approved_amount": d.payout,  # bound to the amount the reviewer was shown
                    "note": review.note,
                },
            )
        except (GatewayError, ValidationError) as exc:
            reason = why(exc)
            if reason in TERMINAL_DENIALS:
                # The claim is no longer reviewable (already reviewed or decided elsewhere):
                # end this run; nothing is paid.
                return {
                    "halt": "review_failed",
                    "outcome": "REVIEW_FAILED",
                    **event("human_review", "denied", reason=reason),
                }
            # Anything else (a gateway hiccup, the wrong reviewer, a bad answer) must not strand
            # the claim: raising keeps the thread paused at this node so another reviewer, or the
            # same one, can resume again. Nothing was written, so nothing is paid.
            raise ReviewNotRecorded(reason) from exc
        return {
            "human_action": "approve" if review.approve else "reject",
            "approval_id": result.get("approval_id"),
            **event("human_review", "reviewed", approve=review.approve),
        }

    return human_review


def make_pay_or_close(deps: Deps):
    def pay_or_close(state: ClaimState) -> dict[str, Any]:
        d = FinalDecision.model_validate(state["decision"])
        if d.decision == "DENY":
            return {"outcome": "DENIED", **event("pay_or_close", "closed", decision="DENY")}
        if state.get("human_action") == "reject":
            return {"outcome": "REJECTED", **event("pay_or_close", "closed", decision="REJECTED")}
        if d.payout <= 0:  # unreachable by the rules; fail closed anyway
            return {
                "outcome": "HALTED",
                **event("pay_or_close", "fail_closed", reason="zero_payout"),
            }
        args: dict[str, Any] = {
            "claim_id": d.claim_id,
            "amount": d.payout,
            "fraud_score": d.fraud_score,
        }
        if state.get("approval_id"):
            args["approval_id"] = state["approval_id"]
        result = deps.gw.call(gw.ISSUE_PAYMENT, args)  # never retried on a denial
        if isinstance(result, gw.ToolOk):
            return {
                "outcome": "PAID",
                "paid_amount": d.payout,
                **event("pay_or_close", "paid", amount=d.payout),
            }
        code = result.code if isinstance(result, ToolDenied) else "gateway_failure"
        return {"outcome": "PAYMENT_BLOCKED", **event("pay_or_close", "denied", reason=code)}

    return pay_or_close
