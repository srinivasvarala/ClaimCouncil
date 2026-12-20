"""Single source of truth for the Gateway tool schemas (used by CDK and tests).

Gateway `SchemaDefinition` supports only type/description/properties/items/required, so Pydantic's
JSON schema is flattened to that subset. Enums become part of the description.
"""

from typing import Any

from pydantic import BaseModel

from mcp_servers.common import models as m
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

# target name -> {tool name: (description, input model)}
TARGETS: dict[str, dict[str, tuple[str, type[BaseModel]]]] = {
    "claims-system": {
        "create_claim": (
            "File a new claim (first notice of loss) under a policy.",
            m.CreateClaimIn,
        ),
        "get_claim": ("Read one claim by id.", m.GetClaimIn),
        "update_claim": (
            ("Move a claim between NEW, UNDER_REVIEW and CLOSED. Not for decisions or PAID."),
            m.UpdateClaimIn,
        ),
        "record_decision": (
            "Record the adjudication decision, payout and fraud score (adjudicator identity only).",
            m.RecordDecisionIn,
        ),
        "record_approval": (
            (
                "Record a senior_adjuster's approval or rejection of an ESCALATED claim. The "
                "approved amount must equal the decided payout."
            ),
            m.RecordApprovalIn,
        ),
        "issue_payment": (
            (
                f"Pay an APPROVED claim. Over {PAYMENT_LIMIT} USD, or a stored fraud score >= "
                f"{FRAUD_LIMIT}, needs a senior_adjuster approval."
            ),
            m.IssuePaymentIn,
        ),
    },
    "policy-admin": {
        "get_policy": ("Read a policy (limits, deductible, endorsements).", m.PolicyIn),
        "list_endorsements": ("List the endorsement codes on a policy.", m.PolicyIn),
    },
    "fraud-signals": {
        "claim_history": ("List a claimant's prior claims (fraud agent only).", m.ClaimHistoryIn),
        "vendor_watchlist": (
            "Check whether a vendor is watchlisted (fraud agent only).",
            m.VendorWatchlistIn,
        ),
    },
}


def _flatten(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in node:
        outer = {k: v for k, v in node.items() if k != "$ref"}  # keep the field's own description
        return _flatten({**defs[node["$ref"].split("/")[-1]], **outer}, defs)
    options = node.get("anyOf") or node.get("oneOf")
    if options:  # Optional[X] -> X
        non_null = [o for o in options if o.get("type") != "null"]
        merged = {**node, **non_null[0]}
        merged.pop("anyOf", None)
        merged.pop("oneOf", None)
        return _flatten(merged, defs)
    out: dict[str, Any] = {"type": node.get("type", "string")}
    description = node.get("description", "")
    if "enum" in node:
        description = f"{description} One of: {', '.join(map(str, node['enum']))}.".strip()
    if description:
        out["description"] = description
    if out["type"] == "object" and "properties" in node:
        out["properties"] = {k: _flatten(v, defs) for k, v in node["properties"].items()}
        if node.get("required"):
            out["required"] = list(node["required"])
    if out["type"] == "array" and "items" in node:
        out["items"] = _flatten(node["items"], defs)
    return out


def input_schema(model: type[BaseModel]) -> dict[str, Any]:
    schema = model.model_json_schema()
    return _flatten(schema, schema.get("$defs", {}))


def tool_definitions(target: str) -> list[dict[str, Any]]:
    return [
        {"name": name, "description": desc, "inputSchema": input_schema(model)}
        for name, (desc, model) in TARGETS[target].items()
    ]


# Tools that must run with a verified end user (the interceptor denies them without one, Cedar
# requires `acting_user`, and the Lambdas call require_user). Tests keep the three in sync.
USER_REQUIRED = {
    "create_claim",
    "get_claim",
    "update_claim",
    "record_decision",
    "record_approval",
    "issue_payment",
    "get_policy",
    "list_endorsements",
}
# Tools whose schema declares `acting_user`: the only ones the interceptor injects it into.
ACCEPTS_ACTING_USER = {tool for tools in TARGETS.values() for tool in tools}
