"""Adjudicate: Sonnet reconciles the agents' outputs into a PROPOSAL; deterministic rules then
decide (agents/orchestrator/rules.py). The raw claim narrative is never shown to this model: it
sees validated facts and, at most, the intake summary inside an untrusted block."""

import json
from typing import Any

from agents.orchestrator import rules
from agents.orchestrator.state import ClaimState, Deps, event, why
from agents.shared.prompts import UNTRUSTED_RULE, spotlight
from agents.shared.schemas import (
    AdjudicatorProposal,
    ClaimView,
    CoverageFinding,
    FraudAssessment,
    Valuation,
)
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

SYSTEM = (
    "You are the supervising adjudicator for homeowners claims. You receive validated findings "
    "from the Coverage, Fraud and Valuation agents. Propose ONE decision: DENY if the cause is "
    "excluded or the loss does not exceed the deductible; ESCALATE if the payout exceeds "
    f"{PAYMENT_LIMIT} USD, the fraud score is {FRAUD_LIMIT} or higher, or evidence is missing or "
    "conflicting; PARTIAL if depreciation or a limit reduced the payout; otherwise APPROVE. "
    "Cite only clause IDs that appear in the coverage finding. Explain briefly in the rationale and "
    "list any concerns. You never set amounts; code applies the rules and has the final say. "
    + UNTRUSTED_RULE
)


def make_adjudicate(deps: Deps):
    def adjudicate(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        coverage = (
            CoverageFinding.model_validate(state["coverage"]) if state.get("coverage") else None
        )
        fraud = FraudAssessment.model_validate(state["fraud"]) if state.get("fraud") else None
        valuation = Valuation.model_validate(state["valuation"]) if state.get("valuation") else None
        intake = state.get("intake") or {}

        facts = {
            "claim_id": claim.claim_id,
            "cause_of_loss": claim.loss_type,
            "coverage": coverage.model_dump() if coverage else "UNAVAILABLE",
            "valuation": valuation.model_dump(exclude={"explanation"})
            if valuation
            else "UNAVAILABLE",
            "fraud": fraud.model_dump(exclude={"rationale"}) if fraud else "UNAVAILABLE",
        }
        user = (
            f"Validated findings:\n{json.dumps(facts, indent=1)}\n\n"
            f"Intake summary (derived from claimant text):\n{spotlight(str(intake.get('summary', '')))}\n"
            f"Intake flagged injection attempt: {bool(intake.get('injection_suspected'))}"
        )
        events = []
        proposal = None
        try:
            proposal = deps.llm("adjudicator").structured(AdjudicatorProposal, SYSTEM, user)
        except Exception as exc:  # noqa: BLE001 - rules fail closed to ESCALATE without a proposal
            events += event("adjudicate", "fail_closed", reason=why(exc))["audit"]

        final = rules.decide(claim, coverage, fraud, valuation, proposal)
        events += event(
            "adjudicate",
            "decided",
            decision=final.decision,
            payout=final.payout,
            fraud_score=final.fraud_score,
            reasons=",".join(final.reasons),
        )["audit"]
        return {
            "proposal": proposal.model_dump() if proposal else None,
            "decision": final.model_dump(),
            "needs_human": final.needs_human,
            "audit": events,
        }

    return adjudicate
