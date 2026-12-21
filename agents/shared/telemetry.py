"""Tracing helpers (spec 4.8). A thin layer over the OpenTelemetry API.

Without an SDK (unit tests, local runs) every call is a no-op. On AgentCore Runtime the ADOT
distro (`opentelemetry-instrument` in the Dockerfile) installs the SDK and ships spans to
CloudWatch.

PRIVACY: span attributes carry ids, counts, codes and costs only. Never claim text, narratives,
prompts or model output: the claims table is the only place raw claimant text lives (ADR 0005).
`safe_attrs` drops long strings as a backstop so a careless caller cannot leak a narrative.
"""

import contextlib
from collections.abc import Iterator, Mapping
from typing import Any

from opentelemetry import trace

from agents.shared import config

_TRACER = "claimcouncil"
MAX_ATTR_CHARS = 64  # ids and codes only


def safe_attrs(attrs: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in attrs.items():
        if v is None:
            continue
        if isinstance(v, str) and len(v) > MAX_ATTR_CHARS:
            continue  # looks like prose: drop rather than leak
        if isinstance(v, (bool, int, float, str)):
            out[k] = v
    return out


@contextlib.contextmanager
def span(
    name: str, attrs: Mapping[str, Any] | None = None, *, quiet_errors: bool = False
) -> Iterator[trace.Span]:
    """`quiet_errors`: do not mark the span failed when an exception passes through (LangGraph
    pauses a run for human review by raising an interrupt, which is not an error)."""
    with trace.get_tracer(_TRACER).start_as_current_span(
        name, record_exception=not quiet_errors, set_status_on_exception=not quiet_errors
    ) as sp:
        sp.set_attributes(safe_attrs(attrs or {}))
        yield sp


def set_attrs(**attrs: Any) -> None:
    trace.get_current_span().set_attributes(safe_attrs(attrs))


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    p_in, p_out = config.price_per_mtok(model)
    return round((tokens_in * p_in + tokens_out * p_out) / 1_000_000, 6)


class Usage:
    """Token and cost totals for a run (used by spans and the eval scorecard)."""

    def __init__(self) -> None:
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost = 0.0

    def add(self, model: str, tokens_in: int, tokens_out: int) -> float:
        c = cost_usd(model, tokens_in, tokens_out)
        self.calls += 1
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.cost += c
        return c
