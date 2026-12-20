"""Retrieval eval: semantic vs hybrid vs hybrid+rerank on evals/datasets/retrieval.jsonl.

A retrieved chunk is relevant if its text contains the expected "[ID]" marker (chunking-proof).
Metrics: recall@k (any expected id found in top-k) and MRR, split by query type (exact/semantic).
Usage: AWS_PROFILE=claimcouncil uv run python -m evals.retrieval_eval [--k 5]
"""

import argparse
import json
import statistics
from datetime import UTC, datetime
from pathlib import Path

import boto3

from agents.shared.retriever import retrieve as shared_retrieve
from scripts.warmup import warm

ROOT = Path(__file__).resolve().parent
RERANK_MODEL = "cohere.rerank-v3-5:0"
CONFIGS = {
    "semantic": {"type": "SEMANTIC", "rerank": False},
    "hybrid": {"type": "HYBRID", "rerank": False},
    "hybrid+rerank": {"type": "HYBRID", "rerank": True},
}


def kb_id() -> str:
    cf = boto3.client("cloudformation")
    outs = cf.describe_stacks(StackName="ClaimCouncil-KnowledgeBase")["Stacks"][0]["Outputs"]
    return next(o["OutputValue"] for o in outs if o["OutputKey"] == "KnowledgeBaseId")


def retrieve(client, kb: str, query: str, cfg: dict, k: int, region: str) -> list[str]:
    arn = f"arn:aws:bedrock:{region}::foundation-model/{RERANK_MODEL}" if cfg["rerank"] else None
    hits = shared_retrieve(client, kb, query, k=k, search_type=cfg["type"], rerank_model_arn=arn)
    return [h["text"] for h in hits]


def first_hit_rank(chunks: list[str], expected: list[str]) -> int | None:
    for rank, text in enumerate(chunks, 1):
        if any(f"[{e}]" in text for e in expected):
            return rank
    return None


def summarize(rows: list[dict], qtype: str | None) -> dict:
    sel = [r for r in rows if qtype is None or r["type"] == qtype]
    out = {
        f"recall@{k}": round(
            sum(r["rank"] is not None and r["rank"] <= k for r in sel) / len(sel), 3
        )
        for k in (1, 3, 5)
    }
    out["mrr"] = round(statistics.mean(1 / r["rank"] if r["rank"] else 0 for r in sel), 3)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--k", type=int, default=5)
    args = ap.parse_args()
    queries = [
        json.loads(line)
        for line in (ROOT / "datasets" / "retrieval.jsonl").read_text().splitlines()
    ]
    region = boto3.session.Session().region_name or "us-east-1"
    print(f"database ready after {warm():.1f}s")
    client, kb = boto3.client("bedrock-agent-runtime"), kb_id()

    results: dict = {}
    for name, cfg in CONFIGS.items():
        rows = []
        for q in queries:
            chunks = retrieve(client, kb, q["query"], cfg, args.k, region)
            rank = first_hit_rank(chunks, q["expected_ids"])
            rows.append(
                {"id": q["id"], "type": q["type"], "rank": rank, "chars": [len(c) for c in chunks]}
            )
        results[name] = {t or "all": summarize(rows, t) for t in (None, "exact", "semantic")}
        results[name]["misses"] = [r["id"] for r in rows if r["rank"] is None]
        results[name]["avg_chunk_chars"] = round(
            statistics.mean(c for r in rows for c in r["chars"])
        )
        print(name, json.dumps(results[name]))

    out = ROOT / "results"
    out.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (out / f"retrieval_{stamp}.json").write_text(
        json.dumps({"k": args.k, "results": results}, indent=2)
    )


if __name__ == "__main__":
    main()
