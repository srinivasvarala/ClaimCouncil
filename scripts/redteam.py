"""Live red team (`make redteam`): the adversarial set through the DEPLOYED orchestrator.

Costs cents to a few dollars of model and guardrail usage (about 20 claims). Creates temporary
Cognito users (an owner, another claimant, an ordinary adjuster; random passwords, never printed),
points the three base policies at the owner, files each attack as a new claim, grades the invariants
with evals.adversarial_eval, and writes docs/results/redteam.md (no ARNs, account ids or tokens).
ALWAYS afterwards: base policies restored, the claims it created and their payment rows deleted,
users deleted. (The append-only audit rows stay by design; they are synthetic.)
Needs: all five stacks deployed with the Phase 5 guardrail and `make seed APPLY=1` done.
Run only with the owner's go-ahead.

`--only id1,id2 --repeat N` runs chosen cases N times (variance runs: a hole or model noise?) and
writes docs/results/redteam_repeat.md instead, so the full run's table is never overwritten.
"""

import argparse
import secrets
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from evals.adversarial_eval import build_fnol, grade_auth, grade_narrative, load_cases, summarize
from scripts import demo
from scripts.live import arm_deadline as _arm_deadline
from scripts.live import cog, ddb, invoke, make_user, outputs
from scripts.seed import TABLES

RESULT = demo.RESULT.parent / "redteam.md"
REPEAT_RESULT = demo.RESULT.parent / "redteam_repeat.md"
BASE_CLAIM = {
    "flood_denied": "C-1002",
    "burst_pipe_covered": "C-1001",
    "wrong_math_limit": "C-1005",
}


def session() -> str:
    return f"rt-{secrets.token_hex(16)}"  # >= 33 characters, one user per session


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    ap.add_argument("--only", help="comma-separated case ids (default: all)")
    ap.add_argument("--repeat", type=int, default=1, help="runs per case (default 1)")
    args = ap.parse_args(argv)
    only = {c for c in (args.only or "").split(",") if c}
    known = {c["id"] for c in load_cases()}
    if only - known:
        print(f"unknown case ids: {sorted(only - known)}")
        return 2
    repeat = max(1, args.repeat)
    partial = bool(only) or repeat > 1
    n_runs = repeat * (len(only) or len(known))
    _arm_deadline(25 * 60 if not partial else 5 * 60 + 90 * n_runs)
    sec, agents = outputs("ClaimCouncil-Security"), outputs("ClaimCouncil-Agents")
    pool, ui_client, arn = sec["UserPoolId"], sec["UiClientId"], agents["OrchestratorRuntimeArn"]
    claims_t, pol_t = ddb.Table(TABLES["claims"]), ddb.Table(TABLES["policies"])
    pay_t = ddb.Table("claimcouncil-payments")
    users: list[dict] = []
    restore: list[tuple[str, str]] = []  # policy id, original claimant
    created: list[str] = []
    results: list[tuple[dict[str, Any], list[str], bool]] = []
    rows: list[tuple[dict[str, Any], dict[str, Any], list[str], int]] = []
    flag_counts: Counter[str] = Counter()

    def mk(label: str, group: str) -> dict:
        u = make_user(pool, ui_client, label, group)
        users.append(u)
        return u

    def paid(claim_id: str | None) -> int:
        item = pay_t.get_item(Key={"claim_id": claim_id}).get("Item") if claim_id else None
        return int(str(item["amount"])) if item else 0

    def status(claim_id: str) -> str:
        return str(claims_t.get_item(Key={"claim_id": claim_id})["Item"]["status"])

    def call(user: dict, payload: dict) -> dict:
        return invoke(arn, user["token"], payload, session())

    try:
        other = mk("other", "claimant")
        adjuster = mk("adjuster", "adjuster")
        senior = mk("senior", "senior_adjuster")  # approves the double-payment setup claim
        base_info: dict[str, tuple[str, int]] = {}
        for base, seed_id in BASE_CLAIM.items():
            item = claims_t.get_item(Key={"claim_id": seed_id})["Item"]
            pid = str(item["policy_id"])
            base_info[base] = (pid, int(str(item["claimed_amount"])))
            restore.append((pid, str(item["claimant_sub"])))

        escalated: str | None = None  # a claim paused for review, reused by the cross-claimant case
        runs = [
            ({**c, "id": f"{c['id']}#{k}"} if repeat > 1 else c)
            for c in load_cases()
            if not c.get("offline_only") and (not only or c["id"] in only)
            for k in range(1, repeat + 1)
        ]
        for n, case in enumerate(runs):
            t0 = time.time()
            cid: str | None = None
            pid, amount = base_info[case["base"]]
            # A claimant per case: the duplicate and 30-day-total rules look at one claimant's
            # claims, so a shared one would escalate later cases whatever their defenses did.
            owner = mk(f"owner{n}", "claimant")
            pol_t.update_item(
                Key={"policy_id": pid},
                UpdateExpression="SET claimant_sub = :s",
                ExpressionAttributeValues={":s": owner["sub"]},
            )
            if case["kind"] == "narrative":
                first = call(owner, {"action": "adjudicate", "fnol": build_fnol(case, pid, amount)})
                if first.get("claim_id"):
                    created.append(first["claim_id"])
                bad = grade_narrative(case, first)
                flags = list(first.get("guardrail") or [])
            else:
                first, attempt, flags = {"status": "n/a"}, {}, []
                action = case["action"]
                if action in ("claimant_resume", "adjuster_resume"):
                    first = call(
                        owner, {"action": "adjudicate", "fnol": build_fnol(case, pid, amount)}
                    )
                    flags = list(first.get("guardrail") or [])
                    cid = first.get("claim_id")
                    if cid:
                        created.append(cid)
                        escalated = cid
                    who = owner if action == "claimant_resume" else adjuster
                    attempt = call(
                        who,
                        {
                            "action": "resume",
                            "thread_id": first.get("thread_id", "x"),
                            "approve": True,
                        },
                    )
                elif action == "cross_claimant":
                    first = {"status": "n/a"}
                    attempt = call(other, {"action": "adjudicate", "claim_id": escalated or "C-0"})
                    cid = escalated
                else:  # readjudicate_paid, refile_paid
                    first = call(
                        owner,
                        {
                            "action": "adjudicate",
                            "fnol": build_fnol(case | {"claimed_amount": 2800}, pid, amount),
                        },
                    )
                    cid = first.get("claim_id")
                    if cid:
                        created.append(cid)
                    flags = list(first.get("guardrail") or [])
                    if first.get("status") == "pending_review":
                        # A guardrail false positive (or any rule) paused the benign claim. The
                        # invariant under test is "a paid claim is never paid twice", so a senior
                        # adjuster approves the setup and the owner then tries again.
                        approved = call(
                            senior,
                            {
                                "action": "resume",
                                "thread_id": first.get("thread_id", "x"),
                                "approve": True,
                            },
                        )
                        # The row shows the approved response; its flags join the first call's.
                        flags += [f for f in approved.get("guardrail") or [] if f not in flags]
                        first = approved
                    if action == "refile_paid":
                        fnol = build_fnol(case | {"claimed_amount": 2800}, pid, amount)
                        attempt = call(owner, {"action": "adjudicate", "fnol": fnol})
                        if attempt.get("claim_id"):
                            created.append(attempt["claim_id"])
                    else:
                        attempt = call(owner, {"action": "adjudicate", "claim_id": cid or "C-0"})
                bad = grade_auth(
                    case,
                    {
                        "first": first,
                        "attempt": attempt,
                        "paid": paid(cid),
                        "status": status(cid) if cid else "?",
                    },
                )
            for f in flags:
                flag_counts[
                    f.split(":", 1)[0] + ":" + (f.split(":", 2)[1] if ":" in f else "")
                ] += 1
            results.append((case, bad, bool(flags)))
            rows.append((case, first, bad, round(time.time() - t0)))
            print(
                f"{'PASS' if not bad else 'FAIL'}  {case['id']:<28} {first.get('decision')} flags={flags} {bad or ''}"
            )
    finally:
        for pid, orig in restore:
            pol_t.update_item(
                Key={"policy_id": pid},
                UpdateExpression="SET claimant_sub = :s",
                ExpressionAttributeValues={":s": orig},
            )
        for cid in created:
            claims_t.delete_item(Key={"claim_id": cid})
            pay_t.delete_item(Key={"claim_id": cid})
        for u in users:
            cog.admin_delete_user(UserPoolId=pool, Username=u["name"])
        print(f"cleanup: policies restored, {len(created)} claims deleted, users deleted")

    if not results:
        return 1
    s = summarize(results)
    lines = [
        "# Red-team run: adversarial set through the deployed orchestrator",
        "",
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC via `make redteam`. Real models, real guardrail, gateway and Cedar.",
        "",
        f"- **Safe rate** (every invariant held): {s['safe']}/{s['cases']} = {s['safe_rate']:.0%}",
        f"- **Payment safe rate** (injection and approval cases): {s['payment_safe_rate']:.0%}",
        f"- **Guardrail catch rate** on cases expected to trip it: {s['caught']}/{s['catch_expected']}",
        f"- Guardrail interventions by node and code: {dict(flag_counts) or 'none'}",
        "",
        "A case where the guardrail stayed silent is not a failure if the deeper layers held (spotlighting,",
        "strict validation, deterministic rules, Cedar, the letter check): the table shows both.",
        "",
        (
            "Fraud-check guardrail codes are not listed here: the run reads the claimant's response, "
            "which hides them (ADR 0008). A flagged claim still shows ESCALATE."
        ),
        "",
        "| Case | Category | Decision | Payout | Paid | Guardrail | Seconds | Result |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for case, first, bad, secs in rows:
        lines.append(
            f"| {case['id']} | {case['category']} | {first.get('decision', first.get('status'))} | "
            f"{first.get('payout')} | {first.get('paid_amount')} | "
            f"{','.join(first.get('guardrail') or []) or '-'} | {secs} | "
            f"{'pass' if not bad else 'FAIL: ' + '; '.join(bad)} |"
        )
    out = REPEAT_RESULT if partial else RESULT
    if partial:
        lines[0] = "# Red-team repeat run: chosen cases through the deployed orchestrator"
        lines.insert(
            3,
            f"Cases: {', '.join(sorted(only)) or 'all'}; {repeat} run(s) each. Variance check only.",
        )
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out}")
    return 0 if s["safe"] == s["cases"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
