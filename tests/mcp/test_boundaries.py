"""Structural guards: the eval oracle never ships, and tool schemas match the models."""

import ast
from pathlib import Path

from mcp_servers.tool_schemas import TARGETS, tool_definitions

ROOT = Path(__file__).resolve().parents[2]


def test_runtime_code_never_imports_the_eval_oracle_or_data_package():
    for path in (ROOT / "mcp_servers").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            assert not any(n.split(".")[0] in {"data", "evals"} for n in names), path


def test_tool_names_are_unique_and_match_the_spec():
    names = {t: sorted(tools) for t, tools in TARGETS.items()}
    assert names == {
        "claims-system": [
            "create_claim",
            "get_claim",
            "issue_payment",
            "record_approval",
            "record_decision",
            "update_claim",
        ],
        "fraud-signals": ["claim_history", "vendor_watchlist"],
        "policy-admin": ["get_policy", "list_endorsements"],
    }


def test_schemas_use_only_gateway_supported_keys():
    allowed = {"type", "description", "properties", "items", "required"}

    def walk(node):
        assert set(node) <= allowed, set(node) - allowed
        for child in node.get("properties", {}).values():
            walk(child)
        if "items" in node:
            walk(node["items"])

    for target in TARGETS:
        for tool in tool_definitions(target):
            walk(tool["inputSchema"])
            assert tool["inputSchema"]["type"] == "object"


def test_acting_user_is_optional_in_every_schema():
    for target in TARGETS:
        for tool in tool_definitions(target):
            assert "acting_user" not in tool["inputSchema"].get("required", [])


def test_user_required_tools_match_cedar_and_the_lambdas():
    """The interceptor, Cedar and the Lambdas must agree on which tools need a verified user."""
    import re

    from mcp_servers.claims_system.handler import handler as claims
    from mcp_servers.policy_admin.handler import handler as policy_admin
    from mcp_servers.tool_schemas import USER_REQUIRED
    from tests.mcp.conftest import call

    # Cedar: every action in a policy that requires `has acting_user`.
    cedar = set()
    for path in (ROOT / "policies" / "cedar").glob("*.cedar"):
        text = path.read_text()
        if "has acting_user" in text:
            cedar |= {a.split("___")[1] for a in re.findall(r'Action::"([^"]+)"', text)}
    assert cedar == USER_REQUIRED

    # Lambdas: each user-required tool refuses to run without an identity (no table access needed).
    handlers = {
        "claims-system": claims,
        "policy-admin": policy_admin,
    }
    minimal = {
        "create_claim": {
            "policy_id": "P-1",
            "loss_type": "fire",
            "property_type": "dwelling",
            "loss_date": "2026-12-01",
            "claimed_amount": 1,
            "description": "x",
        },
        "get_claim": {"claim_id": "C-1"},
        "update_claim": {"claim_id": "C-1", "status": "NEW"},
        "record_decision": {
            "claim_id": "C-1",
            "decision": "DENY",
            "payout": 0,
            "fraud_score": 0.0,
            "record_json": "{}",
        },
        "record_approval": {"claim_id": "C-1", "approve": True, "approved_amount": 1},
        "issue_payment": {"claim_id": "C-1", "amount": 1, "fraud_score": 0.0},
        "get_policy": {"policy_id": "P-1"},
        "list_endorsements": {"policy_id": "P-1"},
    }
    for target, tools in TARGETS.items():
        for tool in tools:
            if tool in USER_REQUIRED:
                assert call(handlers[target], target, tool, **minimal[tool])["error"] == (
                    "no_acting_user"
                ), tool


def test_cedar_limits_come_from_the_shared_constants():
    from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT
    from policies.render import rendered

    p1 = rendered(
        {"GATEWAY_ARN": "g", "ORCH_CLIENT": "o", "FRAUD_CLIENT": "f", "ADJUDICATOR_CLIENT": "a"}
    )["p1_payment_limit"]
    assert f"<= {PAYMENT_LIMIT}" in p1 and f'decimal("{FRAUD_LIMIT}")' in p1
