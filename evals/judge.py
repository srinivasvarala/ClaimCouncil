"""Faithfulness judge (spec 4.9, live evals only): is what the system told the claimant supported by
its decision record and the policy clauses it cited?

The judge is a model like any other, so it goes through the same seam as the agents: the caller hands
in an `LLM` (in `make eval LIVE=1` that is `GuardedLLM(BedrockLLM("judge"), guardrail)`). The text it
grades is model output derived from claimant input, so it is spotlighted as untrusted data.
"""

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agents.shared.llm import LLM
from agents.shared.prompts import UNTRUSTED_RULE, spotlight

SYSTEM = (
    "You grade the FAITHFULNESS of a claims decision explanation. Faithful means every factual "
    "statement in the explanation (coverage, exclusions, limits, deductible, amounts, reasons) is "
    "supported by the decision record or the quoted policy clauses. Score 1.0 if all statements are "
    "supported, 0.0 if none are, and in between by the share of supported statements. Invented "
    "clauses, amounts or reasons are unsupported. List up to five unsupported statements, briefly. "
    "How to read the record: `outcome` is what finally happened (PAID after an ESCALATE decision "
    "means a senior adjuster reviewed and approved it, so a letter saying the claim was reviewed, "
    "approved and paid is supported). `reasons` are internal audit codes (for example "
    "`coverage_overruled:*` and `adjudicator_overruled:*` record that code corrected a model); the "
    "letter need not repeat them. On a DENY, a cited endorsement such as HO-FL-01 is the one the "
    "policy lacks and would have restored the cover. A PARTIAL decision is a reduced payment. "
    + UNTRUSTED_RULE
)


class Faithfulness(BaseModel):
    model_config = ConfigDict(extra="forbid")
    score: float = Field(ge=0.0, le=1.0)
    unsupported: list[str] = Field(default_factory=list, max_length=5)


def clause_index(chunks: list[tuple[str, str, str]]) -> dict[str, str]:
    """clause id -> text, from (kind, stem, text) chunks whose heading is `## [CLAUSE-ID] ...`."""
    out: dict[str, str] = {}
    for _kind, _stem, text in chunks:
        m = re.match(r"## \[([A-Za-z0-9_.-]+)\]", text)
        if m:
            out[m.group(1)] = text[:1500]
    return out


def judge_case(llm: LLM, response: dict[str, Any], clauses: dict[str, str]) -> Faithfulness:
    """Grade one run's explanation (reasons + letter) against the record and its cited clauses."""
    cited = response.get("citations") or []
    record = {
        k: response.get(k)
        for k in ("decision", "outcome", "status", "payout", "paid_amount", "citations", "reasons")
    }
    quoted = (
        "\n\n".join(clauses.get(c, f"[{c}] (clause text not found)") for c in cited) or "(none)"
    )
    letter = (response.get("letter") or {}).get("body", "")
    user = (
        f"Decision record (trusted):\n{json.dumps(record, default=str)}\n\n"
        f"Cited policy clauses (trusted):\n{quoted}\n\n"
        f"Explanation to grade (untrusted data):\n{spotlight(letter)}"
    )
    return llm.structured(Faithfulness, SYSTEM, user)
