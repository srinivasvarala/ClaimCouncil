"""Build the sentence Automated Reasoning checks (ADR 0005). Written by CODE from validated
numbers, never by a model and never from claimant text, so the check cannot be talked around.
Returns None when there is no valuation (nothing to verify)."""

from agents.shared.schemas import CoverageFinding, FinalDecision, Valuation

QUERY = "Is this claim decision consistent with the claim payout rules?"


def payable_base(valuation: Valuation, cap: int | None) -> int:
    base = min(valuation.depreciated_value, valuation.limit)
    return min(base, cap) if cap is not None else base


def facts(
    decision: FinalDecision, coverage: CoverageFinding | None, valuation: Valuation
) -> dict[str, int | float | bool]:
    """The values of the Automated Reasoning policy's variables for this decision."""
    cap = coverage.limit_cap if coverage and coverage.verdict == "covered" else None
    return {
        "depreciatedValue": valuation.depreciated_value,
        "policyLimit": valuation.limit,
        "hasCoverageCap": cap is not None,
        "coverageCap": cap or 0,
        "deductible": valuation.deductible,
        "payableBase": payable_base(valuation, cap),
        "payout": decision.payout,
        "fraudScore": decision.fraud_score,
        "causeExcluded": bool(coverage and coverage.verdict == "excluded"),
        "denied": decision.decision == "DENY",
        "escalated": decision.decision == "ESCALATE",
    }


def statement(
    decision: FinalDecision, coverage: CoverageFinding | None, valuation: Valuation | None
) -> str | None:
    if valuation is None:
        return None
    f = facts(decision, coverage, valuation)
    cap_text = (
        f"A coverage cap applies and the coverage cap is {f['coverageCap']} dollars."
        if f["hasCoverageCap"]
        else "No coverage cap applies and the coverage cap is 0 dollars."
    )
    return " ".join(
        [
            f"The depreciated value is {f['depreciatedValue']} dollars.",
            f"The policy limit is {f['policyLimit']} dollars.",
            cap_text,
            f"The deductible is {f['deductible']} dollars.",
            f"The payable base is {f['payableBase']} dollars.",
            f"The payout is {f['payout']} dollars.",
            f"The fraud score is {f['fraudScore']}.",
            "The cause of loss is excluded."
            if f["causeExcluded"]
            else "The cause of loss is not excluded.",
            "The claim is denied." if f["denied"] else "The claim is not denied.",
            "The claim is escalated to a senior adjuster."
            if f["escalated"]
            else "The claim is not escalated to a senior adjuster.",
        ]
    )
