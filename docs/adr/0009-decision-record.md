# ADR 0009: One append-only decision record, written with the decision, and replay

Status: built and tested offline (2026-12-22); **not deployed**.

## Context
Rationale, citations and agent outputs lived only in checkpoints and traces that expire in 3 days
(FR-10 was partly met). A decision could not be explained or re-run later.

## Decision
- `record_decision` takes `record_json` and writes it to `claimcouncil-decision-records` **in the same
  transaction** as the claim update: no stored decision without its record. A record that names a
  different claim, decision or amount is refused.
- The record holds the claim as the agents saw it (screened narrative), the policy, every agent
  output, the passages Coverage retrieved, guardrail flags, the decision, audit events, model ids,
  hashes of the prompt and rule files, guardrail version and trace id. A human review adds a row.
- The claims tool has `PutItem` only; no agent role can read the table.
- `scripts/replay.py` re-runs today's rules (free) or Coverage and the Adjudicator against the same
  passages (`--models`). `--overrides` lists decisions a human rejected, as candidates for new golden
  cases that a person labels.

**Rejected:** S3 with Object Lock. A locked object blocks `make destroy`, which a disposable POC
needs; governance mode only helps if teardown is given the bypass right.

## Limits
- Append-only by IAM and code, not immutable: an account administrator can change a row and its hash.
- The record is built by the orchestrator, so it shows what that process says it saw.
- The screened narrative is a second copy of claimant text, with no retention limit.
- A replay reuses the stored fraud assessment and valuation, and the stored claim facts (including the
  duplicate and autonomy values of that day).
- Not verified live: the size of `record_json` under AgentCore Policy evaluation. Gateway's payload
  quota (6 MB) is far above it.
