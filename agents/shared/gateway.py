"""Client for AgentCore Gateway (MCP over HTTPS, stateless JSON-RPC `tools/call`).

Contract (ADR 0003, verified live by `make smoke`):
  Authorization: Bearer <M2M access token for ONE of the three agent identities>
  X-User-Token:  <the end user's Cognito access token>   (the interceptor verifies it and injects
                                                          `acting_user`; we never send that field)
Results come back as MCP text content holding {"ok": bool, "data"|"error","message"}; valuation and
search return raw JSON. Business denials, Cedar denials (JSON-RPC "Tool Execution Denied"),
interceptor denials and 401/403 are all `ToolDenied` and are NEVER retried. Only transport
failures are retried (twice, with backoff). Anything unparseable is a `ToolFailure` (fail closed).
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from typing import Any, Literal

import httpx

from agents.shared import telemetry

# Gateway tool names are "<target>___<tool>".
GET_CLAIM = "claims-system___get_claim"
CREATE_CLAIM = "claims-system___create_claim"
UPDATE_CLAIM = "claims-system___update_claim"
RECORD_DECISION = "claims-system___record_decision"
RECORD_APPROVAL = "claims-system___record_approval"
ISSUE_PAYMENT = "claims-system___issue_payment"
GET_POLICY = "policy-admin___get_policy"
LIST_ENDORSEMENTS = "policy-admin___list_endorsements"
CLAIM_HISTORY = "fraud-signals___claim_history"
VENDOR_WATCHLIST = "fraud-signals___vendor_watchlist"
ESTIMATE_REPAIR = "valuation___estimate_repair"
DEPRECIATE = "valuation___depreciate"


@dataclass(frozen=True)
class ToolOk:
    data: Any


@dataclass(frozen=True)
class ToolDenied:
    code: str
    message: str
    source: Literal["tool", "cedar", "interceptor", "gateway"]


@dataclass(frozen=True)
class ToolFailure:
    message: str


Result = ToolOk | ToolDenied | ToolFailure


class GatewayError(Exception):
    """Raised by `unwrap` for a denial or failure; nodes catch it and fail closed."""

    def __init__(self, result: ToolDenied | ToolFailure) -> None:
        super().__init__(str(result))
        self.result = result

    @property
    def denied(self) -> bool:
        return isinstance(self.result, ToolDenied)


def decision_attrs(result: Result) -> dict[str, str]:
    """Span attributes for a tool result: the Cedar/tool decision, never the data."""
    if isinstance(result, ToolOk):
        return {"policy.decision": "allow"}
    if isinstance(result, ToolDenied):
        return {
            "policy.decision": "deny",
            "policy.source": result.source,
            "policy.code": result.code,
        }
    return {"policy.decision": "error"}


def unwrap(result: Result) -> Any:
    if isinstance(result, ToolOk):
        return result.data
    raise GatewayError(result)


def parse_response(status: int, body: dict[str, Any]) -> Result:
    """Pure function: HTTP status + decoded JSON-RPC body -> Result."""
    if status in (401, 403):
        return ToolDenied("unauthorized", f"gateway rejected the caller (HTTP {status})", "gateway")
    if status != 200:
        return ToolFailure(f"gateway HTTP {status}")
    if "error" in body:
        err = body["error"] if isinstance(body["error"], dict) else {}
        message = str(err.get("message", "gateway error"))
        # -32002: Cedar ("Tool Execution Denied"); -32001: interceptor (identity required).
        if err.get("code") == -32002 or "denied" in message.lower():
            return ToolDenied("policy_denied", message, "cedar")
        if err.get("code") == -32001:
            return ToolDenied("identity_required", message, "interceptor")
        return ToolFailure(message)
    try:
        result = body["result"]
        text = result["content"][0]["text"]
        inner = json.loads(text)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        return ToolFailure("unparseable gateway result")
    if result.get("isError"):
        return ToolFailure("tool reported an error")
    if not isinstance(inner, dict) or "ok" not in inner:
        return ToolOk(inner)  # valuation and search return raw JSON
    if inner["ok"]:
        return ToolOk(inner.get("data"))
    return ToolDenied(str(inner.get("error", "denied")), str(inner.get("message", "")), "tool")


@cache
def _default_client() -> httpx.Client:
    """One pooled client per process (tokens travel in per-request headers, so sharing is safe)."""
    return httpx.Client(timeout=60)


@dataclass
class GatewayClient:
    """One client per invocation: it holds the user's token, so it is never stored in graph state,
    a checkpoint, a prompt or a tool list."""

    url: str
    bearer: Callable[[], str]  # returns this identity's M2M access token
    user_token: str = field(default="", repr=False)  # empty for the fraud agent (no end user)
    http: httpx.Client | None = None
    retries: int = 2
    backoff: float = 0.5

    def call(self, tool: str, args: dict[str, Any] | None = None) -> Result:
        with telemetry.span(f"tool.{tool.split('___')[-1]}", {"tool.name": tool}):
            result = self._call(tool, args)
            telemetry.set_attrs(**decision_attrs(result))
            return result

    def _call(self, tool: str, args: dict[str, Any] | None = None) -> Result:
        arguments = {  # acting_user is the interceptor's job; null args would fail schema checks
            k: v for k, v in (args or {}).items() if k != "acting_user" and v is not None
        }
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
        }
        client = self.http or _default_client()
        last = "no attempt"
        for attempt in range(self.retries + 1):
            try:
                headers = {
                    "Authorization": f"Bearer {self.bearer()}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                }
                if self.user_token:
                    headers["X-User-Token"] = self.user_token
                resp = client.post(self.url, json=payload, headers=headers)
                if resp.status_code >= 500 or resp.status_code == 429:
                    last = f"gateway HTTP {resp.status_code}"
                else:
                    try:
                        body = resp.json()
                    except ValueError:
                        body = {}
                    return parse_response(resp.status_code, body)
            except httpx.TransportError as exc:
                last = type(exc).__name__
            if attempt < self.retries:
                time.sleep(self.backoff * (attempt + 1))
        return ToolFailure(last)

    def data(self, tool: str, args: dict[str, Any] | None = None) -> Any:
        """Call and return the data, or raise GatewayError (denials and failures alike)."""
        return unwrap(self.call(tool, args))
