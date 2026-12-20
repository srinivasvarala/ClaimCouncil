"""M2M access tokens from AgentCore Identity credential providers (one provider per Cognito agent
client, so each runtime/identity holds only the secrets it needs). Tokens are cached in memory for
the life of the process and never leave it."""

import threading
import time
from collections.abc import Callable

GATEWAY_SCOPE = "claimcouncil/gateway.invoke"
A2A_SCOPE = "claimcouncil/a2a.invoke"
TOKEN_TTL_SECONDS = 45 * 60  # Cognito access tokens last 60 minutes by default


def m2m_token_provider(provider_name: str, scope: str) -> Callable[[], str]:
    cache: dict[str, float | str] = {"exp": 0.0, "token": ""}
    lock = threading.Lock()

    def fetch() -> str:
        from bedrock_agentcore.identity.auth import requires_access_token

        @requires_access_token(provider_name=provider_name, scopes=[scope], auth_flow="M2M")
        def _get(*, access_token: str) -> str:
            return access_token

        return _get()

    def provider() -> str:
        with lock:
            if time.time() >= float(cache["exp"]):
                cache["token"] = fetch()
                cache["exp"] = time.time() + TOKEN_TTL_SECONDS
            return str(cache["token"])

    return provider
