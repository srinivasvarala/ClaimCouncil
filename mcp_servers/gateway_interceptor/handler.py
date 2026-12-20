"""AgentCore Gateway REQUEST interceptor: verified end-user identity for every tool call.

The orchestrator authenticates to the gateway with its own M2M token and forwards the end user's
Cognito access token in `X-User-Token`. This function verifies that token and OVERWRITES
`params.arguments.acting_user` with the verified `sub` and groups, so an agent (or an injected
prompt) can never claim to be someone else. If a tool needs a user and there is no valid token the
request is denied here. Anything the caller put in `acting_user` is always discarded.

Cognito access tokens carry `client_id` (not `aud`), `token_use=access` and `cognito:groups`.
"""

import os
from collections.abc import Callable
from functools import cache
from typing import Any

import jwt

from mcp_servers.tool_schemas import ACCEPTS_ACTING_USER, USER_REQUIRED

USER_HEADER = "x-user-token"
# Which tools need a user, and which accept `acting_user`, come from tool_schemas (one source).
KeyResolver = Callable[[str], Any]


class TokenError(Exception):
    pass


def verify_user_token(
    token: str, *, key_resolver: KeyResolver, issuer: str, client_id: str
) -> dict[str, Any]:
    """Return {'sub', 'groups'} for a valid Cognito access token, else raise TokenError."""
    try:
        key = key_resolver(token)
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=issuer,
            options={"require": ["exp", "iss", "sub"], "verify_aud": False},
        )
    except Exception as exc:
        raise TokenError(type(exc).__name__) from exc
    if claims.get("token_use") != "access" or claims.get("client_id") != client_id:
        raise TokenError("wrong token type or client")
    return {"sub": claims["sub"], "groups": list(claims.get("cognito:groups", []))}


def transform(
    event: dict[str, Any], *, key_resolver: KeyResolver, issuer: str, client_id: str
) -> dict[str, Any]:
    request = event["mcp"]["gatewayRequest"]
    body = request.get("body") or {}
    out: dict[str, Any] = {"interceptorOutputVersion": "1.0"}
    if body.get("method") != "tools/call":
        out["mcp"] = {"transformedGatewayRequest": {"body": body}}
        return out

    params = dict(body.get("params") or {})
    arguments = dict(params.get("arguments") or {})
    arguments.pop("acting_user", None)  # never trust a caller-supplied identity
    tool = str(params.get("name", "")).split("___", 1)[-1]
    headers = {k.lower(): v for k, v in (request.get("headers") or {}).items()}
    token = headers.get(USER_HEADER, "")
    if token.lower().startswith("bearer "):
        token = token[7:]

    user = None
    if token:
        try:
            user = verify_user_token(
                token, key_resolver=key_resolver, issuer=issuer, client_id=client_id
            )
        except TokenError:
            user = None
    if user is None and tool in USER_REQUIRED:
        out["mcp"] = {
            "transformedGatewayResponse": {
                "statusCode": 200,
                "body": {
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "error": {"code": -32001, "message": "verified user identity required"},
                },
            }
        }
        return out
    if user is not None and tool in ACCEPTS_ACTING_USER:
        arguments["acting_user"] = user  # only tools whose schema declares it (not valuation)
    out["mcp"] = {
        "transformedGatewayRequest": {
            "body": {**body, "params": {**params, "arguments": arguments}}
        }
    }
    return out


@cache
def _jwks_client() -> jwt.PyJWKClient:
    issuer = os.environ["USER_POOL_ISSUER"]
    return jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json", cache_keys=True)


def _resolve_key(token: str) -> Any:
    return _jwks_client().get_signing_key_from_jwt(token).key


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    try:
        return transform(
            event,
            key_resolver=_resolve_key,
            issuer=os.environ["USER_POOL_ISSUER"],
            client_id=os.environ["USER_CLIENT_ID"],
        )
    except Exception as exc:  # noqa: BLE001 - fail closed on any malformed input
        print(f"INTERCEPTOR_ERROR {type(exc).__name__}")
        return {
            "interceptorOutputVersion": "1.0",
            "mcp": {
                "transformedGatewayResponse": {
                    "statusCode": 200,
                    "body": {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32002, "message": "request rejected"},
                    },
                }
            },
        }


__all__ = ["TokenError", "handler", "transform", "verify_user_token"]
