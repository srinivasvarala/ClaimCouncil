"""The decision record (ADR 0009): everything a decision was made from, so it can be explained and
replayed after the checkpoint and the traces have expired.

Built by code from graph state at commit time and written by record_decision in the same
transaction as the decision itself. State holds the SCREENED narrative only, so the record never
holds text the guardrail masked or withheld."""

import hashlib
import os
from functools import cache
from pathlib import Path
from typing import Any

from opentelemetry import trace

from agents.orchestrator.state import ClaimState
from agents.shared import config

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_VERSION = 1
ROLES = ("intake", "coverage", "fraud", "valuation", "adjudicator", "comms")
# Prompts and rules live in these files, so their hashes say which prompts and rules decided.
VERSIONED = (
    "agents/orchestrator/rules.py",
    "agents/orchestrator/verify.py",
    "agents/orchestrator/nodes/intake.py",
    "agents/orchestrator/nodes/coverage.py",
    "agents/orchestrator/nodes/adjudicate.py",
    "agents/fraud/agent.py",
    "agents/shared/prompts.py",
    "mcp_servers/common/limits.py",
)
MAX_EVIDENCE_CHARS = 40_000


@cache
def _file_hashes() -> dict[str, str]:
    return {
        name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()[:16]
        for name in VERSIONED
        if (ROOT / name).exists()
    }


def versions() -> dict[str, Any]:
    return {
        "models": {role: config.model_id(role) for role in ROLES},
        "files": _file_hashes(),
        "guardrail": {
            "id": os.environ.get("GUARDRAIL_ID", ""),
            "version": os.environ.get("GUARDRAIL_VERSION", ""),
        },
    }


def _trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else ""


def trim_evidence(evidence: list[dict[str, str]]) -> list[dict[str, str]]:
    """Unique retrieved passages in order, within a size cap."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    used = 0
    for hit in evidence:
        text = hit.get("text", "")
        if text in seen or used + len(text) > MAX_EVIDENCE_CHARS:
            continue
        seen.add(text)
        used += len(text)
        out.append({"source": hit.get("source", ""), "text": text})
    return out


def build(state: ClaimState) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "claim": state.get("claim"),
        "policy": state.get("policy"),
        "outputs": {
            name: state.get(name)
            for name in ("intake", "coverage", "fraud", "valuation", "proposal")
        },
        "evidence": state.get("evidence") or [],
        "guardrail": list(state.get("guardrail") or []),
        "decision": state.get("decision"),
        "audit": list(state.get("audit") or []),
        "versions": versions(),
        "trace_id": _trace_id(),
    }
