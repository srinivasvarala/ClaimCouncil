"""LangGraph orchestrator.

intake -> [coverage | fraud | valuation] -> adjudicate -> commit_decision -> (human_review) ->
pay_or_close -> comms. Built per invocation with `Deps` closed over, so the user's token and the
three gateway identities never enter state, config or a checkpoint.
"""

import functools
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents.orchestrator import record
from agents.orchestrator.nodes.adjudicate import make_adjudicate
from agents.orchestrator.nodes.comms import make_comms
from agents.orchestrator.nodes.coverage import make_coverage
from agents.orchestrator.nodes.fraud import make_fraud
from agents.orchestrator.nodes.intake import make_intake
from agents.orchestrator.nodes.review import make_human_review, make_pay_or_close
from agents.orchestrator.nodes.valuation import make_valuation
from agents.orchestrator.state import ClaimState, Deps, event, halt, why
from agents.shared import telemetry
from agents.shared.schemas import FinalDecision

WORKERS = ["coverage", "fraud", "valuation"]


def make_commit(deps: Deps):
    def commit_decision(state: ClaimState) -> dict[str, Any]:
        decision = FinalDecision.model_validate(state["decision"])
        try:
            stored = deps.commit(decision, record.build(state))
        except Exception as exc:  # noqa: BLE001 - nothing proceeds without a stored decision
            return halt("commit_decision", why(exc))
        return event("commit_decision", "recorded", status=str(stored.get("status")))

    return commit_decision


def _after_intake(state: ClaimState) -> Any:
    if state.get("halt"):
        return END
    return state.get("resume_step") or WORKERS


def _after_commit(state: ClaimState) -> str:
    if state.get("halt"):
        return END
    return "human_review" if state.get("needs_human") else "pay_or_close"


def _after_review(state: ClaimState) -> str:
    return END if state.get("halt") else "pay_or_close"


def traced(name: str, fn: Any) -> Any:
    """One span per graph node: ids, the decision value and counts only (never claim text)."""

    @functools.wraps(fn)
    def run(state: ClaimState, *args: Any, **kwargs: Any) -> Any:
        with telemetry.span(
            f"node.{name}",
            {"agent.name": name, "claim.id": state.get("claim_id")},
            quiet_errors=True,  # a human-review interrupt passes through as an exception
        ):
            out = fn(state, *args, **kwargs)
            if isinstance(out, dict):
                decision = out.get("decision")
                if isinstance(decision, dict):
                    telemetry.set_attrs(
                        **{
                            "decision.value": decision.get("decision"),
                            "decision.payout": decision.get("payout"),
                        }
                    )
                if out.get("guardrail"):
                    telemetry.set_attrs(**{"guardrail.interventions": len(out["guardrail"])})
                if out.get("outcome"):
                    telemetry.set_attrs(**{"claim.outcome": out["outcome"]})
            return out

    run.__name__ = f"traced_{name}"
    return run


def build_graph(deps: Deps, checkpointer: Any) -> CompiledStateGraph:
    g = StateGraph(ClaimState)
    g.add_node("intake", traced("intake", make_intake(deps)))
    g.add_node("coverage", traced("coverage", make_coverage(deps)))
    g.add_node("fraud", traced("fraud", make_fraud(deps)))
    g.add_node("valuation", traced("valuation", make_valuation(deps)))
    g.add_node("adjudicate", traced("adjudicate", make_adjudicate(deps)))
    g.add_node("commit_decision", traced("commit_decision", make_commit(deps)))
    g.add_node("human_review", traced("human_review", make_human_review(deps)))
    g.add_node("pay_or_close", traced("pay_or_close", make_pay_or_close(deps)))
    g.add_node("comms", traced("comms", make_comms(deps)))

    g.add_edge(START, "intake")
    g.add_conditional_edges(
        "intake", _after_intake, [*WORKERS, "human_review", "pay_or_close", END]
    )
    g.add_edge(WORKERS, "adjudicate")  # fan-in: waits for all three
    g.add_edge("adjudicate", "commit_decision")
    g.add_conditional_edges("commit_decision", _after_commit, ["human_review", "pay_or_close", END])
    g.add_conditional_edges("human_review", _after_review, ["pay_or_close", END])
    g.add_edge("pay_or_close", "comms")
    g.add_edge("comms", END)
    return g.compile(checkpointer=checkpointer)
