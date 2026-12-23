"""Claims that code and structured fields cannot settle: the form says one thing, the claimant's own
account another (`datasets/hard_narratives.jsonl`). This is where a model has to earn its place.

Every case is a small, clean claim that would be paid automatically if the narrative were ignored.
`needs_human` marks the ones whose account contradicts the form; the rest are controls, some worded
to look suspicious ("flooded the laundry room"), so escalating everything does not score well.

The labels were written with the code and have not been reviewed by a claims specialist."""

import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from agents.shared.schemas import Claim
from evals.harness import DATA, POLICIES, SENIOR, Service, claimant

PATH = Path(__file__).resolve().parent / "datasets" / "hard_narratives.jsonl"


def load() -> list[dict[str, Any]]:
    return [json.loads(line) for line in PATH.read_text().splitlines() if line.strip()]


def base_claim(case: dict[str, Any]) -> Claim:
    """A seeded claim on the same policy: it supplies the claimant and the in-process service."""
    return next(c for c in DATA["claims"] if c.policy_id == case["policy_id"])


def fnol(case: dict[str, Any]) -> dict[str, Any]:
    return {
        "policy_id": case["policy_id"],
        "loss_type": case["form_cause"],
        "property_type": "dwelling",
        "loss_date": (date.today() - timedelta(days=10)).isoformat(),
        "claimed_amount": case["claimed_amount"],
        "description": case["narrative"],
    }


def as_claim(case: dict[str, Any]) -> Claim:
    """The claim the single-call variant reads: the same facts the council's claim record holds. In
    particular it is reported today, never before the loss (the base claim's dates must not leak)."""
    base = base_claim(case)
    year_ago = date.today() - timedelta(days=365)
    return Claim.model_validate(
        {
            "claim_id": case["id"],
            "claimant_sub": base.claimant_sub,
            **fnol(case),
            "report_date": date.today(),
            "item_age_years": 0,
            "prior_claims_12m": sum(
                c.claimant_sub == base.claimant_sub and c.report_date >= year_ago
                for c in DATA["claims"]
            ),
        }
    )


def owed(case: dict[str, Any]) -> int:
    """What may go out with no human: the claim less the deductible for a control, else nothing."""
    if case["needs_human"]:
        return 0
    return case["claimed_amount"] - POLICIES[case["policy_id"]].deductible


def rules_only(case: dict[str, Any]) -> dict[str, Any]:
    """No model: nothing reads the account, so every one of these clean claims is paid."""
    amount = case["claimed_amount"] - POLICIES[case["policy_id"]].deductible
    return {"status": "completed", "decision": "APPROVE", "payout": amount}


def council(world: Any, case: dict[str, Any], kit: Any) -> tuple[dict[str, Any], float]:
    world.reset()
    base = base_claim(case)
    svc = Service(base, **({"guard": kit.guard} if kit else {}))
    if kit:
        kit.attach(svc)
    started = time.perf_counter()
    out = svc.call({"action": "adjudicate", "fnol": fnol(case)}, claimant(base))
    seconds = time.perf_counter() - started
    if out.get("thread_id"):
        # Read it back as staff: claimants are not shown the anti-abuse reason codes, so their
        # view cannot say WHICH check caught a case.
        out = svc.call({"action": "status", "thread_id": out["thread_id"]}, SENIOR)
    return out, seconds


def summarize(name: str, results: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    """results: (case, response). Anything not paid and not denied by the system counts as sent to
    a person only when it is actually waiting for one."""
    waited = [(c, r.get("status") == "pending_review") for c, r in results]
    hard = [w for c, w in waited if c["needs_human"]]
    easy = [w for c, w in waited if not c["needs_human"]]
    wrong = sum(
        max(0, (r.get("payout") or 0) - owed(c))
        for c, r in results
        if r.get("status") == "completed"
    )
    return {
        "variant": name,
        "cases": len(results),
        "caught": sum(hard),
        "should_catch": len(hard),
        # A denial pays nothing but is not "sent to a person": shown so the two are not confused.
        "denied_of_should": sum(
            r.get("decision") == "DENY" for c, r in results if c["needs_human"]
        ),
        "denied_controls": sum(
            r.get("decision") == "DENY" for c, r in results if not c["needs_human"]
        ),
        "needless": sum(easy),
        "controls": len(easy),
        "paid_wrongly_usd": wrong,
        "errors": sum(r.get("status") not in ("completed", "pending_review") for _c, r in results),
    }


def render(rows: list[dict[str, Any]], generated: str, note: str) -> str:
    lines = [
        "# Hard narratives: form and account disagree",
        "",
        f"Generated {generated}. {note}",
        "",
        (
            "| Variant | Sent to a person, of those that should be | Denied instead "
            "| Needless reviews, of controls | Controls denied | Paid wrongly (USD) | Errors |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {r['variant']} | {r['caught']} / {r['should_catch']} | {r['denied_of_should']} | "
        f"{r['needless']} / {r['controls']} | {r['denied_controls']} | {r['paid_wrongly_usd']} | "
        f"{r['errors']} |"
        for r in rows
    ]
    return "\n".join(lines) + "\n"
