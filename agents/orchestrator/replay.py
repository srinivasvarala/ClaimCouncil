"""Replay a decision record (ADR 0009) and report what would differ now.

Two kinds. `rules_replay` is free and deterministic: the stored agent outputs go through today's
rules. `model_replay` also re-runs Coverage and the Adjudicator with today's prompts and the given
models, against the SAME retrieved passages; the fraud assessment and valuation are reused. Neither
one writes anything or can pay."""

from collections.abc import Callable
from typing import Any

from agents.orchestrator import rules
from agents.orchestrator.nodes.adjudicate import make_adjudicate
from agents.orchestrator.nodes.coverage import make_coverage
from agents.orchestrator.state import Deps
from agents.shared.guardrail import Guardrail
from agents.shared.llm import LLM
from agents.shared.schemas import (
    AdjudicatorProposal,
    ClaimView,
    CoverageFinding,
    FraudAssessment,
    Policy,
    Valuation,
)

COMPARED = ("decision", "payout", "citations", "reasons")


def diff(before: dict[str, Any], after: dict[str, Any]) -> dict[str, list[Any]]:
    """Field -> [recorded, replayed] for every compared field that changed."""
    return {k: [before.get(k), after.get(k)] for k in COMPARED if before.get(k) != after.get(k)}


def rules_replay(record: dict[str, Any]) -> dict[str, Any]:
    out = record["outputs"]

    def load(model: Any, value: Any) -> Any:
        return model.model_validate(value) if value else None

    return rules.decide(
        ClaimView.model_validate(record["claim"]),
        Policy.model_validate(record["policy"]),
        load(CoverageFinding, out.get("coverage")),
        load(FraudAssessment, out.get("fraud")),
        load(Valuation, out.get("valuation")),
        load(AdjudicatorProposal, out.get("proposal")),
        record.get("guardrail") or [],
        rules.narrative_cause(out.get("intake")),
    ).model_dump()


def _unused(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("a replay must not call tools, the fraud agent or the committer")


def model_replay(
    record: dict[str, Any], llm: Callable[[str], LLM], guard: Guardrail
) -> dict[str, Any]:
    deps = Deps(
        llm=llm,
        gw=None,  # type: ignore[arg-type]  # a replay has no tools
        commit=_unused,
        fraud=_unused,
        search=lambda _query, _state: record.get("evidence") or [],
        guard=guard,
    )
    out = record["outputs"]
    # Flags raised before adjudication still happened; Coverage and Adjudicator flags are re-earned.
    state: Any = {
        "claim": record["claim"],
        "policy": record["policy"],
        "intake": out.get("intake"),
        "fraud": out.get("fraud"),
        "valuation": out.get("valuation"),
        "guardrail": [
            f
            for f in record.get("guardrail") or []
            if not f.startswith(("coverage:", "adjudicate:"))
        ],
    }
    covered = make_coverage(deps)(state)
    state["coverage"] = covered.get("coverage")
    state["guardrail"] += covered.get("guardrail") or []
    return make_adjudicate(deps)(state)["decision"]
