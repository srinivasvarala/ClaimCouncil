"""Hybrid retrieval against the Bedrock Knowledge Base, resilient to Aurora auto-pause.

Measured behavior (2026-12-20): the first Retrieve on a paused (0 ACU) cluster fails after ~4 s with
a ValidationException whose message says the Aurora instance "is resuming after being auto-paused".
Bedrock does not retry; callers must. Resume takes ~15 s, so we retry with backoff.
"""

import time
from collections.abc import Callable
from typing import Any

RESUME_MARKER = "resuming after being auto-paused"


def is_resuming(error: Exception) -> bool:
    return RESUME_MARKER in str(error)


def with_resume_retry[T](call: Callable[[], T], attempts: int = 6, base_delay: float = 5.0) -> T:
    """Run `call`, retrying only when the database is resuming from auto-pause."""
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except Exception as e:
            if not is_resuming(e) or attempt == attempts:
                raise
            time.sleep(base_delay * attempt)
    raise AssertionError("unreachable")


def retrieve(
    client: Any,
    kb_id: str,
    query: str,
    *,
    k: int = 5,
    search_type: str = "HYBRID",
    metadata_filter: dict | None = None,
    rerank_model_arn: str | None = None,
) -> list[dict]:
    """Return KB results (text, source, score). Hybrid by default; optional metadata filter/rerank."""
    vec: dict[str, Any] = {
        "numberOfResults": 20 if rerank_model_arn else k,
        "overrideSearchType": search_type,
    }
    if metadata_filter:
        vec["filter"] = metadata_filter
    if rerank_model_arn:
        vec["rerankingConfiguration"] = {
            "type": "BEDROCK_RERANKING_MODEL",
            "bedrockRerankingConfiguration": {
                "modelConfiguration": {"modelArn": rerank_model_arn},
                "numberOfRerankedResults": k,
            },
        }
    res = with_resume_retry(
        lambda: client.retrieve(
            knowledgeBaseId=kb_id,
            retrievalQuery={"text": query},
            retrievalConfiguration={"vectorSearchConfiguration": vec},
        )
    )
    return [
        {
            "text": r["content"]["text"],
            "source": r.get("location", {}).get("s3Location", {}).get("uri", ""),
            "score": r.get("score"),
        }
        for r in res["retrievalResults"][:k]
    ]
