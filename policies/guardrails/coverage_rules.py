"""The Automated Reasoning policy (ADR 0005): the claim-payout rules of rules.py written as formal
logic, so Bedrock can PROVE or refute a decision statement independently of our code.

The thresholds come from mcp_servers/common/limits.py (one definition for Lambda, Cedar and here).
The prose version is coverage_rules.md; tests keep the two in step. Variables are plain ints, reals
and booleans on purpose: the policy must translate our own generated statement
(agents/orchestrator/verify.py), not free text.
"""

from typing import Any

from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

VARIABLES: list[tuple[str, str, str]] = [
    ("depreciatedValue", "INT", "Depreciated value of the loss in whole dollars."),
    ("policyLimit", "INT", "Policy limit for the damaged property type in whole dollars."),
    ("hasCoverageCap", "BOOL", "True when a sublimit or endorsement cap applies to this loss."),
    ("coverageCap", "INT", "The sublimit or endorsement cap in dollars (0 when there is none)."),
    ("deductible", "INT", "The policy deductible in whole dollars."),
    ("payableBase", "INT", "Smallest of depreciated value, policy limit and the coverage cap."),
    ("payout", "INT", "The payout in whole dollars decided for the claim."),
    ("fraudScore", "NUMBER", "Fraud score from 0 to 1."),
    ("causeExcluded", "BOOL", "True when the cause of loss is excluded under the policy."),
    ("denied", "BOOL", "True when the claim is denied."),
    ("escalated", "BOOL", "True when the claim is sent to a human senior adjuster."),
]

# Rule ids must match ^[A-Z][0-9A-Z]{11}$ (CloudFormation validation): RULE + 8 digits. The comment
# on each rule says what it means; the numbering follows coverage_rules.md.
RULES: list[tuple[str, str]] = [
    ("RULE00000001", "(=> causeExcluded (= payout 0))"),
    ("RULE00000002", "(=> denied (= payout 0))"),
    ("RULE00000003", "(<= payableBase depreciatedValue)"),
    ("RULE00000004", "(<= payableBase policyLimit)"),
    ("RULE00000005", "(=> hasCoverageCap (<= payableBase coverageCap))"),
    (
        "RULE00000006",
        (
            "(or (= payableBase depreciatedValue) (= payableBase policyLimit)"
            " (and hasCoverageCap (= payableBase coverageCap)))"
        ),
    ),
    (
        "RULE00000007",
        (
            "(=> (and (not causeExcluded) (> payableBase deductible))"
            " (= payout (- payableBase deductible)))"
        ),
    ),
    (
        "RULE00000008",
        "(=> (and (not causeExcluded) (<= payableBase deductible)) (= payout 0))",
    ),
    ("RULE00000009", f"(=> (> payout {PAYMENT_LIMIT}) escalated)"),
    (
        "RULE00000010",
        f"(=> (and (>= fraudScore {FRAUD_LIMIT}) (> payout 0)) escalated)",
    ),
    ("RULE00000011", "(not (and denied escalated))"),
]


def definition() -> dict[str, Any]:
    """PolicyDefinition in the shape CloudFormation takes (Version, Variables, Rules, Types)."""
    return {
        "version": "1.0",
        "types": [],
        "variables": [{"name": n, "type": t, "description": d} for n, t, d in VARIABLES],
        "rules": [{"id": i, "expression": e} for i, e in RULES],
    }
