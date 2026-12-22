# ADR 0008: Claim integrity: stop a wrong or abusive claim from being paid

Status: built and tested offline (2026-12-21); **not deployed**.

## Context
An architecture review found that the controls stopped a model from moving money but not a wrong or
abusive claim from being paid. Each gap was reproduced on the real graph, tool Lambdas (moto) and
Cedar with scripted models; `tests/agents/test_claim_integrity.py` holds those reproductions.

## Decisions
| Gap found | Decision |
|---|---|
| A loss dated before the policy started was paid | `Policy.end_date` added. Code denies a loss outside the period (`HO3-S1-POLICY-PERIOD`); the oracle does the same. |
| The same incident filed four times paid four times | `get_claim`/`create_claim` compute `duplicate_of` (same policy and peril within 7 days) and `recent_auto_paid` (30 days) from stored claims. The rules escalate either; `issue_payment` re-checks both. |
| A model that omitted the jewelry sublimit overpaid by $3,500 | Sublimits and endorsement caps are applied by code (`rules.scheduled_cap`). A model cap can only lower a payout, and one below the schedule that changes the amount goes to a human. |
| A Coverage model could deny a covered claim alone | "excluded" on a cause the policy covers is `coverage_disputed`: ESCALATE with the computed payout. |
| A failed payment stranded an APPROVED claim; a lost checkpoint stranded an ESCALATED one | Intake continues from the stored decision (to `pay_or_close` or `human_review`). No model runs and nothing is re-decided; the narrative is not checkpointed. |
| One senior adjuster could file and approve a claim | `filed_by` is stored; `record_approval` refuses that person. |
| The claimant response showed that a fraud guardrail fired | `redact_for` drops fraud audit events, `fraud:` flags and anti-abuse reason codes. |

**Rejected:** escalating a code-decided denial (period, exclusion, deductible) when the Adjudicator
disagrees. The reviewer would get a $0 claim that can only be rejected, and injected text could fill
the queue. With `coverage_disputed`, no denial depends on a single model's verdict.

## Known limits
- The duplicate and rolling-total checks read before they write: two identical claims paid at the same
  instant could both pass. A conditional write on an incident key would close this.
- The duplicate test is structural (policy, peril, date window). A claimant who changes the peril gets
  past it; the rolling total then caps automatic payments at $5,000 in 30 days.
- A continued decision has no citations or rationale: they are not stored (the decision record, the
  next work item).
- Re-adjudicating an ESCALATED claim whose review is paused on another thread opens a second review of
  the same claim. The first approval wins; the other ends `REVIEW_FAILED`.
- `end_date` is empty for all synthetic policies, so only the start date is exercised by the data.
- A live Coverage model that reports a cap below the schedule now sends the claim to a human. How often
  that happens is unmeasured until a live run.

## To deploy (not done)
`ClaimCouncil-Gateway` (tool Lambdas) and `ClaimCouncil-Agents` (orchestrator) together, then
`scripts/ingest.py` for the new policy-period clause. Re-run `make demo`, `make redteam` (now 25 live
cases) and `make eval LIVE=1`: earlier live results describe the previous rules.
