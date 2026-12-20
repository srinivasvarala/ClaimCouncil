# ADR 0002: Aurora Serverless v2 (pgvector) as the Knowledge Base vector store

Date: 2026-12-20. Status: accepted.

## Context
The project needs hybrid (semantic + keyword) RAG at minimum cost. Policy codes such as `HO-FL-01` need exact keyword matching.

## Options
| Option | Hybrid | Idle cost | Verdict |
|---|---|---|---|
| OpenSearch Serverless | yes | high, at least about 2 OCU always on | rejected: cost |
| S3 Vectors | no (semantic only, per AWS docs) | very low | rejected: fails requirement |
| Aurora Serverless v2 + pgvector | yes (since Apr 2025) | storage only when paused | **chosen** |

## Decision
Aurora PostgreSQL 16.x Serverless v2, min capacity 0 ACU, Data API on, GIN full-text index on the chunk text. Prices (us-east-1): $0.12/ACU-hr, $0.10/GB-month, $0.20/M I/O.

## Risks and mitigations
- Cold start after auto-pause (~15 s, 30 s+ after a day): retry with backoff in seed/ingest code; test KB ingestion and retrieval from a paused state.
- Silent fallback to semantic search if the text index is missing: eval compares hybrid vs. semantic recall on exact-code queries.
- If the cold start breaks Bedrock KB calls, fall back to min 0.5 ACU for short sessions, or the custom retriever in `agents/shared/retriever.py`.

## Measured (2026-12-20)
- Aurora PG 16.13 Serverless v2, min 0 / max 2 ACU, Data API enabled, deployed with CDK in about 8.5 minutes.
- Auto-pause works. The cluster paused about 25 minutes after creation; until then it stayed at the 2 ACU max.
- Cold start through the Data API: `DatabaseResumingException` on the first calls, success about 16 s after the first call. Callers must retry (see `scripts/aurora_setup.py`).
- KB table created with pgvector 0.8.1: HNSW (cosine), GIN full-text (`english`), GIN on `custom_metadata`.
- The KB uses the generated admin credential (POC shortcut; a least-privilege `bedrock_user` would be the production choice).

## Bedrock KB on a paused cluster (2026-12-20)
- The KB creates fine on a warm cluster (Bedrock checks DB access at creation, so warm it first with `scripts/warmup.py`).
- The first `Retrieve` against an auto-paused cluster fails after ~4 s with a `ValidationException` ("...resuming after being auto-paused"). Bedrock does not retry. A retry ~10 s later succeeded (1.4 s).
- Mitigation: `agents/shared/retriever.py` wraps Retrieve with resume-aware retry/backoff (unit-tested); ingestion and eval scripts warm the database first.
- Hybrid search works on Aurora (verified, not a silent fallback): MRR 0.875 vs 0.397 for semantic-only. See `docs/results/retrieval.md`.
- Chunk size: 1500/300 tokens returned about whole documents; 250/100 gives about one clause per chunk.
