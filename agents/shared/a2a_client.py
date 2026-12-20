"""A2A client for the Fraud runtime (JSON-RPC `message/send` over HTTPS, bearer auth).

The orchestrator authenticates as its own M2M identity (scope claimcouncil/a2a.invoke); the Fraud
runtime's JWT authorizer admits only that client. Anything but a valid FraudAssessment raises, and
the fraud node then reports 'unknown' (escalate)."""

import json
import uuid
from collections.abc import Callable
from functools import cache
from typing import Any
from urllib.parse import quote

import httpx

from agents.shared.guardrail import GuardrailIntervened
from agents.shared.schemas import FraudAssessment, FraudRequest


class FraudAgentError(Exception):
    pass


GUARDRAIL_PREFIX = "guardrail:"


def runtime_url(arn: str, region: str) -> str:
    return f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/{quote(arn, safe='')}/invocations/"


def _texts(result: dict[str, Any]) -> list[str]:
    """Text parts of an A2A reply, whether it is a Message, a Task artifact or a status message."""
    parts: list[Any] = list(result.get("parts", []))
    for artifact in result.get("artifacts", []) or []:
        parts += artifact.get("parts", [])
    parts += ((result.get("status") or {}).get("message") or {}).get("parts", [])
    return [p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str)]


def parse_reply(body: dict[str, Any]) -> FraudAssessment:
    if "error" in body:
        raise FraudAgentError("a2a error")
    for text in _texts(body.get("result") or {}):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and str(data.get("error", "")).startswith(GUARDRAIL_PREFIX):
            # The Fraud runtime's guardrail refused. Not a FraudAgentError, so it is never retried.
            raise GuardrailIntervened(str(data["error"])[len(GUARDRAIL_PREFIX) :][:60])
        if isinstance(data, dict) and "error" in data:
            raise FraudAgentError(f"fraud agent error: {data['error']}")
        return FraudAssessment.model_validate(data)
    raise FraudAgentError("no assessment in reply")


@cache
def _default_client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout)


class _Permanent(FraudAgentError):
    """A client error (401/403/404...): retrying cannot help."""


def make_fraud_client(
    url: str,
    bearer: Callable[[], str],
    *,
    http: httpx.Client | None = None,
    timeout: float = 120.0,
    attempts: int = 2,
) -> Callable[[FraudRequest], FraudAssessment]:
    def call(request: FraudRequest) -> FraudAssessment:
        payload = {
            "jsonrpc": "2.0",
            "id": uuid.uuid4().hex,
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "messageId": uuid.uuid4().hex,
                    "parts": [{"kind": "text", "text": request.model_dump_json()}],
                }
            },
        }
        client = http or _default_client(timeout)
        last: Exception | None = None
        for _ in range(attempts):  # one retry: a cold-started microVM can time out the first call
            try:
                resp = client.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {bearer()}",
                        "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": str(uuid.uuid4()),
                    },
                )
                if 400 <= resp.status_code < 500:
                    raise _Permanent(f"HTTP {resp.status_code}")
                if resp.status_code != 200:
                    raise FraudAgentError(f"HTTP {resp.status_code}")
                return parse_reply(resp.json())
            except _Permanent as exc:
                raise FraudAgentError(f"fraud agent refused: {exc}") from exc
            except (httpx.TransportError, FraudAgentError) as exc:
                last = exc
        raise FraudAgentError(f"fraud agent unavailable: {type(last).__name__}")

    return call
