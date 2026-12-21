"""The Fraud/SIU agent. Runs in its OWN AgentCore Runtime with its OWN gateway identity (the fraud
M2M client; the only identity Cedar lets call claim_history and vendor_watchlist) and no end-user
token. Haiku runs a bounded read-only tool loop; code guarantees the evidence and the floor."""

from typing import Any

from pydantic import BaseModel, Field

from agents.fraud import signals
from agents.shared import gateway as gw
from agents.shared import telemetry
from agents.shared.gateway import GatewayClient
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.llm import LLM, Tool
from agents.shared.prompts import UNTRUSTED_RULE, spotlight
from agents.shared.schemas import FraudAssessment, FraudRequest

SYSTEM = (
    "You are a special-investigations analyst for a homeowners insurer. Review the claim facts and "
    "the evidence from your tools and list fraud signals you can SUPPORT from them (new policy, "
    "watchlisted vendor, repeat claimants, late reporting, implausible or inconsistent story). "
    "Score from 0 (no concern) to 1 (near certain fraud). Be conservative: a score of 0.7 or more "
    "sends a claim to a human. List only signals backed by evidence. " + UNTRUSTED_RULE
)


class HistoryArgs(BaseModel):
    claimant_sub: str = Field(max_length=128, description="The claimant of THIS claim")


class VendorArgs(BaseModel):
    vendor_id: str = Field(max_length=40, description="The vendor on THIS claim")


class FraudAgent:
    def __init__(self, llm: LLM, gateway: GatewayClient | Any) -> None:
        self.llm, self.gw = llm, gateway

    def assess(self, req: FraudRequest) -> FraudAssessment:
        with telemetry.span("fraud.assess", {"agent.name": "fraud", "claim.id": req.claim_id}):
            out = self._assess(req)
            telemetry.set_attrs(**{"fraud.score": out.score, "fraud.signals": len(out.signals)})
            return out

    def _assess(self, req: FraudRequest) -> FraudAssessment:
        evidence: dict[str, Any] = {}

        # Tools are pinned to THIS claim's claimant and vendor: injected text cannot make the agent
        # look up anyone else.
        def history(args: dict[str, Any]) -> Any:
            if args["claimant_sub"] != req.claimant_sub:
                return {"error": "only this claim's claimant may be queried"}
            evidence["history"] = self.gw.data(gw.CLAIM_HISTORY, {"claimant_sub": req.claimant_sub})
            return evidence["history"]

        def vendor(args: dict[str, Any]) -> Any:
            if args["vendor_id"] != req.vendor_id:
                return {"error": "only this claim's vendor may be queried"}
            evidence["vendor"] = self.gw.data(gw.VENDOR_WATCHLIST, {"vendor_id": req.vendor_id})
            return evidence["vendor"]

        tools = [
            Tool("claim_history", "Prior claims by this claimant.", HistoryArgs, history),
            Tool(
                "vendor_watchlist",
                "Whether this claim's vendor is watchlisted.",
                VendorArgs,
                vendor,
            ),
        ]
        facts = req.model_dump(mode="json", exclude={"description"})
        user = f"Claim facts: {facts}\nNarrative:\n{spotlight(req.description)}"
        try:
            llm_view: FraudAssessment | None = self.llm.with_tools(
                FraudAssessment, SYSTEM, user, tools, max_calls=3
            )
        except GuardrailIntervened:
            raise  # never fall back around the guardrail: the caller escalates
        except Exception:  # noqa: BLE001 - the deterministic floor still stands
            llm_view = None

        # Evidence the floor depends on is gathered by code if the model skipped it. A tool
        # failure raises: an unknown score is treated as maximal risk by the orchestrator.
        if req.vendor_id and "vendor" not in evidence:
            vendor({"vendor_id": req.vendor_id})
        listed = bool(req.vendor_id and evidence.get("vendor", {}).get("watchlisted"))
        return signals.merge(signals.floor(req, listed), llm_view)
