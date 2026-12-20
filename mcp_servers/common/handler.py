"""Dispatch for tool Lambdas behind AgentCore Gateway.

The gateway passes the tool arguments as the event and the tool name as
`context.client_context.custom["bedrockAgentCoreToolName"]` ("<target>___<tool>").
Anything unexpected returns an error result; nothing is allowed by default.
"""

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from . import audit

TOOL_NAME_KEY = "bedrockAgentCoreToolName"
Tool = tuple[type[BaseModel], Callable[[Any], dict[str, Any]]]


class ToolError(Exception):
    """Raised by tool code for expected, user-visible failures (denials, not found)."""

    def __init__(self, code: str, message: str, *, claim_id: str | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.claim_id = code, message, claim_id


def tool_name(context: Any) -> str:
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    full = custom.get(TOOL_NAME_KEY, "")
    return full.split("___", 1)[1] if "___" in full else full


def make_handler(tools: dict[str, Tool]) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
        name = tool_name(context)
        spec = tools.get(name)
        if spec is None:
            return {"ok": False, "error": "unknown_tool", "message": f"unknown tool {name!r}"}
        model, fn = spec
        try:
            args = model.model_validate(event)
        except ValidationError as exc:
            errors = [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
            cid = event.get("claim_id") if isinstance(event, dict) else None
            audit.write(
                claim_id=cid if isinstance(cid, str) else None,
                tool=name,
                outcome="INVALID",
                detail={"fields": [str(e["loc"][-1]) for e in exc.errors() if e["loc"]]},
            )
            return {"ok": False, "error": "invalid_input", "message": "; ".join(errors)[:500]}
        try:
            return {"ok": True, "data": fn(args)}
        except ToolError as exc:
            user = getattr(args, "acting_user", None)
            audit.write(
                claim_id=exc.claim_id or getattr(args, "claim_id", None),
                tool=name,
                outcome="DENIED",
                actor=user.sub if user else None,
                groups=user.groups if user else None,
                detail={"code": exc.code},
            )
            return {"ok": False, "error": exc.code, "message": exc.message}
        except Exception as exc:  # noqa: BLE001 - fail closed, never leak internals
            print(f"TOOL_ERROR tool={name} error={type(exc).__name__}")
            audit.write(
                claim_id=getattr(args, "claim_id", None),
                tool=name,
                outcome="ERROR",
                detail={"error": type(exc).__name__},
            )
            return {"ok": False, "error": "internal_error", "message": "tool failed"}

    return handler


def require_user(args: Any):
    """Return the acting user or deny. Tools that touch claimant data call this first."""
    if args.acting_user is None:
        raise ToolError("no_acting_user", "this tool requires a verified user identity")
    return args.acting_user
