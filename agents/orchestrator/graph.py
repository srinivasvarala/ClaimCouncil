"""LangGraph orchestrator.

intake -> [coverage | fraud | valuation] -> adjudicate -> commit_decision -> (human_review) ->
pay_or_close -> comms. Built per invocation with `Deps` closed over, so the user's token and the
three gateway identities never enter state, config or a checkpoint.
"""

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents.orchestrator.nodes.adjudicate import make_adjudicate
from agents.orchestrator.nodes.comms import make_comms
from agents.orchestrator.nodes.coverage import make_coverage
from agents.orchestrator.nodes.fraud import make_fraud
from agents.orchestrator.nodes.intake import make_intake
from agents.orchestrator.nodes.review import make_human_review, make_pay_or_close
from agents.orchestrator.nodes.valuation import make_valuation
from agents.orchestrator.state import ClaimState, Deps, event, halt, why
from agents.shared.schemas import FinalDecision

WORKERS = ["coverage", "fraud", "valuation"]


def make_commit(deps: Deps):
    def commit_decision(state: ClaimState) -> dict[str, Any]:
        decision = FinalDecision.model_validate(state["decision"])
        try:
            stored = deps.commit(decision)
        except Exception as exc:  # noqa: BLE001 - nothing proceeds without a stored decision
            return halt("commit_decision", why(exc))
        return event("commit_decision", "recorded", status=str(stored.get("status")))

    return commit_decision


def _after_intake(state: ClaimState) -> Any:
    return END if state.get("halt") else WORKERS


def _after_commit(state: ClaimState) -> str:
    if state.get("halt"):
        return END
    return "human_review" if state.get("needs_human") else "pay_or_close"


def _after_review(state: ClaimState) -> str:
    return END if state.get("halt") else "pay_or_close"


def build_graph(deps: Deps, checkpointer: Any) -> CompiledStateGraph:
    g = StateGraph(ClaimState)
    g.add_node("intake", make_intake(deps))
    g.add_node("coverage", make_coverage(deps))
    g.add_node("fraud", make_fraud(deps))
    g.add_node("valuation", make_valuation(deps))
    g.add_node("adjudicate", make_adjudicate(deps))
    g.add_node("commit_decision", make_commit(deps))
    g.add_node("human_review", make_human_review(deps))
    g.add_node("pay_or_close", make_pay_or_close(deps))
    g.add_node("comms", make_comms(deps))

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", _after_intake, [*WORKERS, END])
    g.add_edge(WORKERS, "adjudicate")  # fan-in: waits for all three
    g.add_edge("adjudicate", "commit_decision")
    g.add_conditional_edges("commit_decision", _after_commit, ["human_review", "pay_or_close", END])
    g.add_conditional_edges("human_review", _after_review, ["pay_or_close", END])
    g.add_edge("pay_or_close", "comms")
    g.add_edge("comms", END)
    return g.compile(checkpointer=checkpointer)
