"""AgentCore Runtime entrypoint for the orchestrator (HTTP protocol, container port 8080).

All AWS wiring happens here, lazily, so importing this module needs no credentials. The entrypoint
is a sync function: the SDK runs it in a worker thread with the request's context, which is what
lets AgentCore Identity vend M2M tokens for this workload.
"""

import logging
import os
from functools import cache
from typing import Any

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp

from agents.orchestrator.commit import default_committer
from agents.orchestrator.service import Runtime, handle
from agents.orchestrator.state import Deps
from agents.shared import config
from agents.shared.a2a_client import make_fraud_client, runtime_url
from agents.shared.gateway import GatewayClient
from agents.shared.guardrail import BedrockGuardrail, Guardrail
from agents.shared.identity import A2A_SCOPE, GATEWAY_SCOPE, m2m_token_provider
from agents.shared.llm import LLM, BedrockLLM, GuardedLLM
from agents.shared.search import make_search

app = BedrockAgentCoreApp()


@cache
def _guard() -> Guardrail:
    return (
        BedrockGuardrail()
    )  # raises GuardrailUnavailable if not configured: the request fails closed


@cache
def _llm(role: str) -> LLM:
    # Every model call is screened: there is no path to an unguarded BedrockLLM.
    return GuardedLLM(
        BedrockLLM(role, max_tokens=2000 if role in ("adjudicator", "comms") else 1500), _guard()
    )


@cache
def _orchestrator_token(scope: str):
    return m2m_token_provider(os.environ["ORCHESTRATOR_PROVIDER"], scope)


@cache
def _checkpointer() -> Any:
    from langgraph_checkpoint_aws import AgentCoreMemorySaver  # type: ignore[import-untyped]

    return AgentCoreMemorySaver(os.environ["MEMORY_ID"], region_name=config.region())


def _deps(user_token: str) -> Deps:
    url = os.environ["GATEWAY_URL"]
    region = config.region()
    kb = boto3.client("bedrock-agent-runtime", region_name=region)
    return Deps(
        llm=_llm,
        gw=GatewayClient(url, _orchestrator_token(GATEWAY_SCOPE), user_token),
        commit=default_committer(url, user_token),
        fraud=make_fraud_client(
            runtime_url(os.environ["FRAUD_RUNTIME_ARN"], region), _orchestrator_token(A2A_SCOPE)
        ),
        search=make_search(kb, os.environ["KNOWLEDGE_BASE_ID"]),
        guard=_guard(),
    )


@app.entrypoint
def invoke(payload: dict[str, Any], context: Any) -> dict[str, Any]:
    headers = getattr(context, "request_headers", None) or {}
    auth = next((v for k, v in headers.items() if k.lower() == "authorization"), None)
    try:
        return handle(payload, auth, Runtime(make_deps=_deps, get_checkpointer=_checkpointer))
    except Exception as exc:  # noqa: BLE001 - never return internals (env var names, stack) to callers
        logging.getLogger("claimcouncil").error("invocation failed: %s", type(exc).__name__)
        return {"status": "error", "error": "internal_error"}


if __name__ == "__main__":
    app.run()
