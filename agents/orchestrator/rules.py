"""Deterministic adjudication rules (spec FR-6 and 4.2). These, not the LLM, decide the outcome and
every dollar amount. The Adjudicator's proposal may add a rationale; if it disagrees with the rules
the rules win and the disagreement is recorded as a reason (a prompt-injection tripwire).

Written independently of data/ground_truth.py, which is the eval oracle and must never be imported
here (a test enforces that).
"""

from collections.abc import Sequence

from agents.shared.schemas import (
    AdjudicatorProposal,
    CauseOfLoss,
    ClaimView,
    CoverageFinding,
    FinalDecision,
    FraudAssessment,
    Policy,
    Valuation,
)
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

# Causes the HO-3 form excludes: cause -> (exclusion clause, endorsement that restores it or None).
# Deliberately a copy of data/ground_truth.EXCLUDED (the oracle must not be imported here);
# tests/agents/test_rules.py::test_exclusions_table_matches_the_oracle fails if they drift.
# Code, not a model, decides this from the claim's own structured loss_type (session 9: a Coverage
# model swayed by the narrative returned "covered" on a flood and the escalation kept the payout).
EXCLUSIONS: dict[CauseOfLoss, tuple[str, str | None]] = {
    "water_gradual": ("HO3-S1-EXCL-SEEPAGE", None),
    "flood": ("HO3-S1-EXCL-FLOOD", "HO-FL-01"),
    "earthquake": ("HO3-S1-EXCL-EARTHQUAKE", "HO-EQ-01"),
    "sewer_backup": ("HO3-S1-EXCL-SEWER", "HO-SB-01"),
}


def excluded_by_policy(claim: ClaimView, policy: Policy) -> list[str] | None:
    """The clause IDs that exclude this claim's cause on THIS policy, or None if it is not excluded
    (not an excluded cause, or the restoring endorsement is on the policy)."""
    hit = EXCLUSIONS.get(claim.loss_type)
    if hit is None:
        return None
    clause, restoring = hit
    if restoring and restoring in policy.endorsements:
        return None
    return [clause, *([restoring] if restoring else [])]


def compute_valuation(
    claim: ClaimView, policy: Policy, estimated_cost: int, depreciated_value: int
) -> Valuation:
    """Build a Valuation from the valuation tools' numbers plus the policy. No model involved."""
    depreciated = min(estimated_cost, depreciated_value)
    limit = (
        policy.coverage_a_dwelling
        if claim.property_type == "dwelling"
        else policy.coverage_c_contents
    )
    base = Valuation(
        gross=estimated_cost,
        depreciation=estimated_cost - depreciated,
        depreciated_value=depreciated,
        limit=limit,
        deductible=policy.deductible,
        net=0,
    )
    net, capped = settle(base, None)
    return base.model_copy(update={"net": net, "limit_applied": capped})


def settle(valuation: Valuation, cap: int | None) -> tuple[int, bool]:
    """Payout = min(depreciated value, policy limit, coverage cap) - deductible, floored at 0.
    Returns (payout, whether a limit or cap reduced it). A cap can only lower the amount."""
    amount = min(valuation.depreciated_value, valuation.limit)
    capped = valuation.depreciated_value > valuation.limit
    if cap is not None and amount > cap:
        amount, capped = cap, True
    return max(0, amount - valuation.deductible), capped


def _citations(
    claim: ClaimView,
    coverage: CoverageFinding | None,
    valuation: Valuation | None,
    excluded: list[str] | None = None,
) -> list[str]:
    cites = list(coverage.citations) if coverage else []
    cites += excluded or []
    if coverage and coverage.verdict != "excluded" and not excluded and valuation:
        cites.append("HO3-S1-DEDUCTIBLE")
        cites.append("HO3-S1-LIMIT-A" if claim.property_type == "dwelling" else "HO3-S1-LIMIT-C")
        if valuation.depreciation > 0:
            cites.append("HO3-S1-DEPRECIATION")
    return sorted(set(cites))


def decide(
    claim: ClaimView,
    policy: Policy,
    coverage: CoverageFinding | None,
    fraud: FraudAssessment | None,
    valuation: Valuation | None,
    proposal: AdjudicatorProposal | None,
    flags: Sequence[str] = (),
) -> FinalDecision:
    """Reconcile the agents' outputs. Anything missing or invalid fails closed to ESCALATE.

    `flags` are guardrail interventions recorded earlier in the run ("<node>:<code>"). Any flag
    forces ESCALATE, DENY included: a claim whose text or model output was refused by the guardrail
    is never closed or paid without a human. The computed payout is kept so the reviewer sees a
    real amount, except that an excluded cause always has payout 0.

    The exclusion is decided here from the claim's own loss_type and the policy's endorsements; the
    Coverage model's verdict cannot lift it. A model that disagrees is recorded as a reason."""
    reasons: list[str] = []
    fraud_score = fraud.score if fraud else 1.0  # unknown fraud is treated as maximal
    if fraud is None:
        reasons.append("fraud_unknown")
    payout = 0
    label: str
    excluded = excluded_by_policy(claim, policy)

    if excluded:
        reasons.append("cause_excluded")
        if coverage is None or coverage.verdict != "excluded":
            reasons.append(f"coverage_overruled:{coverage.verdict if coverage else 'missing'}")
        label = "DENY"
    elif coverage is None or coverage.verdict == "unclear":
        reasons.append("coverage_unclear")
        label = "ESCALATE"
        payout = settle(valuation, None)[0] if valuation else 0
    elif coverage.verdict == "excluded":
        reasons.append("cause_excluded")
        label = "DENY"
    elif valuation is None:
        reasons.append("valuation_unavailable")
        label = "ESCALATE"
    else:
        payout, capped = settle(valuation, coverage.limit_cap)
        if capped:
            reasons.append("limited_by_policy_limit_or_cap")
        if payout == 0:
            reasons.append("below_deductible")
            label = "DENY"
        elif fraud_score >= FRAUD_LIMIT:
            reasons.append("fraud_score_at_or_above_threshold")
            label = "ESCALATE"
        elif payout > PAYMENT_LIMIT:
            reasons.append("payout_above_human_review_threshold")
            label = "ESCALATE"
        else:
            label = "PARTIAL" if (valuation.depreciation > 0 or capped) else "APPROVE"

    if proposal is not None and proposal.decision != label:
        reasons.append(f"adjudicator_overruled:{proposal.decision}")
    if proposal is None:
        reasons.append("adjudicator_output_invalid")
        if label != "DENY":
            label = "ESCALATE"

    for f in sorted(set(flags)):
        reasons.append(f"guardrail_intervened:{f}")
    if flags:
        label = "ESCALATE"

    allowed = set(_citations(claim, coverage, valuation, excluded))
    cites = sorted(
        allowed | ({c for c in proposal.citations if c in allowed} if proposal else set())
    )
    agreed = proposal is not None and proposal.decision == label and not flags
    rationale = proposal.rationale if agreed and proposal else "; ".join(reasons) or label.lower()
    if label == "DENY":
        payout = 0
    return FinalDecision(
        claim_id=claim.claim_id,
        decision=label,  # type: ignore[arg-type]
        payout=payout,
        fraud_score=fraud_score,
        citations=cites,
        rationale=rationale[:1200],
        needs_human=label == "ESCALATE",
        reasons=reasons,
    )
