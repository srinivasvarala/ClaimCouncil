"""Valuation: CODE calls the valuation tools and does the arithmetic (agents/orchestrator/rules.py).
Haiku only writes a one-line explanation of numbers it is handed; if that fails a template is used.
A model never computes or changes an amount."""

from typing import Any

from pydantic import BaseModel, Field

from agents.orchestrator import rules
from agents.orchestrator.state import ClaimState, Deps, event, flag, why
from agents.shared import gateway as gw
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.schemas import ClaimView, Policy


class Explanation(BaseModel):
    text: str = Field(max_length=600)


SYSTEM = (
    "You explain an insurance payout calculation in two plain sentences. Use ONLY the numbers "
    "given. Do not add, change or recompute any amount."
)


def make_valuation(deps: Deps):
    def valuation(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        policy = Policy.model_validate(state["policy"])
        try:
            est = deps.gw.data(
                gw.ESTIMATE_REPAIR,
                {
                    "loss_type": claim.loss_type,
                    "property_type": claim.property_type,
                    "claimed_amount": claim.claimed_amount,
                },
            )
            dep = deps.gw.data(
                gw.DEPRECIATE,
                {
                    "property_type": claim.property_type,
                    "amount": int(est["estimated_cost"]),
                    "item_age_years": claim.item_age_years,
                    "replacement_cost_endorsement": "HO-RC-01" in policy.endorsements,
                },
            )
            val = rules.compute_valuation(
                claim, policy, int(est["estimated_cost"]), int(dep["depreciated_value"])
            )
        except Exception as exc:  # noqa: BLE001 - fail closed: no valuation means escalation
            return {"valuation": None, **event("valuation", "fail_closed", reason=why(exc))}

        text = (
            f"Claimed {val.gross}, depreciation {val.depreciation}, policy limit {val.limit}, "
            f"deductible {val.deductible}, payout before any coverage cap {val.net}."
        )
        flagged: dict[str, Any] = {}
        try:
            val = val.model_copy(
                update={
                    "explanation": deps.llm("valuation").structured(Explanation, SYSTEM, text).text
                }
            )
        except GuardrailIntervened as exc:  # the numbers are code's; the template text stands
            flagged = flag("valuation", exc)
            val = val.model_copy(update={"explanation": text})
        except Exception:  # noqa: BLE001 - cosmetic step
            val = val.model_copy(update={"explanation": text})
        ok = event("valuation", "ok", gross=val.gross, net=val.net, limit_applied=val.limit_applied)
        return {
            "valuation": val.model_dump(),
            **({"guardrail": flagged["guardrail"]} if flagged else {}),
            "audit": [*flagged.get("audit", []), *ok["audit"]],
        }

    return valuation
