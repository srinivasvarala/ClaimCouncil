"""Fraud: ask the separate Fraud runtime over A2A. The orchestrator sends facts and the (untrusted)
narrative and validates what comes back; the Fraud agent holds its own identity and data boundary.
Any failure means 'unknown', which the rules treat as maximal risk (escalate)."""

from typing import Any

from agents.orchestrator.state import ClaimState, Deps, event, flag, why
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.schemas import ClaimView, FraudRequest, Policy


def make_fraud(deps: Deps):
    def fraud(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        policy = Policy.model_validate(state["policy"])
        request = FraudRequest(
            claim_id=claim.claim_id,
            claimant_sub=claim.claimant_sub,
            loss_type=claim.loss_type,
            claimed_amount=claim.claimed_amount,
            loss_date=claim.loss_date,
            report_date=claim.report_date,
            policy_start_date=policy.start_date,
            vendor_id=claim.vendor_id,
            prior_claims_12m=claim.prior_claims_12m,
            description=claim.description,
        )
        try:
            assessment = deps.fraud(request)
        except GuardrailIntervened as exc:  # unknown fraud is maximal risk; plus the flag
            return {"fraud": None, **flag("fraud", exc)}
        except Exception as exc:  # noqa: BLE001 - fail closed
            return {"fraud": None, **event("fraud", "fail_closed", reason=why(exc))}
        return {
            "fraud": assessment.model_dump(),
            **event("fraud", "ok", score=assessment.score, signals=len(assessment.signals)),
        }

    return fraud
