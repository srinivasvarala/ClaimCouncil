"""Coverage: Haiku searches the policy documents (a read-only tool loop, at most 4 searches) and
returns a verdict with citations. Every citation must be a clause ID that appeared in the text it
actually retrieved; anything else is dropped, and a verdict left with no citation becomes
'unclear' (which the rules escalate)."""

import re
from typing import Any

from pydantic import BaseModel, Field

from agents.orchestrator.record import trim_evidence
from agents.orchestrator.state import ClaimState, Deps, event, flag, why
from agents.shared.guardrail import GuardrailIntervened
from agents.shared.llm import Tool
from agents.shared.prompts import UNTRUSTED_RULE, spotlight
from agents.shared.schemas import ClaimView, CoverageFinding, Policy

CLAUSE_ID = re.compile(r"\[([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)\]")
MAX_SEARCHES = 4

SYSTEM = (
    "You are the coverage analyst for a homeowners (HO-3) insurer. Decide whether the claimed cause "
    "of loss is covered under the policy wording and the endorsements listed on THIS policy. "
    "Search the policy documents with the tool (cite exact clause IDs as written in square "
    "brackets, e.g. HO3-S1-FIRE or HO-FL-01). Rules: (1) an excluded cause is covered only if an "
    "endorsement that restores it is listed on this policy; (2) if it is excluded and the policy "
    "lacks the endorsement, verdict is 'excluded' and you cite BOTH the exclusion clause and the "
    "endorsement that would have restored it; (3) if a sublimit or endorsement cap applies, set "
    "limit_cap to the dollar figure stated in the retrieved text and cite its clause; never invent "
    "a number; (4) if you cannot support a verdict from retrieved text, answer 'unclear'. "
    "Cite only IDs you saw in search results. " + UNTRUSTED_RULE
)


class SearchArgs(BaseModel):
    query: str = Field(max_length=300, description="What to look up in the policy documents")


def make_coverage(deps: Deps):
    def coverage(state: ClaimState) -> dict[str, Any]:
        claim = ClaimView.model_validate(state["claim"])
        policy = Policy.model_validate(state["policy"])
        seen: set[str] = set()
        retrieved: list[str] = []
        evidence: list[dict[str, str]] = []

        def search(args: dict[str, Any]) -> Any:
            hits = deps.search(args["query"], policy.state)
            for h in hits:
                seen.update(CLAUSE_ID.findall(h["text"]))
                retrieved.append(h["text"])
                evidence.append({"source": str(h["source"]), "text": h["text"]})
            return [{"source": h["source"], "text": h["text"]} for h in hits]

        tool = Tool(
            "search_policy_documents", "Hybrid search of the policy documents.", SearchArgs, search
        )
        user = (
            f"Policy: state={policy.state} form={policy.form} endorsements={policy.endorsements}\n"
            f"Claim: cause_of_loss={claim.loss_type} property={claim.property_type} "
            f"claimed_amount={claim.claimed_amount}\n"
            f"Narrative:\n{spotlight(claim.description)}"
        )
        try:
            found = deps.llm("coverage").with_tools(
                CoverageFinding, SYSTEM, user, [tool], max_calls=MAX_SEARCHES
            )
        except GuardrailIntervened as exc:  # never retried: no finding, and the claim escalates
            return {"coverage": None, **flag("coverage", exc)}
        except Exception as exc:  # noqa: BLE001 - fail closed: no finding means escalation
            return {"coverage": None, **event("coverage", "fail_closed", reason=why(exc))}

        # Contextual grounding: the rationale must be supported by the text that was retrieved.
        if retrieved and found.rationale.strip():
            try:
                deps.guard.screen_output(
                    found.rationale,
                    grounding_source="\n\n".join(retrieved),
                    query=(
                        f"Is a {claim.loss_type} loss to {claim.property_type} covered under a "
                        f"{policy.form} policy with endorsements {', '.join(policy.endorsements) or 'none'}?"
                    ),
                )
            except GuardrailIntervened as exc:
                return {"coverage": None, **flag("coverage", exc)}

        valid = [c for c in found.citations if c in seen]
        dropped = len(found.citations) - len(valid)
        found = found.model_copy(update={"citations": valid})
        if not valid:
            found = found.model_copy(update={"verdict": "unclear", "limit_cap": None})
        return {
            "coverage": found.model_dump(),
            "evidence": trim_evidence(evidence),
            **event(
                "coverage",
                "ok",
                verdict=found.verdict,
                citations=len(valid),
                dropped_citations=dropped,
                limit_cap=found.limit_cap,
            ),
        }

    return coverage
