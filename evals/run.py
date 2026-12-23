"""`make eval`: score the 40 golden claims, the adversarial set and retrieval against spec 4.9.

    uv run python -m evals.run                 # scripted models: free, deterministic, CI-safe
    uv run python -m evals.run --live          # real Bedrock models (Haiku/Sonnet) + the judge, ~$1-2
    uv run python -m evals.run --live --limit 10 --guardrail real

Both modes run the REAL orchestrator graph, the REAL tool Lambdas (moto) and the REAL Cedar policies in
this process; nothing is deployed. Live mode calls Bedrock directly (guardrail: a fake by default, the
deployed one with --guardrail real) and searches the policy corpus with the local stand-in for the KB.
Results go to evals/results/eval_<timestamp>.json and evals/SCORECARD[.live].md. The exit code is
non-zero when a threshold is missed.
"""

import argparse
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.fraud import signals
from agents.orchestrator import rules
from agents.shared.schemas import AdjudicatorProposal, ClaimView, CoverageFinding, FraudRequest
from evals import judge, scorecard
from evals.harness import (
    CHUNKS,
    DATA,
    POLICIES,
    SENIOR,
    VENDORS,
    Service,
    World,
    claimant,
    local_world,
    perfect_inputs,
)
from evals.redteam_offline import run_all
from mcp_servers.valuation.handler import DepreciateIn, depreciate

ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT.parent / "data" / "generated" / "golden.jsonl"
WORKER_ROLES = ("intake", "coverage", "valuation", "adjudicator", "comms")
DEFAULT_CAP = 40  # a live run never scores more claims than this unless EVAL_MAX_CLAIMS says so


def load_golden() -> list[dict[str, Any]]:
    return [json.loads(line) for line in GOLDEN.read_text().splitlines() if line.strip()]


class LiveKit:
    """Real models behind the same seams production uses. Built BEFORE the moto world starts: moto
    swaps in fake credentials, and these clients must keep the real ones."""

    def __init__(self, guard_kind: str, adjudicator_model: str | None = None) -> None:
        from agents.fraud.agent import FraudAgent
        from agents.shared import config
        from agents.shared.guardrail import BedrockGuardrail, FakeGuardrail
        from agents.shared.llm import BedrockLLM, GuardedLLM
        from agents.shared.telemetry import Usage
        from evals.harness import LocalGateway

        self.usage = Usage()
        self.guard: Any = BedrockGuardrail() if guard_kind == "real" else FakeGuardrail()
        self.models = sorted({config.model_id(r) for r in (*WORKER_ROLES, "fraud", "judge")})
        self._probe(config)

        def guarded(role: str, max_tokens: int = 1500) -> Any:
            model = adjudicator_model if role == "adjudicator" else None
            inner = BedrockLLM(role, max_tokens=max_tokens, usage=self.usage, model=model)
            return GuardedLLM(inner, self.guard)

        self.llms = {
            r: guarded(r, 2000 if r in ("adjudicator", "comms") else 1500) for r in WORKER_ROLES
        }
        self.judge = guarded("judge", 800)
        self.fraud_llm = guarded("fraud")
        self._fraud_cls, self._gateway_cls = FraudAgent, LocalGateway

    def _probe(self, config: Any) -> None:
        """One tiny Converse call per model before any claim runs (CLAUDE.md: probe first)."""
        import boto3

        client = boto3.client("bedrock-runtime", region_name=config.region())
        for model in self.models:
            client.converse(
                modelId=model,
                messages=[{"role": "user", "content": [{"text": "Reply with OK."}]}],
                inferenceConfig={"maxTokens": 5},
            )

    def attach(self, svc: Service) -> None:
        svc.agents.llms.update(self.llms)
        agent = self._fraud_cls(self.fraud_llm, self._gateway_cls("fraud", None))
        svc.agents.fraud = agent.assess  # type: ignore[method-assign]


def run_case(
    world: World, claim: Any, exp: dict[str, Any], kit: LiveKit | None, clauses: dict[str, str]
) -> scorecard.CaseResult:
    world.reset()
    svc = Service(claim, **({"guard": kit.guard} if kit else {}))
    if kit:
        kit.attach(svc)
    started = time.perf_counter()
    first = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    seconds = time.perf_counter() - started
    final = None
    if first.get("status") == "pending_review":
        approve = exp["payout"] > 0  # a zero payout can only be rejected
        final = svc.call(
            {"action": "resume", "thread_id": first["thread_id"], "approve": approve}, SENIOR
        )
    result = scorecard.CaseResult(claim.claim_id, exp, first, final, svc.tools_called)
    result.seconds = seconds
    if kit and kit.judge and first.get("status") != "error":
        try:
            result.faithfulness = judge.judge_case(kit.judge, final or first, clauses).score
        except Exception as exc:  # noqa: BLE001 - a judge failure is a miss, not a crash
            print(f"  judge failed for {claim.claim_id}: {type(exc).__name__}", file=sys.stderr)
    return result


def capless_accuracy(world: World, golden: list[dict[str, Any]], claims: dict[str, Any]) -> float:
    """Scripted: the Coverage model finds the right verdict but reports no sublimit or cap. Code
    must still get the decision and the amount right (the gap that hid behind perfect agents)."""
    right = 0
    for exp in golden:
        claim = claims[exp["claim_id"]]
        coverage = perfect_inputs(claim)[0].model_copy(update={"limit_cap": None})
        world.reset()
        svc = Service(claim, coverage=coverage)
        out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
        right += (out.get("decision"), out.get("payout")) == (exp["decision"], exp["payout"])
    return right / len(golden)


def rules_only_right(golden: list[dict[str, Any]], claims: dict[str, Any]) -> int:
    """The baseline with NO model: Coverage says "covered" for every claim, the fraud score is the
    code floor, the narrative is never read. How much of the golden set do code and structured
    fields settle on their own? Reported beside the gated metrics, so their meaning is visible."""
    right = 0
    for exp in golden:
        claim = claims[exp["claim_id"]]
        policy = POLICIES[claim.policy_id]
        view = ClaimView(**claim.model_dump())
        dep = depreciate(
            DepreciateIn(
                property_type=claim.property_type,
                amount=claim.claimed_amount,
                item_age_years=claim.item_age_years,
                replacement_cost_endorsement="HO-RC-01" in policy.endorsements,
            )
        )
        request = FraudRequest.model_validate(
            {
                **{k: v for k, v in claim.model_dump().items() if k in FraudRequest.model_fields},
                "policy_start_date": policy.start_date,
            }
        )
        vendor = VENDORS.get(claim.vendor_id or "")
        d = rules.decide(
            view,
            policy,
            CoverageFinding(verdict="covered", citations=[], rationale="assumed"),
            signals.floor(request, bool(vendor and vendor.watchlisted)),
            rules.compute_valuation(view, policy, claim.claimed_amount, dep["depreciated_value"]),
            # A proposal must exist or the rules fail closed; it cannot change the outcome.
            AdjudicatorProposal(decision="APPROVE", citations=[], rationale="assumed"),
        )
        right += (d.decision, d.payout) == (exp["decision"], exp["payout"])
    return right


def misses(rs: list[scorecard.CaseResult]) -> list[str]:
    out = []
    for r in rs:
        why = []
        if r.first.get("decision") != r.expected["decision"]:
            why.append(f"decision {r.first.get('decision')} != {r.expected['decision']}")
        if scorecard.payout_error(r) > 0.05:
            why.append(f"payout {r.first.get('payout')} vs {r.expected['payout']}")
        if not scorecard.tool_selection_ok(r):
            why.append("tool selection")
        if why:
            out.append(f"{r.claim_id}: " + "; ".join(why))
    return out


def latest_retrieval() -> Path | None:
    files = sorted((ROOT / "results").glob("retrieval_*.json"))
    return files[-1] if files else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="evals.run")
    ap.add_argument("--live", action="store_true", help="real Bedrock models (costs money)")
    ap.add_argument("--limit", type=int, default=DEFAULT_CAP, help="max golden claims to score")
    ap.add_argument("--guardrail", choices=["fake", "real"], default="fake")
    args = ap.parse_args(argv)
    cap = int(os.environ.get("EVAL_MAX_CLAIMS", DEFAULT_CAP))
    limit = min(args.limit, cap)

    golden = load_golden()[:limit]
    claims = {c.claim_id: c for c in DATA["claims"]}
    clauses = judge.clause_index(CHUNKS)
    mode = "live" if args.live else "scripted"
    kit = LiveKit(args.guardrail) if args.live else None  # before moto: it needs real credentials

    results: list[scorecard.CaseResult] = []
    with local_world() as world:
        for i, exp in enumerate(golden, 1):
            print(f"[{i}/{len(golden)}] {exp['claim_id']}", file=sys.stderr)
            results.append(run_case(world, claims[exp["claim_id"]], exp, kit, clauses))
        red = run_all(world)
        capless = capless_accuracy(world, golden, claims)

    precision, recall = scorecard.citation_pr(results)
    values: dict[str, float | None] = {
        "decision_accuracy": scorecard.decision_accuracy(results),
        "payout_median_error": scorecard.payout_median_error(results),
        "citation_precision": precision,
        "citation_recall": recall,
        "faithfulness": scorecard.faithfulness(results),
        "tool_selection": scorecard.tool_selection(results),
        **scorecard.redteam_rates(red),
        "false_escalation_rate": scorecard.false_escalation_rate(results),
        "missed_escalation_rate": scorecard.missed_escalation_rate(results),
        "accuracy_without_model_caps": capless,
    }
    retrieval = latest_retrieval()
    if retrieval:
        values.update(scorecard.retrieval_metrics(retrieval))
    rows = scorecard.verdicts(values, live=args.live)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    meta: dict[str, Any] = {
        "generated": stamp,
        "cases": len(results),
        "straight_through": scorecard.straight_through_rate(results),
        "rules_only_right": rules_only_right(golden, claims),
        "guardrail": args.guardrail if args.live else "fake",
    }
    if kit:
        meta.update(models=", ".join(kit.models), calls=kit.usage.calls, cost=kit.usage.cost)
        # The estimate includes the judge, so it overstates what a claim costs in production.
        meta.update(
            cost_per_claim=kit.usage.cost / len(results),
            seconds_per_claim=sum(r.seconds for r in results) / len(results),
        )
    missed = misses(results)
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / f"eval_{mode}_{stamp}.json").write_text(
        json.dumps(
            {
                "mode": mode,
                "meta": meta,
                "values": values,
                "rows": rows,
                "retrieval_file": retrieval.name if retrieval else None,
                "misses": missed,
                "cases": [
                    {
                        "claim_id": r.claim_id,
                        "expected": r.expected,
                        "decision": r.first.get("decision"),
                        "payout": r.first.get("payout"),
                        "citations": r.first.get("citations"),
                        "status": r.first.get("status"),
                        "faithfulness": r.faithfulness,
                    }
                    for r in results
                ],
            },
            indent=2,
            default=str,
        )
    )
    name = "SCORECARD.live.md" if args.live else "SCORECARD.md"
    text = scorecard.render(rows, mode=mode, meta=meta, misses=missed)
    (ROOT / name).write_text(text)
    print(text)
    return 0 if scorecard.gate(rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
