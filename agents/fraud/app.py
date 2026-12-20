"""A2A server for the Fraud agent (AgentCore Runtime, protocol A2A, port 9000)."""

import asyncio
import json
import os
from types import SimpleNamespace

from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.utils import new_agent_text_message
from pydantic import ValidationError

from agents.fraud.agent import FraudAgent
from agents.shared.gateway import GatewayClient
from agents.shared.guardrail import BedrockGuardrail, GuardrailIntervened
from agents.shared.identity import GATEWAY_SCOPE, m2m_token_provider
from agents.shared.llm import BedrockLLM, GuardedLLM
from agents.shared.schemas import FraudRequest


def build_agent() -> FraudAgent:
    gateway = GatewayClient(
        os.environ["GATEWAY_URL"], m2m_token_provider(os.environ["FRAUD_PROVIDER"], GATEWAY_SCOPE)
    )
    return FraudAgent(GuardedLLM(BedrockLLM("fraud"), BedrockGuardrail()), gateway)


class FraudExecutor(AgentExecutor):
    """Receives a FraudRequest as JSON text and answers with a FraudAssessment (or an error)."""

    def __init__(self, agent: FraudAgent | None = None) -> None:
        self._agent = agent
        # Read by the SDK to build the A2A agent card.
        self.agent = SimpleNamespace(
            name="claimcouncil-fraud", description="SIU fraud scoring for homeowners claims"
        )

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        try:
            request = FraudRequest.model_validate_json(context.get_user_input())
            agent = self._agent or build_agent()
            result = await asyncio.to_thread(agent.assess, request)
            reply = result.model_dump_json()
        except ValidationError:
            reply = '{"error": "invalid_request"}'
        except GuardrailIntervened as exc:
            reply = json.dumps({"error": f"guardrail:{exc.code}"})
        except Exception as exc:  # noqa: BLE001 - never leak internals; the caller fails closed
            reply = f'{{"error": "{type(exc).__name__}"}}'
        await event_queue.enqueue_event(new_agent_text_message(reply))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("cancel is not supported")


if __name__ == "__main__":
    from bedrock_agentcore.runtime.a2a import serve_a2a

    serve_a2a(FraudExecutor())
