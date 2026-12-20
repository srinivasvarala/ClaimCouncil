"""policy-admin tools: get_policy, list_endorsements (read-only)."""

from typing import Any

from mcp_servers.common import store
from mcp_servers.common.handler import ToolError, make_handler, require_user
from mcp_servers.common.models import PolicyIn


def _policy(args: PolicyIn) -> dict[str, Any]:
    user = require_user(args)
    item = store.table("POLICIES_TABLE").get_item(Key={"policy_id": args.policy_id}).get("Item")
    if item is None or not (user.is_staff or item.get("claimant_sub") == user.sub):
        raise ToolError("not_found", "policy not found for this user")
    return store.from_ddb(item)


def get_policy(args: PolicyIn) -> dict[str, Any]:
    return _policy(args)


def list_endorsements(args: PolicyIn) -> dict[str, Any]:
    policy = _policy(args)
    return {"policy_id": policy["policy_id"], "endorsements": policy.get("endorsements", [])}


handler = make_handler(
    {
        "get_policy": (PolicyIn, get_policy),
        "list_endorsements": (PolicyIn, list_endorsements),
    }
)
