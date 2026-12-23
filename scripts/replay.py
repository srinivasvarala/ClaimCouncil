"""Replay a stored decision and show what would differ now (ADR 0009). Writes nothing, pays nothing.

    uv run python -m scripts.replay C-1001                 # today's rules, free
    uv run python -m scripts.replay C-1001 --models        # also re-run Coverage + Adjudicator (cents)
    uv run python -m scripts.replay C-1001 --models --adjudicator-model <model id>
    uv run python -m scripts.replay --file record.json     # a saved record; no AWS needed
    uv run python -m scripts.replay --overrides            # decisions a human rejected

Records are read from DynamoDB with the operator's own credentials; no agent role can read them."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key

from agents.orchestrator.replay import diff, model_replay, rules_replay
from agents.shared import config

TABLE = "claimcouncil-decision-records"


def _table() -> Any:
    return boto3.resource("dynamodb", config.region()).Table(TABLE)


def rows_for(claim_id: str) -> list[dict[str, Any]]:
    return _table().query(KeyConditionExpression=Key("claim_id").eq(claim_id))["Items"]


def rejected() -> list[dict[str, Any]]:
    """Claims a senior adjuster turned down: candidates for new golden cases (a person labels them)."""
    table, out, kwargs = _table(), [], {"FilterExpression": Attr("kind").eq("review")}
    while True:
        page = table.scan(**kwargs)
        out += [r for r in page["Items"] if not json.loads(r["record"])["approve"]]
        if "LastEvaluatedKey" not in page:
            return out
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _models(record: dict[str, Any], adjudicator: str | None) -> dict[str, Any]:
    from agents.shared.guardrail import FakeGuardrail
    from agents.shared.llm import BedrockLLM, GuardedLLM

    guard = FakeGuardrail()

    def llm(role: str) -> Any:
        model = adjudicator if role == "adjudicator" else None
        return GuardedLLM(BedrockLLM(role, model=model), guard)

    return model_replay(record, llm, guard)


def stored(record: dict[str, Any]) -> list[str]:
    """What else the record holds, so a reader can see the decision can be explained later."""
    v = record.get("versions") or {}
    lines = [
        f"  agent outputs: {', '.join(k for k, o in (record.get('outputs') or {}).items() if o)}",
        f"  policy passages retrieved: {len(record.get('evidence') or [])}",
    ]
    lines += [f"  model ({role}): {model}" for role, model in (v.get("models") or {}).items()]
    files = v.get("files") or {}
    lines.append(f"  prompt and rule files hashed: {len(files)}")
    lines += [f"    {name}  {digest}" for name, digest in list(files.items())[:2]]
    lines.append(f"  guardrail version: {(v.get('guardrail') or {}).get('version') or 'n/a'}")
    lines.append(f"  trace id: {record.get('trace_id') or 'n/a'}")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.replay")
    ap.add_argument("claim_id", nargs="?")
    ap.add_argument("--file", type=Path, help="a saved decision record (JSON)")
    ap.add_argument("--models", action="store_true", help="re-run the models (paid Bedrock calls)")
    ap.add_argument("--adjudicator-model", help="model id to use instead of the configured one")
    ap.add_argument("--overrides", action="store_true", help="list decisions a human rejected")
    args = ap.parse_args(argv)
    if args.overrides:
        for row in rejected():
            print(f"{row['claim_id']}  {row['seq']}  {json.loads(row['record']).get('note') or ''}")
        return 0
    if args.file:
        record = json.loads(args.file.read_text())
    else:
        if not args.claim_id:
            ap.error("give a claim id or --file")
        decisions = [r for r in rows_for(args.claim_id) if r["kind"] == "decision"]
        if not decisions:
            print(f"no decision record for {args.claim_id}", file=sys.stderr)
            return 1
        record = json.loads(decisions[-1]["record"])
    before = record["decision"]
    print(f"{before['claim_id']}: recorded {before['decision']} {before['payout']}")
    print(f"  rationale: {before['rationale']}")
    print(f"  citations: {', '.join(before['citations'])}")
    print("\n".join(stored(record)))
    changed = diff(before, rules_replay(record))
    print(f"today's rules: {json.dumps(changed) if changed else 'no difference'}")
    if args.models:
        changed = diff(before, _models(record, args.adjudicator_model))
        print(f"today's models: {json.dumps(changed) if changed else 'no difference'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
