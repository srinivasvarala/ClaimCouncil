"""Graph state and per-invocation dependencies.

State is checkpointed (AgentCore Memory), so it holds ONLY plain JSON data: no tokens, secrets,
clients or callables. Those live in `Deps`, which is closed over when the graph is built for one
invocation and never enters state, config or a checkpoint.
"""

import logging
import operator
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal, TypedDict

from agents.shared.gateway import GatewayClient
from agents.shared.guardrail import Guardrail, GuardrailIntervened
from agents.shared.llm import LLM
from agents.shared.schemas import AuditEvent, FinalDecision, FraudAssessment, FraudRequest


class ClaimState(TypedDict, total=False):
    claim_id: str
    claimant_sub: str
    groups: list[str]
    fnol: dict[str, Any]  # structured FNOL for a new claim (untrusted)
    claim: dict[str, Any]
    policy: dict[str, Any]
    intake: dict[str, Any] | None
    coverage: dict[str, Any] | None
    evidence: list[dict[str, str]]  # passages Coverage retrieved, kept for the record
    fraud: dict[str, Any] | None
    valuation: dict[str, Any] | None
    proposal: dict[str, Any] | None
    decision: dict[str, Any] | None
    needs_human: bool
    human_action: Literal["approve", "reject"] | None
    approval_id: str | None
    guardrail: Annotated[
        list[str], operator.add
    ]  # "<node>:<code>" per intervention; any entry forces ESCALATE
    resume_step: Literal["pay_or_close", "human_review"] | None  # continue a stored decision
    halt: str | None  # set when the run must stop; the reason is also audited
    outcome: str | None  # PAID, DENIED, REJECTED, PAYMENT_BLOCKED, HALTED, ...
    paid_amount: int | None
    letter: dict[str, Any] | None
    audit: Annotated[list[dict[str, Any]], operator.add]


@dataclass
class Deps:
    llm: Callable[[str], LLM]  # agent role -> model client
    gw: GatewayClient  # ORCHESTRATOR identity + this request's user token (tool loop, writes)
    commit: Callable[
        [FinalDecision, dict[str, Any]], dict[str, Any]
    ]  # ADJUDICATOR identity, record_decision only
    fraud: Callable[[FraudRequest], FraudAssessment]  # A2A call to the Fraud runtime
    search: Callable[[str, str], list[dict[str, Any]]]  # (query, policy state) -> KB hits
    guard: Guardrail  # Bedrock Guardrails seam (ApplyGuardrail); every intervention fails closed


def event(node: str, kind: str, **detail: str | int | float | bool | None) -> dict[str, Any]:  # noqa: PYI041
    return {"audit": [AuditEvent(node=node, kind=kind, detail=detail).model_dump()]}


def flag(node: str, exc: Exception) -> dict[str, Any]:
    """Record a guardrail intervention: the claim must end up ESCALATED (rules.decide)."""
    code = exc.code if isinstance(exc, GuardrailIntervened) else "unknown"
    return {"guardrail": [f"{node}:{code}"], **event(node, "guardrail_intervened", code=code)}


def halt(node: str, reason: str) -> dict[str, Any]:
    """Stop the run. Nothing after this node executes; the reason is audited."""
    return {"halt": reason, "outcome": "HALTED", **event(node, "halt", reason=reason)}


def why(exc: Exception) -> str:
    """A short, safe reason code for an exception (never the message: it may carry user data)."""
    from agents.shared.gateway import GatewayError, ToolDenied

    if isinstance(exc, GuardrailIntervened):
        return f"guardrail:{exc.code}"
    if isinstance(exc, GatewayError):
        r = exc.result
        return f"denied:{r.code}" if isinstance(r, ToolDenied) else "gateway_failure"
    # The message goes to the container log only (3-day retention), never into state or a response.
    logging.getLogger("claimcouncil").warning(
        "node failure %s: %s", type(exc).__name__, str(exc)[:300]
    )
    return type(exc).__name__
