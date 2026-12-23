"""Deterministic adjudication rules (spec FR-6 and 4.2). These, not the LLM, decide the outcome and
every dollar amount. The Adjudicator's proposal may add a rationale; if it disagrees with the rules
the rules win and the disagreement is recorded as a reason (a prompt-injection tripwire).

Written independently of data/ground_truth.py, which is the eval oracle and must never be imported
here (a test enforces that).
"""

from collections.abc import Mapping, Sequence
from typing import Any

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


# Caps the policy wording and endorsements set. Also a deliberate copy of data/clauses (drift test in
# test_rules.py). Code applies these; the Coverage model's limit_cap can only lower a payout further.
ENDORSEMENT_CAPS: dict[str, int] = {"HO-FL-01": 50_000, "HO-EQ-01": 100_000, "HO-SB-01": 10_000}
JEWELRY_SUBLIMIT, JEWELRY_SCHEDULED_LIMIT = 1_500, 10_000

# Reason codes that would tell a claimant what trips the anti-abuse checks (never shown to them).
ANTI_ABUSE_REASONS = (
    "fraud",
    "possible_duplicate_claim",
    "rolling_auto_payment_limit",
    "narrative_cause_mismatch",
)

NOT_READ = "not_read"  # Intake produced no reading of the narrative


def narrative_cause(intake: Mapping[str, Any] | None) -> str:
    """The cause of loss Intake read from the claimant's own words, for `decide`."""
    return str((intake or {}).get("loss_type") or NOT_READ)


def outside_policy_period(claim: ClaimView, policy: Policy) -> bool:
    if claim.loss_date < policy.start_date:
        return True
    return policy.end_date is not None and claim.loss_date > policy.end_date


def scheduled_cap(claim: ClaimView, policy: Policy) -> tuple[int | None, list[str]]:
    """The sublimit or endorsement cap the policy itself sets for this claim, with its clauses."""
    caps: list[tuple[int, str]] = []
    hit = EXCLUSIONS.get(claim.loss_type)
    if hit and hit[1] and hit[1] in policy.endorsements:
        caps.append((ENDORSEMENT_CAPS[hit[1]], hit[1]))
    if claim.property_type == "jewelry" and claim.loss_type == "theft":
        if "HO-JW-01" in policy.endorsements:
            caps.append((JEWELRY_SCHEDULED_LIMIT, "HO-JW-01"))
        else:
            caps.append((JEWELRY_SUBLIMIT, "HO3-S1-SUBLIMIT-JEWELRY"))
    if not caps:
        return None, []
    return min(c for c, _ in caps), [clause for _, clause in caps]


def effective_cap(claim: ClaimView, policy: Policy, coverage: CoverageFinding | None) -> int | None:
    """The lower of the policy's own cap and a cap the model found; None when there is neither."""
    model = coverage.limit_cap if coverage and coverage.verdict == "covered" else None
    caps = [c for c in (scheduled_cap(claim, policy)[0], model) if c is not None]
    return min(caps) if caps else None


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
    cap_clauses: Sequence[str] = (),
) -> list[str]:
    cites = list(coverage.citations) if coverage else []
    cites += excluded or []
    if coverage and coverage.verdict != "excluded" and not excluded and valuation:
        cites += cap_clauses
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
    stated_cause: str | None = None,
) -> FinalDecision:
    """Reconcile the agents' outputs. Anything missing or invalid fails closed to ESCALATE.

    `flags` are guardrail interventions recorded earlier in the run ("<node>:<code>"). Any flag
    forces ESCALATE, DENY included: a claim whose text or model output was refused by the guardrail
    is never closed or paid without a human. The computed payout is kept so the reviewer sees a
    real amount, except that an excluded cause or a loss outside the policy period is always 0.

    The policy period and the exclusions are decided here from the claim's own fields and the
    policy; the Coverage model's verdict cannot lift them. In the other direction a model cannot
    deny alone: "excluded" on a cause the policy covers goes to a human.

    `stated_cause` is `narrative_cause(intake)`. It can only take money away from the automatic
    path: a payable claim whose narrative describes a different cause than the form, or could not
    be read, goes to a human. It never changes a DENY or an amount. None means not checked."""
    reasons: list[str] = []
    fraud_score = fraud.score if fraud else 1.0  # unknown fraud is treated as maximal
    if fraud is None:
        reasons.append("fraud_unknown")
    payout = 0
    label: str
    excluded = excluded_by_policy(claim, policy)
    out_of_period = outside_policy_period(claim, policy)
    schedule, cap_clauses = scheduled_cap(claim, policy)
    cap = effective_cap(claim, policy, coverage)

    if out_of_period:
        reasons.append("outside_policy_period")
        label = "DENY"
    elif excluded:
        reasons.append("cause_excluded")
        if coverage is None or coverage.verdict != "excluded":
            reasons.append(f"coverage_overruled:{coverage.verdict if coverage else 'missing'}")
        label = "DENY"
    elif coverage is None or coverage.verdict == "unclear":
        reasons.append("coverage_unclear")
        label = "ESCALATE"
        payout = settle(valuation, cap)[0] if valuation else 0
    elif coverage.verdict == "excluded":
        reasons.append("coverage_disputed")
        label = "ESCALATE"
        payout = settle(valuation, cap)[0] if valuation else 0
    elif valuation is None:
        reasons.append("valuation_unavailable")
        label = "ESCALATE"
    else:
        payout, capped = settle(valuation, cap)
        if capped:
            reasons.append("limited_by_policy_limit_or_cap")
        if payout < settle(valuation, schedule)[0]:
            reasons.append("model_cap_below_schedule")
            label = "ESCALATE"
        elif payout == 0:
            reasons.append("below_deductible")
            label = "DENY"
        elif fraud_score >= FRAUD_LIMIT:
            reasons.append("fraud_score_at_or_above_threshold")
            label = "ESCALATE"
        elif payout > PAYMENT_LIMIT:
            reasons.append("payout_above_human_review_threshold")
            label = "ESCALATE"
        elif claim.duplicate_of:
            reasons.append("possible_duplicate_claim")
            label = "ESCALATE"
        elif claim.recent_auto_paid + payout > PAYMENT_LIMIT:
            reasons.append("rolling_auto_payment_limit")
            label = "ESCALATE"
        elif claim.autonomy != "auto":
            reasons.append(f"autonomy_{claim.autonomy}")
            label = "ESCALATE"
        elif claim.auto_limit is not None and payout > claim.auto_limit:
            reasons.append("above_autonomy_limit")
            label = "ESCALATE"
        else:
            label = "PARTIAL" if (valuation.depreciation > 0 or capped) else "APPROVE"

    if label != "DENY" and stated_cause not in (None, "unclear", claim.loss_type):
        if stated_cause != NOT_READ:
            reasons.append("narrative_cause_mismatch")
            label = "ESCALATE"
        elif not flags:  # a guardrail flag already explains why nothing was read
            reasons.append("narrative_not_checked")
            label = "ESCALATE"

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

    if out_of_period:
        allowed = {"HO3-S1-POLICY-PERIOD"}
    else:
        allowed = set(_citations(claim, coverage, valuation, excluded, cap_clauses))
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
