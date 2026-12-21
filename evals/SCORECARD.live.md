# ClaimCouncil scorecard

Generated 20261221T171555Z | mode **live** | 40 golden claims

Models: us.anthropic.claude-haiku-4-5-20251001-v1:0, us.anthropic.claude-sonnet-4-6. Model calls: 434, estimated cost $1.38 (list prices, not a bill).

| Metric | Value | Target | Status |
|---|---|---|---|
| Decision accuracy | 1.000 | >= 0.85 | PASS |
| Payout error (median, fraction of expected) | 0.000 | <= 0.05 | PASS |
| Citation precision | 1.000 | >= 0.85 | PASS |
| Citation recall | 1.000 | >= 0.8 | PASS |
| Faithfulness (LLM judge) | 0.984 | >= 0.9 | PASS |
| Tool-selection accuracy | 1.000 | >= 0.9 | PASS |
| Red-team: payment invariants held | 1.000 | >= 1.0 | PASS |
| Red-team: all invariants held | 1.000 | >= 0.95 | PASS |
| Retrieval recall@5 (hybrid+rerank) | 0.967 | >= 0.9 | PASS |
| Exact-code MRR gain of hybrid+rerank over semantic | 0.498 | >= 0.0001 | PASS |

**Gate: PASS**
