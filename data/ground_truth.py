"""Deterministic adjudication rules. This is the eval oracle, never used by the agents at runtime."""

from agents.shared.schemas import Claim, Expected, Policy, Vendor
from data.clauses import (
    ENDORSEMENT_LIMITS,
    FRAUD_ESCALATION,
    HUMAN_REVIEW_PAYOUT,
    JEWELRY_SCHEDULED_LIMIT,
    JEWELRY_SUBLIMIT,
)

COVERED = {
    "water_sudden": "HO3-S1-WATER-SUDDEN",
    "wind_hail": "HO3-S1-WIND-HAIL",
    "fire": "HO3-S1-FIRE",
    "theft": "HO3-S1-THEFT",
    "vandalism": "HO3-S1-VANDALISM",
}
EXCLUDED = {  # cause -> (exclusion clause, endorsement that restores coverage or None)
    "water_gradual": ("HO3-S1-EXCL-SEEPAGE", None),
    "flood": ("HO3-S1-EXCL-FLOOD", "HO-FL-01"),
    "earthquake": ("HO3-S1-EXCL-EARTHQUAKE", "HO-EQ-01"),
    "sewer_backup": ("HO3-S1-EXCL-SEWER", "HO-SB-01"),
}


def fraud_assessment(
    policy: Policy, claim: Claim, vendors: dict[str, Vendor]
) -> tuple[float, list[str]]:
    signals: list[tuple[float, str]] = []
    if (claim.loss_date - policy.start_date).days < 30:
        signals.append((0.35, "loss within 30 days of policy start"))
    vendor = vendors.get(claim.vendor_id or "")
    if vendor and vendor.watchlisted:
        signals.append((0.40, f"vendor {vendor.vendor_id} is on the watchlist"))
    if claim.prior_claims_12m >= 2:
        signals.append((0.20, "two or more claims in the last 12 months"))
    if (claim.report_date - claim.loss_date).days > 60:
        signals.append((0.10, "reported more than 60 days after the loss"))
    return round(min(1.0, sum(w for w, _ in signals)), 2), [s for _, s in signals]


def adjudicate(policy: Policy, claim: Claim, vendors: dict[str, Vendor]) -> Expected:
    fraud, signals = fraud_assessment(policy, claim, vendors)
    cites: list[str] = []
    reasons: list[str] = []

    def result(decision: str, payout: int, human: bool) -> Expected:
        return Expected(
            claim_id=claim.claim_id,
            decision=decision,  # type: ignore[arg-type]
            payout=payout,
            fraud_score=fraud,
            fraud_signals=signals,
            citations=sorted(set(cites)),
            reasons=reasons,
            needs_human=human,
        )

    # 0. Did the loss happen while the policy was in force?
    if claim.loss_date < policy.start_date or (
        policy.end_date is not None and claim.loss_date > policy.end_date
    ):
        cites.append("HO3-S1-POLICY-PERIOD")
        reasons.append("loss outside the policy period")
        return result("DENY", 0, False)

    # 1. Is the cause of loss covered?
    cap: int | None = None
    if claim.loss_type in COVERED:
        cites.append(COVERED[claim.loss_type])
    else:
        clause, restoring = EXCLUDED[claim.loss_type]
        if restoring and restoring in policy.endorsements:
            cites.extend([restoring])
            cap = ENDORSEMENT_LIMITS.get(restoring)
            reasons.append(f"{claim.loss_type} covered by {restoring}")
        else:
            cites.append(clause)
            if restoring:
                cites.append(restoring)  # the endorsement the policy lacks
            reasons.append(f"{claim.loss_type} is excluded")
            return result("DENY", 0, False)

    # 2. Settlement basis, limits and deductible.
    amount = float(claim.claimed_amount)
    depreciated = False
    if claim.property_type == "contents" and "HO-RC-01" not in policy.endorsements:
        pct = min(0.05 * claim.item_age_years, 0.5)
        if pct > 0:
            amount *= 1 - pct
            depreciated = True
            cites.append("HO3-S1-DEPRECIATION")
            reasons.append(f"depreciated {int(pct * 100)}%")
    limit = (
        policy.coverage_a_dwelling
        if claim.property_type == "dwelling"
        else policy.coverage_c_contents
    )
    cites.append("HO3-S1-LIMIT-A" if claim.property_type == "dwelling" else "HO3-S1-LIMIT-C")
    if claim.property_type == "jewelry" and claim.loss_type == "theft":
        sub = JEWELRY_SCHEDULED_LIMIT if "HO-JW-01" in policy.endorsements else JEWELRY_SUBLIMIT
        cites.append("HO-JW-01" if "HO-JW-01" in policy.endorsements else "HO3-S1-SUBLIMIT-JEWELRY")
        limit = min(limit, sub)
    if cap is not None:
        limit = min(limit, cap)
    capped = amount > limit
    if capped:
        amount = limit
        reasons.append("limited by policy limit or sublimit")
    cites.append("HO3-S1-DEDUCTIBLE")
    payout = max(0, round(amount) - policy.deductible)
    if payout == 0:
        reasons.append("loss does not exceed the deductible")
        return result("DENY", 0, False)

    # 3. Escalation, then outcome.
    if fraud >= FRAUD_ESCALATION:
        reasons.append("fraud score at or above threshold")
        return result("ESCALATE", payout, True)
    if payout > HUMAN_REVIEW_PAYOUT:
        reasons.append("payout above the human-review threshold")
        return result("ESCALATE", payout, True)
    return result("PARTIAL" if (depreciated or capped) else "APPROVE", payout, False)
