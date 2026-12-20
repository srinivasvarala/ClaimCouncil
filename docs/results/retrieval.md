# Retrieval eval: semantic vs hybrid vs hybrid + rerank

Run: 2026-12-20, `uv run python -m evals.retrieval_eval` (k=5, 30 queries: 15 exact-code, 15 natural-language).
Knowledge Base: Aurora PostgreSQL pgvector, Titan Embeddings v2, hierarchical chunking (250/100 tokens, ~760 chars per returned chunk).
A retrieved chunk counts as relevant if it contains the expected `[ID]` marker, so labels do not depend on chunking.

| Config | recall@1 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|
| Semantic only | 0.10 | 0.60 | 1.00 | 0.397 |
| Hybrid (semantic + keyword) | 0.77 | 0.97 | 1.00 | **0.875** |
| Hybrid + Cohere Rerank 3.5 | **0.80** | 0.90 | 0.97 | 0.867 |

By query type (MRR):

| Config | Exact-code queries | Natural-language queries |
|---|---|---|
| Semantic only | 0.469 | 0.326 |
| Hybrid | 0.900 | 0.850 |
| Hybrid + rerank | **0.967** | 0.767 |

## Findings
- **Hybrid more than doubles MRR** (0.40 to 0.88) and lifts recall@1 from 0.10 to 0.77. Policy codes like `HO-FL-01` need keyword matching; pure embeddings often rank them 2nd-5th.
- **Rerank helps exact codes** (recall@1 0.93) **but hurts natural-language queries** (MRR 0.85 to 0.77) and missed one query completely (Q27, "what happens to my coverage if the house sits empty for months": the reranker preferred the vandalism clause, which also mentions vacancy). On this small corpus hybrid alone is the better default.
- **recall@5 is saturated** for the first two configs: the corpus has only 45 clauses, so any top-5 usually contains the answer. recall@1 and MRR are the informative metrics.
- **Chunk size matters for measurement.** With 1500/300-token chunks each result was about a whole document (~2,000 chars), recall was 1.0 everywhere, and the semantic-vs-hybrid gap looked smaller (MRR 0.61 vs 0.93).
- **Caveats:** 30 queries on a 45-clause synthetic corpus. Differences of one query are 0.033 in recall, so the hybrid vs hybrid+rerank gap is within noise. Treat the semantic vs hybrid gap as the solid result.
- **Cost:** rerank is $0.002 per search unit (Cohere Rerank 3.5, AWS Marketplace, usage-based, no monthly fee). The whole eval costs a few cents.
