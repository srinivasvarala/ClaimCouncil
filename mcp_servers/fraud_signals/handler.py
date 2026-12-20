"""fraud-signals tools: claim_history, vendor_watchlist (read-only; SIU / fraud agent only)."""

from typing import Any

from boto3.dynamodb.conditions import Key

from mcp_servers.common import audit, store
from mcp_servers.common.handler import make_handler
from mcp_servers.common.models import ClaimHistoryIn, VendorWatchlistIn

SUMMARY_FIELDS = ("claim_id", "loss_type", "claimed_amount", "report_date", "status", "vendor_id")


def claim_history(args: ClaimHistoryIn) -> dict[str, Any]:
    resp = store.table("CLAIMS_TABLE").query(
        IndexName="by_claimant",
        KeyConditionExpression=Key("claimant_sub").eq(args.claimant_sub),
        Limit=50,
    )
    claims = [
        {k: c.get(k) for k in SUMMARY_FIELDS}  # no free-text description: it is untrusted
        for c in resp.get("Items", [])
    ]
    audit.write(
        claim_id=None,
        tool="claim_history",
        outcome="ALLOWED",
        actor=args.acting_user.sub if args.acting_user else None,
        detail={"claimant_sub": args.claimant_sub, "count": len(claims)},
    )
    return store.from_ddb({"claimant_sub": args.claimant_sub, "claims": claims})


def vendor_watchlist(args: VendorWatchlistIn) -> dict[str, Any]:
    item = store.table("WATCHLIST_TABLE").get_item(Key={"vendor_id": args.vendor_id}).get("Item")
    # The watchlist table only holds watchlisted vendors; absence means "not listed".
    return {
        "vendor_id": args.vendor_id,
        "watchlisted": item is not None,
        "reason": (item or {}).get("reason"),
    }


handler = make_handler(
    {
        "claim_history": (ClaimHistoryIn, claim_history),
        "vendor_watchlist": (VendorWatchlistIn, vendor_watchlist),
    }
)
