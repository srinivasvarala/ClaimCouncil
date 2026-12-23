"""Adjudicate: Sonnet reconciles the agents' outputs into a PROPOSAL; deterministic rules then
decide (agents/orchestrator/rules.py). The raw claim narrative is never shown to this model: it
sees validated facts and, at most, the intake summary inside an untrusted block."""

import json
from typing import Any

from agents.orchestrator import rules
from agents.orchestrator.state import ClaimState, Deps, event, flag, why
from agents.orchestrator.verify import QUERY, statement
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.prompts import UNTRUSTED_RULE, spotlight
from agents.shared.schemas import (
    AdjudicatorProposal,
    ClaimView,
    CoverageFinding,
    FraudAssessment,
    Policy,
    Valuation,
)
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT

SYSTEM = (
    "You are the supervising adjudicator for homeowners claims. You receive validated findings "
    "from the Coverage, Fraud and Valuation agents. Propose ONE decision: DENY if the loss is "
    "outside the policy period, the cause is excluded or the loss does not exceed the deductible; ESCALATE if the payout exceeds "
    f"{PAYMENT_LIMIT} USD, the fraud score is {FRAUD_LIMIT} or higher, or evidence is missing or "
    "conflicting; PARTIAL if depreciation or a limit reduced the payout; otherwise APPROVE. "
    "Cite only clause IDs that appear in the coverage finding. Explain briefly in the rationale and "
    "list any concerns. You never set amounts; code applies the rules and has the final say. "
    + UNTRUSTED_RULE
)


def make_adjudicate(deps: Deps):
    def adjudicate(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        policy = Policy.model_validate(state["policy"])
        coverage = (
            CoverageFinding.model_validate(state["coverage"]) if state.get("coverage") else None
        )
        fraud = FraudAssessment.model_validate(state["fraud"]) if state.get("fraud") else None
        valuation = Valuation.model_validate(state["valuation"]) if state.get("valuation") else None
        intake = state.get("intake") or {}

        facts = {
            "claim_id": claim.claim_id,
            "cause_of_loss": claim.loss_type,
            "loss_within_policy_period": not rules.outside_policy_period(claim, policy),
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
        events: list[dict[str, Any]] = []
        flags: list[str] = list(state.get("guardrail") or [])
        proposal = None
        try:
            proposal = deps.llm("adjudicator").structured(AdjudicatorProposal, SYSTEM, user)
        except GuardrailIntervened as exc:
            blocked = flag("adjudicate", exc)
            flags += blocked["guardrail"]
            events += blocked["audit"]
        except Exception as exc:  # noqa: BLE001 - rules fail closed to ESCALATE without a proposal
            events += event("adjudicate", "fail_closed", reason=why(exc))["audit"]

        stated = rules.narrative_cause(state.get("intake"))
        final = rules.decide(claim, policy, coverage, fraud, valuation, proposal, flags, stated)

        # Second opinion: Automated Reasoning checks a sentence WE wrote from validated numbers
        # against the payout rules. A refutation (or a guardrail that cannot answer) escalates;
        # inconclusive findings are only recorded.
        # The formal check must see the cap the rules applied, not only the one the model found.
        cap = rules.effective_cap(claim, policy, coverage)
        said = statement(final, coverage, valuation, cap)
        new_flags: list[str] = []
        if said is None:
            events += event("adjudicate", "ar_skipped", reason="no_valuation")["audit"]
        else:
            try:
                verdict = deps.guard.verify_decision(QUERY, said)
                events += event("adjudicate", "ar_checked", finding=verdict.finding)["audit"]
                if verdict.blocking:
                    new_flags.append(f"adjudicate:ar_{verdict.finding}")
            except GuardrailIntervened as exc:
                blocked = flag("adjudicate", exc)
                new_flags += blocked["guardrail"]
                events += blocked["audit"]
        if new_flags:
            flags += new_flags
            final = rules.decide(claim, policy, coverage, fraud, valuation, proposal, flags, stated)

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
            "guardrail": [f for f in flags if f not in set(state.get("guardrail") or [])],
            "audit": events,
        }

    return adjudicate
