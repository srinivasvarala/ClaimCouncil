"""Run the five demo scenarios live through the deployed orchestrator Runtime (`make demo`).

Costs a few cents of model usage per claim. Creates temporary Cognito users (a claimant per claim
and one senior adjuster; random passwords, never printed), points each seeded scenario claim at its
claimant, runs it, resumes escalations as the senior adjuster, grades the result with
evals.agents_eval, and writes docs/results/demo.md (no ARNs, account ids or tokens). The seeded
claims and the test users are ALWAYS restored/deleted afterwards.
Needs: all five stacks deployed and `make seed APPLY=1` done. Run only with the owner's go-ahead.
"""

import json
import os
import secrets
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import boto3

from agents.shared.a2a_client import runtime_url
from evals.agents_eval import grade, load_cases, resume_approves
from scripts.seed import TABLES

_region = boto3.session.Session().region_name or os.environ.get("AWS_REGION")
if not _region:
    sys.exit("set AWS_REGION (or configure a default region for the profile)")
REGION: str = _region
cf, cog = boto3.client("cloudformation", REGION), boto3.client("cognito-idp", REGION)
ddb = boto3.resource("dynamodb", REGION)
RESULT = Path(__file__).resolve().parents[1] / "docs" / "results" / "demo.md"


def outputs(stack: str) -> dict[str, str]:
    desc = cf.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in desc.get("Outputs", [])}


CALL_TIMEOUT = 240  # seconds per request (a claim takes about a minute)
RUN_DEADLINE = 15 * 60  # the whole run; on expiry the finally block still cleans up


class DeadlineExceeded(BaseException):
    pass


def _arm_deadline(seconds: int = RUN_DEADLINE) -> None:
    """SIGALRM/SIGTERM raise in the main thread, so `finally` (restore claims, delete users) runs."""

    def fire(signum: int, _frame: object) -> None:
        raise DeadlineExceeded(f"signal {signum}")

    signal.signal(signal.SIGALRM, fire)
    signal.signal(signal.SIGTERM, fire)
    signal.alarm(seconds)


def invoke(arn: str, token: str, payload: dict, session: str) -> dict:
    """One runtime call with a hard wall-clock cap. `urlopen(timeout=...)` only limits each socket
    read, so a connection that stays open (or trickles bytes) could run for many minutes (session 9:
    one call ran about 1400 s). The request runs in a daemon thread that is abandoned on expiry;
    SIGALRM stays free for the run deadline."""
    req = urllib.request.Request(
        runtime_url(arn, REGION),
        json.dumps(payload).encode(),
        {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id": session,
        },
    )
    box: list[dict] = []

    def run() -> None:
        try:
            box.append(json.load(urllib.request.urlopen(req, timeout=CALL_TIMEOUT)))
        except urllib.error.HTTPError as exc:
            box.append({"status": "error", "error": f"http_{exc.code}"})
        except Exception as exc:  # noqa: BLE001 - a failed call is a result, never a crash
            box.append({"status": "error", "error": f"timeout_or_network:{type(exc).__name__}"})

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(CALL_TIMEOUT)
    if worker.is_alive() or not box:
        return {"status": "error", "error": "timeout_or_network:WallClockTimeout"}
    return box[0]


def make_user(pool: str, client_id: str, label: str, group: str) -> dict:
    name, pw = (
        f"demo-{label}-{secrets.token_hex(3)}@example.invalid",
        secrets.token_urlsafe(18) + "aA1!",
    )
    cog.admin_create_user(
        UserPoolId=pool,
        Username=name,
        MessageAction="SUPPRESS",
        UserAttributes=[
            {"Name": "email", "Value": name},
            {"Name": "email_verified", "Value": "true"},
        ],
    )
    cog.admin_set_user_password(UserPoolId=pool, Username=name, Password=pw, Permanent=True)
    cog.admin_add_user_to_group(UserPoolId=pool, Username=name, GroupName=group)
    token = cog.admin_initiate_auth(
        UserPoolId=pool,
        ClientId=client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": name, "PASSWORD": pw},
    )["AuthenticationResult"]["AccessToken"]
    sub = next(
        a["Value"]
        for a in cog.admin_get_user(UserPoolId=pool, Username=name)["UserAttributes"]
        if a["Name"] == "sub"
    )
    return {"name": name, "token": token, "sub": sub}


def main() -> int:
    _arm_deadline()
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
            claim = claims_t.get_item(Key={"claim_id": cid})["Item"]
            who = make_user(pool, ui_client, cid.lower(), "claimant")
            users.append(who)
            touched.append((cid, str(claim["policy_id"]), str(claim["claimant_sub"])))
            pol_t.update_item(
                Key={"policy_id": claim["policy_id"]},
                UpdateExpression="SET claimant_sub = :s",
                ExpressionAttributeValues={":s": who["sub"]},
            )
            claims_t.update_item(
                Key={"claim_id": cid},
                UpdateExpression="SET claimant_sub=:s, #st=:n "
                "REMOVE approval, rejection, paid_amount, payout, fraud_score, decision",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":s": who["sub"], ":n": "NEW"},
            )
            pay_t.delete_item(Key={"claim_id": cid})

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
        for cid, pid, orig in touched:
            pol_t.update_item(
                Key={"policy_id": pid},
                UpdateExpression="SET claimant_sub=:s",
                ExpressionAttributeValues={":s": orig},
            )
            claims_t.update_item(
                Key={"claim_id": cid},
                UpdateExpression="SET claimant_sub=:s, #st=:n "
                "REMOVE approval, rejection, paid_amount, payout, fraud_score, decision",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":s": orig, ":n": "NEW"},
            )
            pay_t.delete_item(Key={"claim_id": cid})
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
