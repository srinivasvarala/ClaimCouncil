"""Load Cedar policy files and fill their placeholders. Used by CDK and by the tests."""

import re
from pathlib import Path

CEDAR_DIR = Path(__file__).resolve().parent / "cedar"
PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

REQUIRED = {
    "GATEWAY_ARN",
    "ORCH_CLIENT",
    "FRAUD_CLIENT",
    "ADJUDICATOR_CLIENT",
    "PAYMENT_LIMIT",
    "FRAUD_LIMIT",
}
LIMIT_VALUES = {"PAYMENT_LIMIT": str(PAYMENT_LIMIT), "FRAUD_LIMIT": str(FRAUD_LIMIT)}


def policy_files() -> dict[str, Path]:
    """Policy name (file stem, valid as an AgentCore policy name) -> path."""
    return {p.stem: p for p in sorted(CEDAR_DIR.glob("*.cedar"))}


def render(text: str, values: dict[str, str]) -> str:
    missing = set(PLACEHOLDER.findall(text)) - values.keys()
    if missing:
        raise KeyError(f"unfilled placeholders: {sorted(missing)}")
    return PLACEHOLDER.sub(lambda m: values[m.group(1)], text)


def rendered(values: dict[str, str]) -> dict[str, str]:
    values = {**LIMIT_VALUES, **values}  # the limits always come from mcp_servers.common.limits
    return {name: render(path.read_text(), values) for name, path in policy_files().items()}
