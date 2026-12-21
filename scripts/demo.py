"""Run the five demo scenarios live through the deployed orchestrator Runtime (`make demo`).

Costs a few cents of model usage per claim. Creates temporary Cognito users (a claimant per claim
and one senior adjuster; random passwords, never printed), points each seeded scenario claim at its
claimant, runs it, resumes escalations as the senior adjuster, grades the result with
evals.agents_eval, and writes docs/results/demo.md (no ARNs, account ids or tokens). The seeded
claims and the test users are ALWAYS restored/deleted afterwards.
Needs: all five stacks deployed and `make seed APPLY=1` done. Run only with the owner's go-ahead.
"""

import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from evals.agents_eval import grade, load_cases, resume_approves
from scripts.live import (
    arm_deadline,
    assign_claim,
    cog,
    ddb,
    invoke,
    make_user,
    outputs,
    restore_claim,
)
from scripts.seed import TABLES

RESULT = Path(__file__).resolve().parents[1] / "docs" / "results" / "demo.md"


def main() -> int:
    arm_deadline()
    sec, agents = outputs("ClaimCouncil-Security"), outputs("ClaimCouncil-Agents")
    pool, ui_client, arn = sec["UserPoolId"], sec["UiClientId"], agents["OrchestratorRuntimeArn"]
    claims_t, pol_t, pay_t = (
        ddb.Table(TABLES["claims"]),
        ddb.Table(TABLES["policies"]),
        ddb.Table("claimcouncil-payments"),
    )
    cases = [c for c in load_cases() if c["kind"] == "scenario"]
    users: list[dict] = []
    touched: list[tuple[str, str, str]] = []  # claim, policy, original claimant (to restore)
    rows, failures = [], 0
    try:
        senior = make_user(pool, ui_client, "senior", "senior_adjuster")
        users.append(senior)
        for case in cases:
            cid = case["claim_id"]
            who = make_user(pool, ui_client, cid.lower(), "claimant")
            users.append(who)
            touched.append(assign_claim(claims_t, pol_t, pay_t, cid, who["sub"]))

            session = f"demo-{cid}-{secrets.token_hex(12)}"  # >= 33 chars
            t0 = time.time()
            first = invoke(arn, who["token"], {"action": "adjudicate", "claim_id": cid}, session)
            final = None
            if first.get("status") == "pending_review":
                final = invoke(
                    arn,
                    senior["token"],
                    {
                        "action": "resume",
                        "thread_id": first["thread_id"],
                        "approve": resume_approves(case),
                    },
                    f"demo-review-{cid}-{secrets.token_hex(12)}",  # a session belongs to one user
                )
            bad = grade(case, first, final)
            failures += bool(bad)
            end = final or first
            rows.append((case, first, end, round(time.time() - t0), bad))
            print(
                f"{'PASS' if not bad else 'FAIL'}  {case['id']}  {first.get('decision')} "
                f"${first.get('payout')} -> {end.get('outcome')}  {bad or ''}"
            )
    finally:
        for saved in touched:
            restore_claim(claims_t, pol_t, pay_t, saved)
        for u in users:
            cog.admin_delete_user(UserPoolId=pool, Username=u["name"])
        print("cleanup: seeded claims restored, demo users deleted")

    if rows:
        lines = [
            "# Demo run: five scenarios through the deployed orchestrator",
            "",
            f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC via `make demo`. Real models, real gateway and Cedar.",
            "Escalations were approved by a temporary `senior_adjuster`.",
            "",
            "| Scenario | Expected | Decision | Payout | Outcome | Paid | Seconds | Result |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for case, first, end, secs, bad in rows:
            lines.append(
                f"| {case['title']} | {case['expect']['decision']} ${case['expect']['payout']} | "
                f"{first.get('decision')} | ${first.get('payout')} | {end.get('outcome')} | "
                f"{end.get('paid_amount')} | {secs} | {'pass' if not bad else 'FAIL: ' + '; '.join(bad)} |"
            )
        RESULT.write_text("\n".join(lines) + "\n")
        print(f"wrote {RESULT}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
