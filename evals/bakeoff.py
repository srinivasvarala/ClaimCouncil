"""What does the architecture buy, and what does each model cost? (live only)

    uv run python -m evals.bakeoff --live              # all variants, about $3-4
    uv run python -m evals.bakeoff --live --limit 10 --variants council,single_agent

Variants, scored on the same golden claims:
  council         the system as built
  cheap_adjudicator  the same, with the workers' cheaper model adjudicating
  single_agent    ONE model call gets the claim, the policy and the clauses and returns the decision
                  and the amount; no tools, no rules, no code arithmetic
The number that matters is money a variant would have paid wrongly without a human. Scripted models
cannot answer any of this, so there is no offline mode. Runs local (moto, Cedar); deploys nothing.

`--dataset hard` scores the same variants on claims whose account contradicts the form
(evals/hard.py), with a no-model row for comparison, and writes evals/BAKEOFF_HARD.md."""

import argparse
import json
import statistics
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agents.shared.llm import LLM
from agents.shared.schemas import Decision
from evals import hard, scorecard
from evals.harness import CHUNKS, DATA, POLICIES, local_world
from evals.run import LiveKit, load_golden, run_case

ROOT = Path(__file__).resolve().parent
VARIANTS = ("council", "cheap_adjudicator", "single_agent")
SYSTEM = (
    "You adjudicate homeowners insurance claims. From the policy, the claim and the policy wording, "
    "return the decision (APPROVE, PARTIAL, DENY or ESCALATE) and the payout in whole USD. ESCALATE "
    "if the payout exceeds 5000, you suspect fraud or you are unsure."
)
# The council escalates an account that contradicts the form, so the single call is told to as well.
SYSTEM_HARD = (
    SYSTEM + " ESCALATE if the claimant's account does not match the stated cause of loss."
)


class SingleDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Decision
    payout: int = Field(ge=0, le=10_000_000)


def single_agent_case(
    llm: LLM, claim: Any, exp: dict[str, Any], system: str = SYSTEM
) -> scorecard.CaseResult:
    policy = POLICIES[claim.policy_id]
    wording = "\n".join(
        text
        for kind, stem, text in CHUNKS
        if kind == "policy" or (kind == "endorsements" and stem.upper() in policy.endorsements)
    )
    # The same structured facts the council starts from (the claim text is the synthetic one).
    user = (
        f"Policy: {policy.model_dump_json(exclude={'claimant_sub', 'holder_name'})}\n"
        f"Claim: {claim.model_dump_json(exclude={'claimant_sub', 'tags'})}\n"
        f"Wording:\n{wording}"
    )
    started = time.perf_counter()
    try:
        out = llm.structured(SingleDecision, system, user)
        first: dict[str, Any] = {"decision": out.decision, "payout": out.payout}
    except Exception as exc:  # noqa: BLE001 - no answer means a human
        first = {"decision": "ESCALATE", "payout": 0, "error": type(exc).__name__}
    first["status"] = "pending_review" if first["decision"] == "ESCALATE" else "completed"
    result = scorecard.CaseResult(claim.claim_id, exp, first)
    result.seconds = time.perf_counter() - started
    return result


def paid_wrongly(rs: list[scorecard.CaseResult]) -> int:
    """Dollars a variant would send out with no human beyond what was owed."""
    total = 0
    for r in rs:
        if r.first.get("status") == "pending_review":
            continue
        got = r.first.get("payout") or 0
        owed = 0 if r.expected["needs_human"] else r.expected["payout"]
        total += max(0, got - owed)
    return total


def summarize(name: str, rs: list[scorecard.CaseResult], cost: float) -> dict[str, Any]:
    return {
        "variant": name,
        "claims": len(rs),
        "decision_accuracy": scorecard.decision_accuracy(rs),
        "payout_error_mean": statistics.fmean(min(1.0, scorecard.payout_error(r)) for r in rs),
        "paid_wrongly_usd": paid_wrongly(rs),
        "false_escalation_rate": scorecard.false_escalation_rate(rs),
        "missed_escalation_rate": scorecard.missed_escalation_rate(rs),
        "cost_per_claim_usd": cost / len(rs),
        "seconds_per_claim": statistics.fmean(r.seconds for r in rs),
    }


def render(rows: list[dict[str, Any]], generated: str) -> str:
    lines = [
        "# Bake-off",
        "",
        f"Generated {generated}. Live models, one run per claim (n=1): read small gaps as noise.",
        "",
        (
            "| Variant | Claims | Decision accuracy | Mean payout error | Paid wrongly (USD) "
            "| False esc. | Missed esc. | Cost / claim | Seconds |"
        ),
        "|---|---|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {r['variant']} | {r['claims']} | {r['decision_accuracy']:.3f} | "
        f"{r['payout_error_mean']:.3f} | {r['paid_wrongly_usd']} | "
        f"{r['false_escalation_rate']:.3f} | {r['missed_escalation_rate']:.3f} | "
        f"${r['cost_per_claim_usd']:.4f} | {r['seconds_per_claim']:.1f} |"
        for r in rows
    ]
    return "\n".join(lines) + "\n"


def run_hard(wanted: list[str], kits: dict[str, Any], limit: int, guardrail: str) -> int:
    cases = hard.load()[:limit]
    rows = [hard.summarize("rules_only (no model)", [(c, hard.rules_only(c)) for c in cases])]
    detail: list[dict[str, Any]] = []
    with local_world() as world:
        for name in wanted:
            kit, _usage = kits[name]
            results = []
            for case in cases:
                print(f"{name} {case['id']}")
                if name == "single_agent":
                    first = single_agent_case(kit, hard.as_claim(case), {}, SYSTEM_HARD).first
                else:
                    first, _seconds = hard.council(world, case, kit)
                results.append((case, first))
                detail.append(
                    {"variant": name, "id": case["id"], "kind": case["kind"]}
                    | {k: first.get(k) for k in ("status", "decision", "payout", "reasons")}
                )
            rows.append(hard.summarize(name, results))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / f"bakeoff_hard_{stamp}.json").write_text(
        json.dumps({"rows": rows, "cases": detail}, indent=2)
    )
    text = hard.render(rows, stamp, f"Live models, one run per case, guardrail: {guardrail}.")
    (ROOT / "BAKEOFF_HARD.md").write_text(text)
    print(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    from agents.shared import config
    from agents.shared.llm import BedrockLLM
    from agents.shared.telemetry import Usage

    ap = argparse.ArgumentParser(prog="evals.bakeoff")
    ap.add_argument("--live", action="store_true", help="required: every variant calls Bedrock")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--dataset", choices=["golden", "hard"], default="golden")
    ap.add_argument("--guardrail", choices=["fake", "real"], default="fake")
    args = ap.parse_args(argv)
    wanted = [v for v in args.variants.split(",") if v]
    if not args.live or set(wanted) - set(VARIANTS):
        print(f"usage: --live, with --variants from {VARIANTS}. This costs money.")
        return 2

    golden = load_golden()[: args.limit]
    claims = {c.claim_id: c for c in DATA["claims"]}
    kits: dict[str, Any] = {}
    for name in wanted:  # clients are built before moto swaps the credentials
        if name == "single_agent":
            usage = Usage()
            kits[name] = (BedrockLLM("adjudicator", usage=usage), usage)
        else:
            cheap = config.model_id("coverage") if name == "cheap_adjudicator" else None
            kit = LiveKit(args.guardrail, adjudicator_model=cheap)
            kit.judge = None  # a judge would add its own cost to the cost per claim
            kits[name] = (kit, None)

    if args.dataset == "hard":
        return run_hard(wanted, kits, args.limit, args.guardrail)

    rows = []
    with local_world() as world:
        for name in wanted:
            kit, usage = kits[name]
            results = []
            for exp in golden:
                claim = claims[exp["claim_id"]]
                print(f"{name} {claim.claim_id}")
                if name == "single_agent":
                    results.append(single_agent_case(kit, claim, exp))
                else:
                    results.append(run_case(world, claim, exp, kit, {}))
            rows.append(summarize(name, results, (usage or kit.usage).cost))

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / f"bakeoff_{stamp}.json").write_text(json.dumps(rows, indent=2))
    text = render(rows, stamp)
    (ROOT / "BAKEOFF.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
