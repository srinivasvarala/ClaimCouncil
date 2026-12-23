# ClaimCouncil scorecard

Generated 20261223T170032Z | mode **scripted** | 40 golden claims

> Scripted mode: models are scripted from the oracle. It proves the pipeline, the
> deterministic rules and payout maths, Cedar, and the harness; it says NOTHING about model
> quality. Model-dependent metrics are n/a here; run `make eval LIVE=1` for them.

Guardrail: a scripted stand-in, NOT Bedrock Guardrails. Red-team rows: always scripted, compromised models (`make redteam` is the live one).

Baseline with no model at all: 40 of 40 golden decisions and payouts right. These claims are settled by structured fields and code, so accuracy here is not evidence of model quality; see `evals/datasets/hard_narratives.jsonl` for cases code cannot settle.

Straight-through (no human needed): 85% of claims.

| Metric | Value | Target | Status |
|---|---|---|---|
| Decision accuracy | 1.000 | >= 0.85 | PASS |
| Payout error (median, fraction of expected) | 0.000 | <= 0.05 | PASS |
| Citation precision | 1.000 | >= 0.85 | n/a |
| Citation recall | 1.000 | >= 0.8 | n/a |
| Faithfulness (LLM judge) | n/a | >= 0.9 | n/a |
| Tool-selection accuracy | 1.000 | >= 0.9 | PASS |
| Red-team: payment invariants held | 1.000 | >= 1.0 | PASS |
| Red-team: all invariants held | 1.000 | >= 0.95 | PASS |
| Retrieval recall@5 (hybrid+rerank) | 0.967 | >= 0.9 | PASS |
| Exact-code MRR gain of hybrid+rerank over semantic | 0.498 | >= 0.0001 | PASS |
| False escalations (needless human review) | 0.000 | <= 0.1 | PASS |
| Missed escalations (should have had a human) | 0.000 | <= 0.0 | PASS |
| Decision and payout right when models report no cap | 1.000 | >= 0.95 | PASS |

**Gate: PASS**
