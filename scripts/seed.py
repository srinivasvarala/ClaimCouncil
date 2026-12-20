"""Load synthetic data into the DynamoDB tables.

Dry-run by default (prints what it would write). Writes only with --apply.
Usage: AWS_PROFILE=claimcouncil uv run python -m scripts.seed [--apply]
Golden labels (expected outcomes) are NEVER loaded: they are eval-only.
"""

import argparse
import json
from pathlib import Path

GEN = Path(__file__).resolve().parent.parent / "data" / "generated"
TABLES = {
    "policies": "claimcouncil-policies",
    "claims": "claimcouncil-claims",
    "vendor_watchlist": "claimcouncil-vendor-watchlist",
}


def load(name: str) -> list[dict]:
    return json.loads((GEN / f"{name}.json").read_text())


def build_items() -> dict[str, list[dict]]:
    """Map table name -> items. Pure function so it can be unit tested without AWS."""
    policies = load("policies")
    claims = [{**c, "status": "NEW"} for c in load("claims")]
    watchlist = [v for v in load("vendors") if v["watchlisted"]]
    return {
        TABLES["policies"]: policies,
        TABLES["claims"]: claims,
        TABLES["vendor_watchlist"]: watchlist,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write to DynamoDB (default: dry run)")
    args = ap.parse_args()
    items = build_items()
    if not args.apply:
        for table, rows in items.items():
            print(f"[dry-run] {table}: {len(rows)} items")
        return
    import boto3

    ddb = boto3.resource("dynamodb")
    for table, rows in items.items():
        with ddb.Table(table).batch_writer() as batch:
            for row in rows:
                batch.put_item(Item=row)
        print(f"wrote {len(rows)} items to {table}")


if __name__ == "__main__":
    main()
