"""Show or change how much the system may do on its own (ADR 0010). Takes effect on the next claim;
no redeploy. Needs the operator's AWS credentials: no agent role can read or write this.

    uv run python -m scripts.autonomy                                   # show
    uv run python -m scripts.autonomy --kill on                         # stop automatic payments
    uv run python -m scripts.autonomy --default recommend
    uv run python -m scripts.autonomy --loss-type theft --level shadow  # one cause of loss
    uv run python -m scripts.autonomy --max-auto-payout 1000
"""

import argparse
import json
from datetime import UTC, datetime
from typing import Any, get_args

import boto3

from agents.shared import config
from agents.shared.schemas import CauseOfLoss
from mcp_servers.common import audit, store
from mcp_servers.common.autonomy import CONTROL_ID, Level, Settings

TABLE = "claimcouncil-controls"
AUDIT_TABLE = "claimcouncil-audit-log"


def apply(current: Settings, args: argparse.Namespace) -> Settings:
    new = current.model_dump()
    if args.kill:
        new["kill_switch"] = args.kill == "on"
    if args.default:
        new["default"] = args.default
    if args.max_auto_payout is not None:
        new["max_auto_payout"] = args.max_auto_payout
    if args.loss_type:
        new["by_loss_type"] = {**new["by_loss_type"], args.loss_type: args.level}
    return Settings.model_validate(new)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.autonomy")
    ap.add_argument("--kill", choices=["on", "off"])
    ap.add_argument("--default", choices=get_args(Level))
    ap.add_argument("--loss-type", choices=get_args(CauseOfLoss))
    ap.add_argument("--level", choices=get_args(Level))
    ap.add_argument("--max-auto-payout", type=int)
    args = ap.parse_args(argv)
    if bool(args.loss_type) != bool(args.level):
        ap.error("--loss-type and --level go together")

    table = boto3.resource("dynamodb", config.region()).Table(TABLE)
    item = table.get_item(Key={"control_id": CONTROL_ID}).get("Item") or {}
    current = Settings.model_validate(store.from_ddb(item))
    new = apply(current, args)
    if new != current:
        row: dict[str, Any] = {"control_id": CONTROL_ID, **new.model_dump()}
        row["updated_at"] = datetime.now(UTC).isoformat()
        table.put_item(Item=row)
        import os

        os.environ.setdefault("AUDIT_TABLE", AUDIT_TABLE)
        audit.write(
            claim_id=None,
            tool="autonomy",
            outcome="ALLOWED",
            actor="operator",
            detail=new.model_dump(),
        )
    print(json.dumps(new.model_dump(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
