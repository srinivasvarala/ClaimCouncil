"""commit_decision: the ONLY place the adjudicator identity is used, and only to call
record_decision with a Pydantic-validated FinalDecision produced by the deterministic rules.

The adjudicator client secret lives in an AgentCore Identity credential provider (never in state,
a prompt or a tool list). A test asserts that no other module references ADJUDICATOR_PROVIDER.
"""

import json
import os
from collections.abc import Callable
from typing import Any

from agents.shared import gateway as gw
from agents.shared.gateway import GatewayClient
from agents.shared.identity import GATEWAY_SCOPE, m2m_token_provider
from agents.shared.schemas import FinalDecision

Committer = Callable[[FinalDecision, dict[str, Any]], dict[str, Any]]


def make_committer(client: Any) -> Committer:
    """`client` is a GatewayClient bound to the ADJUDICATOR identity (tests pass a local stand-in)."""

    def commit(decision: FinalDecision, record: dict[str, Any]) -> dict[str, Any]:
        d = FinalDecision.model_validate(decision.model_dump())  # re-validate at the boundary
        return client.data(
            gw.RECORD_DECISION,
            {
                "claim_id": d.claim_id,
                "decision": d.decision,
                "payout": d.payout,
                "fraud_score": d.fraud_score,
                "record_json": json.dumps(record, sort_keys=True, default=str),
            },
        )

    return commit


def default_committer(url: str, user_token: str) -> Committer:
    provider = m2m_token_provider(os.environ["ADJUDICATOR_PROVIDER"], GATEWAY_SCOPE)
    return make_committer(GatewayClient(url, provider, user_token))
