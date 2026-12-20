"""Thin DynamoDB access. Table names come from the environment (set by CDK)."""

import os
from decimal import Decimal
from functools import cache
from typing import Any

import boto3


@cache
def _resource():
    return boto3.resource("dynamodb")


def reset() -> None:
    """Drop the cached client (tests change the environment between cases)."""
    _resource.cache_clear()


def table(env_var: str):
    return _resource().Table(os.environ[env_var])


def to_ddb(value: Any) -> Any:
    """DynamoDB rejects float; store numbers as Decimal."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: to_ddb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [to_ddb(v) for v in value]
    return value


def from_ddb(value: Any) -> Any:
    """Make DynamoDB items JSON-safe."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: from_ddb(v) for k, v in value.items()}
    if isinstance(value, (list, set)):
        return [from_ddb(v) for v in value]
    return value


def transact_write(ops: list[dict[str, dict[str, Any]]]) -> None:
    """All-or-nothing write. Each op is {"Put"|"Update": {...}} with `Table` = env var name."""
    items = []
    for op in ops:
        ((kind, body),) = op.items()
        body = dict(body)
        body["TableName"] = os.environ[body.pop("Table")]
        for key in ("Item", "Key", "ExpressionAttributeValues"):
            if key in body:
                body[key] = to_ddb(body[key])
        items.append({kind: body})
    _resource().meta.client.transact_write_items(TransactItems=items)
