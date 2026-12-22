# Claim payout rules (source of the Automated Reasoning policy)

These are the rules `agents/orchestrator/rules.py` applies, written so Bedrock Automated Reasoning
can check a decision against them. The formal version is `coverage_rules.py`; a test keeps the
thresholds in step with `mcp_servers/common/limits.py`.

All amounts are whole US dollars.

1. **Payable base.** It is the smallest of the depreciated value, the policy limit and the coverage
   cap (when a cap applies).
2. **Payout.** When the cause of loss is not excluded, the payout is the payable base minus the
   deductible, or 0 when the payable base does not exceed the deductible.
3. **Exclusions.** An excluded cause of loss pays 0, and so does a loss dated outside the policy
   period (it is reported to the check as an excluded cause). A denied claim pays 0.
4. **Human review.** A payout above 5,000 needs a senior adjuster. A fraud score of 0.7 or more
   with a payout above 0 needs a senior adjuster. A denied claim is not escalated.

These are not all of the code's routing rules: duplicate claims, the 30-day automatic-payment limit
and disputed coverage also go to a person (ADR 0008) and are not checked here.

A large language model never sets these numbers: code applies them, and Automated Reasoning checks
the result as a second, independent opinion (ADR 0005).
