"""Load model and region config. Nothing is hardcoded in agent code (CLAUDE.md)."""

import os
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG_PATH = Path(
    os.environ.get("MODELS_CONFIG", Path(__file__).resolve().parents[2] / "config" / "models.yaml")
)


@lru_cache
def _load() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text())


def region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or _load()["region"]


def model_id(role: str) -> str:
    """Model id for an agent role (intake, coverage, fraud, valuation, adjudicator, comms, judge)."""
    try:
        return _load()["models"][role]["id"]
    except KeyError as exc:
        raise KeyError(f"no model configured for role {role!r}") from exc
