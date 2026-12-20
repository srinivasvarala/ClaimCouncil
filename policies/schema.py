"""Cedar schema mirroring what AgentCore generates from the gateway's tool schemas.

AgentCore builds the real schema itself from the targets; this local copy lets us validate policies
and test decisions offline. It is generated from the same Pydantic models, so it cannot drift from
the tools. Mapping (per AWS docs): string->String, integer->Long, number->Decimal, boolean->Bool,
array->Set, object->Record. Only `context.input` exists.
"""

from typing import Any

from pydantic import BaseModel

from mcp_servers.tool_schemas import TARGETS, input_schema
from mcp_servers.valuation.handler import DepreciateIn, EstimateRepairIn

OPENAPI_TOOLS: dict[str, dict[str, type[BaseModel]]] = {
    "valuation": {"estimate_repair": EstimateRepairIn, "depreciate": DepreciateIn}
}
SCALARS = {"string": "String", "integer": "Long", "number": "__cedar::decimal", "boolean": "Bool"}


def _type(node: dict[str, Any]) -> str:
    kind = node["type"]
    if kind == "array":
        return f"Set<{_type(node['items'])}>"
    if kind == "object":
        return _record(node)
    return SCALARS[kind]


def _record(node: dict[str, Any]) -> str:
    required = set(node.get("required", []))
    fields = [
        f'"{name}"{"" if name in required else "?"}: {_type(child)}'
        for name, child in node.get("properties", {}).items()
    ]
    return "{" + ", ".join(fields) + "}"


def actions() -> dict[str, dict[str, Any]]:
    """Action id (`<target>___<tool>`) -> flattened input schema."""
    out: dict[str, dict[str, Any]] = {}
    for target, tools in TARGETS.items():
        for tool, (_desc, model) in tools.items():
            out[f"{target}___{tool}"] = input_schema(model)
    for target, models in OPENAPI_TOOLS.items():
        for tool, model in models.items():
            out[f"{target}___{tool}"] = input_schema(model)
    return out


def cedar_schema() -> str:
    lines = ["namespace AgentCore {", "  entity OAuthUser tags String;", "  entity Gateway;"]
    for action, schema in actions().items():
        lines.append(
            f'  action "{action}" appliesTo {{ principal: [OAuthUser], resource: [Gateway], '
            f"context: {{ input: {_record(schema)} }} }};"
        )
    lines.append("}")
    return "\n".join(lines)
