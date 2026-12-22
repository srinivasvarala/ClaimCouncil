"""Helpers shared by the live scripts (`demo`, `redteam`) and the UI/CLI (`ui/`).

Everything here talks to the REAL deployed stack through the caller's AWS credentials: stack
outputs, temporary Cognito users (random passwords, never printed), a wall-clock-capped Runtime
call, and re-pointing a seeded claim at a temporary claimant (and restoring it afterwards).
Importing this module needs a region but makes no AWS call.
"""

import json
import os
import secrets
import signal
import sys
import threading
import urllib.error
import urllib.request

import boto3

from agents.shared.a2a_client import runtime_url

_region = boto3.session.Session().region_name or os.environ.get("AWS_REGION")
if not _region:
    sys.exit("set AWS_REGION (or configure a default region for the profile)")
REGION: str = _region
cf, cog = boto3.client("cloudformation", REGION), boto3.client("cognito-idp", REGION)
ddb = boto3.resource("dynamodb", REGION)

CALL_TIMEOUT = 240  # seconds per request (a claim takes about a minute)
RUN_DEADLINE = 15 * 60  # the whole run; on expiry the finally block still cleans up
GROUPS = {"claimant": "claimant", "adjuster": "adjuster", "senior": "senior_adjuster"}


def outputs(stack: str) -> dict[str, str]:
    desc = cf.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in desc.get("Outputs", [])}


class DeadlineExceeded(BaseException):
    pass


def arm_deadline(seconds: int = RUN_DEADLINE) -> None:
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
            box.append(json.load(urllib.request.urlopen(req, timeout=CALL_TIMEOUT)))  # nosec B310 - https URL built from our own stack outputs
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


def sign_in(pool: str, client_id: str, name: str, password: str) -> str:
    """A fresh access token (they last 1 hour) for a temporary user."""
    return cog.admin_initiate_auth(
        UserPoolId=pool,
        ClientId=client_id,
        AuthFlow="ADMIN_USER_PASSWORD_AUTH",
        AuthParameters={"USERNAME": name, "PASSWORD": password},
    )["AuthenticationResult"]["AccessToken"]


def make_user(pool: str, client_id: str, label: str, group: str) -> dict:
    """A temporary user. The dict holds the password in memory only so a long session can sign in
    again; nothing here ever prints or writes it."""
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
    token = sign_in(pool, client_id, name, pw)
    sub = next(
        a["Value"]
        for a in cog.admin_get_user(UserPoolId=pool, Username=name)["UserAttributes"]
        if a["Name"] == "sub"
    )
    return {"name": name, "token": token, "sub": sub, "pw": pw}


_RESET = (
    "SET claimant_sub=:s, #st=:n "
    "REMOVE approval, rejection, paid_amount, payout, fraud_score, decision, paid_at, paid_by"
)


def assign_claim(claims_t, pol_t, pay_t, claim_id: str, claimant_sub: str) -> tuple[str, str, str]:
    """Point a seeded claim (and its policy) at a temporary claimant and reset it to NEW. Returns
    what `restore_claim` needs: (claim_id, policy_id, original claimant)."""
    claim = claims_t.get_item(Key={"claim_id": claim_id})["Item"]
    saved = (claim_id, str(claim["policy_id"]), str(claim["claimant_sub"]))
    pol_t.update_item(
        Key={"policy_id": claim["policy_id"]},
        UpdateExpression="SET claimant_sub = :s",
        ExpressionAttributeValues={":s": claimant_sub},
    )
    claims_t.update_item(
        Key={"claim_id": claim_id},
        UpdateExpression=_RESET,
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":s": claimant_sub, ":n": "NEW"},
    )
    pay_t.delete_item(Key={"claim_id": claim_id})
    return saved


def restore_claim(claims_t, pol_t, pay_t, saved: tuple[str, str, str]) -> None:
    claim_id, policy_id, original = saved
    pol_t.update_item(
        Key={"policy_id": policy_id},
        UpdateExpression="SET claimant_sub=:s",
        ExpressionAttributeValues={":s": original},
    )
    claims_t.update_item(
        Key={"claim_id": claim_id},
        UpdateExpression=_RESET,
        ExpressionAttributeNames={"#st": "status"},
        ExpressionAttributeValues={":s": original, ":n": "NEW"},
    )
    pay_t.delete_item(Key={"claim_id": claim_id})
