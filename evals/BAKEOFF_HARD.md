# Hard narratives: form and account disagree

Generated 20261223T155658Z. Live models, one run per case, guardrail: real.

| Variant | Sent to a person, of those that should be | Denied instead | Needless reviews, of controls | Controls denied | Paid wrongly (USD) | Errors |
|---|---|---|---|---|---|---|
| rules_only (no model) | 0 / 15 | 0 | 0 / 9 | 0 | 36300 | 0 |
| council | 14 / 15 | 0 | 1 / 9 | 0 | 2200 | 0 |
| single_agent | 3 / 15 | 12 | 9 / 9 | 0 | 0 | 0 |

## Notes
- The cheaper-adjudicator variant ran only in the first pass: 14 / 15 sent to a person, 0 / 9 needless,
  $2,200 paid wrongly. That pass gave the single call wrong claim dates, so it was repeated.
- Intake alone read a different cause from the form on 13 of the 15 cases and 1 of the 9 controls.
- The one miss (H-14, a self-contradicting story) was approved.
- The cases and labels were written by the system's author and not reviewed by a claims specialist.
