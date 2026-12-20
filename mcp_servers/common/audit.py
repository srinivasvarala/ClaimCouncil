"""Append-only audit log. Lambda roles hold dynamodb:PutItem on this table and nothing else."""

import uuid
from datetime import UTC, datetime
from typing import Any

from . import store


def write(
    *,
    claim_id: str | None,
    tool: str,
    outcome: str,
    actor: str | None = None,
    groups: list[str] | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """outcome: ALLOWED | DENIED | ERROR. Never raises: a failed audit write is logged, not hidden."""
    ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    item = {
        "claim_id": claim_id or "-",
        "ts_seq": f"{ts}#{uuid.uuid4().hex[:8]}",
        "tool": tool,
        "outcome": outcome,
        "actor": actor or "unknown",
        "groups": groups or [],
        "detail": store.to_ddb(detail or {}),
    }
    try:
        store.table("AUDIT_TABLE").put_item(Item=item)
    except Exception as exc:  # noqa: BLE001 - audit must not mask the tool result
        print(f"AUDIT_WRITE_FAILED tool={tool} outcome={outcome} error={type(exc).__name__}")
