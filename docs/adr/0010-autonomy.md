# ADR 0010: Autonomy levels per cause of loss, with a kill switch

Status: built and tested offline (2026-12-22); **not deployed**.

## Decision
| Level | Effect |
|---|---|
| `shadow` | Decisions are recorded; the payment tool issues nothing, approved or not |
| `recommend` | Every payment needs a senior adjuster |
| `auto` | Payments under the limits go out alone (the behaviour before this ADR, and the default) |

Plus `max_auto_payout` (can only lower the $5,000 limit) and `kill_switch` (turns `auto` into
`recommend`). One item in `claimcouncil-controls`, changed by `scripts/autonomy.py` with no redeploy.
Enforced twice: the rules escalate so a claim waits for a person, and `issue_payment` re-reads the
setting, so a switch flipped after a decision still holds. No agent role can read or write the table.

No setting means `auto`, so a fresh deploy behaves as before. A setting that cannot be read or parsed
means a human approves everything.

## Limits
- Denials stay automatic at every level: a reviewer could only reject a $0 claim.
- An unreadable table gives `recommend`, not `shadow`.
- Nothing decides when a cause of loss may be promoted; that needs eval evidence and a person.
- Who changed the setting is recorded only as "operator" (CloudTrail has the identity).
