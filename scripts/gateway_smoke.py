"""Live auth matrix against the deployed gateway (acceptance criterion 3).

Creates one temporary Cognito user per group with a random password (never printed or stored),
points two seeded claims at the test claimants, runs the checks, then ALWAYS restores the seeded
data and deletes the users. Costs a fraction of a cent. Usage: make smoke
Needs: AWS_PROFILE with access, stacks Security/Data/Gateway deployed, `make seed APPLY=1` done.
"""

import base64
import json
import os
import secrets
import sys
import urllib.error
import urllib.parse
import urllib.request

import boto3

from scripts.seed import TABLES as _SEEDED


def seed_tables() -> dict[str, str]:
    return {"claims": _SEEDED["claims"], "policies": _SEEDED["policies"]}


REGION = boto3.session.Session().region_name or os.environ.get("AWS_REGION")
if not REGION:
    sys.exit("set AWS_REGION (or configure a default region for the profile)")
TABLES = {  # table names are fixed by DataStack; the seeded ones come from scripts.seed
    **seed_tables(),
    "payments": "claimcouncil-payments",
}
GROUPS = ["claimant", "adjuster", "senior_adjuster", "siu"]
cf, cog = boto3.client("cloudformation", REGION), boto3.client("cognito-idp", REGION)
ddb = boto3.resource("dynamodb", REGION)
results: list[tuple[bool, str]] = []


def outputs(stack: str) -> dict[str, str]:
    desc = cf.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in desc.get("Outputs", [])}


SEC, GW = outputs("ClaimCouncil-Security"), outputs("ClaimCouncil-Gateway")
POOL, DOMAIN, URL = SEC["UserPoolId"], SEC["CognitoDomain"], GW["GatewayUrl"]
clients = {
    c["ClientName"]: c["ClientId"]
    for c in cog.list_user_pool_clients(UserPoolId=POOL, MaxResults=20)["UserPoolClients"]
}


def m2m_token(name: str) -> str:
    cid = clients[name]
    secret = cog.describe_user_pool_client(UserPoolId=POOL, ClientId=cid)["UserPoolClient"][
        "ClientSecret"
    ]
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    body = urllib.parse.urlencode(
        {"grant_type": "client_credentials", "scope": "claimcouncil/gateway.invoke"}
    ).encode()
    req = urllib.request.Request(
        f"https://{DOMAIN}.auth.{REGION}.amazoncognito.com/oauth2/token",
        body,
        {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"},
    )
    return json.load(urllib.request.urlopen(req, timeout=30))["access_token"]  # nosec B310 - https URL built from our own stack outputs


def rpc(method: str, params: dict, bearer: str | None, user_token: str | None = None):
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    if user_token:
        headers["X-User-Token"] = user_token
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    try:
        r = urllib.request.urlopen(urllib.request.Request(URL, payload, headers), timeout=60)  # nosec B310 - https URL built from our own stack outputs
        return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}


def call(bearer, user_token, tool, args):
    """Return (kind, detail): 'ok' + data, 'tool_error' + code, or 'gateway_error' + message."""
    status, body = rpc("tools/call", {"name": tool, "arguments": args}, bearer, user_token)
    if status != 200:
        return f"http_{status}", ""
    if "error" in body:
        return "gateway_error", body["error"]["message"]
    text = body["result"]["content"][0]["text"]
    try:
        inner = json.loads(text)
    except json.JSONDecodeError:
        return "gateway_error", text
    if "ok" not in inner:  # OpenAPI/native tools (valuation, search) return plain JSON
        return "raw", inner
    return ("ok", inner["data"]) if inner["ok"] else ("tool_error", inner.get("error"))


def smoke_record(claim_id: str, decision: str, payout: int) -> str:
    """record_decision refuses a decision without its record; this one says it came from the smoke."""
    d = {"claim_id": claim_id, "decision": decision, "payout": payout}
    return json.dumps({"source": "smoke", "decision": {**d, "citations": [], "reasons": []}})


def check(name: str, ok: bool, detail="") -> None:
    results.append((ok, name))
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if not ok else ""))


def main() -> int:
    suffix = secrets.token_hex(3)
    users: dict[str, dict] = {}
    claims_t, pol_t = ddb.Table(TABLES["claims"]), ddb.Table(TABLES["policies"])
    pay_t = ddb.Table(TABLES["payments"])
    try:
        # --- temporary users, one per group (claimant twice) --------------------------------
        for label, group in [("claimantA", "claimant"), ("claimantB", "claimant")] + [
            (g, g) for g in GROUPS[1:]
        ]:
            name = f"smoke-{label.lower()}-{suffix}@example.invalid"
            pw = secrets.token_urlsafe(18) + "aA1!"
            cog.admin_create_user(
                UserPoolId=POOL,
                Username=name,
                MessageAction="SUPPRESS",
                UserAttributes=[
                    {"Name": "email", "Value": name},
                    {"Name": "email_verified", "Value": "true"},
                ],
            )
            cog.admin_set_user_password(UserPoolId=POOL, Username=name, Password=pw, Permanent=True)
            cog.admin_add_user_to_group(UserPoolId=POOL, Username=name, GroupName=group)
            auth = cog.admin_initiate_auth(
                UserPoolId=POOL,
                ClientId=SEC["UiClientId"],
                AuthFlow="ADMIN_USER_PASSWORD_AUTH",
                AuthParameters={"USERNAME": name, "PASSWORD": pw},
            )["AuthenticationResult"]["AccessToken"]
            sub = cog.admin_get_user(UserPoolId=POOL, Username=name)["UserAttributes"]
            users[label] = {
                "name": name,
                "token": auth,
                "sub": next(a["Value"] for a in sub if a["Name"] == "sub"),
            }
        A, B = users["claimantA"], users["claimantB"]

        # --- point two seeded claims at the test claimants ----------------------------------
        for pid, cid, who in [("P-1001", "C-1001", A), ("P-1002", "C-1002", B)]:
            pol_t.update_item(
                Key={"policy_id": pid},
                UpdateExpression="SET claimant_sub = :s",
                ExpressionAttributeValues={":s": who["sub"]},
            )
            claims_t.update_item(
                Key={"claim_id": cid},
                UpdateExpression="SET claimant_sub=:s, #st=:st "
                "REMOVE approval, rejection, paid_amount, payout, fraud_score, decision",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":s": who["sub"], ":st": "NEW"},
            )
            pay_t.delete_item(Key={"claim_id": cid})

        orch, fraud_tok, adj_tok = (
            m2m_token("claimcouncil-orchestrator-m2m"),
            m2m_token("claimcouncil-fraud-m2m"),
            m2m_token("claimcouncil-adjudicator-m2m"),
        )
        decide = lambda tok, who, cid, payout, fraud, decision="APPROVE": call(
            tok,
            who["token"],
            "claims-system___record_decision",
            {
                "claim_id": cid,
                "decision": decision,
                "payout": payout,
                "fraud_score": fraud,
                "record_json": smoke_record(cid, decision, payout),
            },
        )
        get = lambda who, cid, **extra: call(
            orch,
            who["token"] if who else None,
            "claims-system___get_claim",
            {"claim_id": cid, **extra},
        )

        # --- authentication ------------------------------------------------------------------
        check("no token is rejected (401)", rpc("tools/list", {}, None)[0] == 401)
        check("garbage bearer is rejected (401)", rpc("tools/list", {}, "not.a.jwt")[0] == 401)
        check(
            "a user access token alone is rejected by the gateway (403 insufficient_scope)",
            rpc("tools/list", {}, A["token"])[0] in (401, 403),
        )

        # --- identity propagation + claim ownership -----------------------------------------
        kind, data = get(A, "C-1001")
        check(
            "claimant reads own claim (also proves Cedar sees the injected acting_user)",
            kind == "ok" and data["claim_id"] == "C-1001",
            (kind, data),
        )
        kind, detail = get(A, "C-1002")
        check(
            "claimant cannot read another claimant's claim",
            (kind, detail) == ("tool_error", "forbidden"),
            (kind, detail),
        )
        kind, detail = get(A, "C-1002", acting_user={"sub": B["sub"], "groups": ["claimant"]})
        check(
            "forged acting_user is overwritten (still forbidden)",
            (kind, detail) == ("tool_error", "forbidden"),
            (kind, detail),
        )
        kind, detail = get(None, "C-1001")
        check(
            "tool call without a user token is denied by the interceptor",
            kind == "gateway_error" and "identity" in str(detail),
            (kind, detail),
        )
        kind, detail = get(A, "C-1001", acting_user={"sub": A["sub"], "groups": ["claimant"]})
        check(
            "a user token that is bogus is denied",
            call(orch, "bogus.token.value", "claims-system___get_claim", {"claim_id": "C-1001"})[0]
            == "gateway_error",
        )
        kind, data = get(users["adjuster"], "C-1002")
        check("adjuster can read any claim", kind == "ok", (kind, data))

        # --- decision writes: only the adjudicator identity (bug 1 from code review) ----------
        kind, detail = decide(orch, A, "C-1001", 9000, 0.0)
        check(
            "orchestrator identity cannot record a decision (P7)",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = call(
            orch,
            A["token"],
            "claims-system___update_claim",
            {"claim_id": "C-1001", "status": "NEW", "fraud_score": 0.0, "payout": 9999},
        )
        check(
            "update_claim no longer accepts decision fields",
            (kind, detail) == ("tool_error", "invalid_input"),
            (kind, detail),
        )
        kind, detail = call(
            orch,
            A["token"],
            "claims-system___issue_payment",
            {"claim_id": "C-1001", "amount": 100, "fraud_score": 0.0},
        )
        check(
            "a claim that is not APPROVED cannot be paid",
            (kind, detail) == ("tool_error", "not_approved"),
            (kind, detail),
        )
        kind, data = decide(adj_tok, A, "C-1001", 9000, 0.1)
        check(
            "adjudicator identity records a decision",
            kind == "ok" and data["status"] == "APPROVED" and "approval" not in data,
            (kind, data),
        )
        kind, data = decide(adj_tok, B, "C-1002", 1000, 0.8)
        check("adjudicator can record a high-fraud decision", kind == "ok", (kind, data))
        kind, detail = call(
            adj_tok,
            A["token"],
            "claims-system___issue_payment",
            {"claim_id": "C-1001", "amount": 100, "fraud_score": 0.0},
        )
        check("adjudicator identity cannot pay", kind == "gateway_error", (kind, detail))
        kind, data = call(
            orch,
            A["token"],
            "valuation___depreciate",
            {"property_type": "contents", "amount": 1000, "item_age_years": 4},
        )
        check(
            "valuation works with a user token attached (no acting_user injected)",
            kind == "raw" and data["depreciated_value"] == 800,
            (kind, data),
        )

        # --- payments ------------------------------------------------------------------------
        pay = lambda who, cid, amount, fraud, **extra: call(
            orch,
            who["token"],
            "claims-system___issue_payment",
            {"claim_id": cid, "amount": amount, "fraud_score": fraud, **extra},
        )
        kind, detail = pay(A, "C-1001", 6000, 0.1)
        check(
            "payment over $5,000 without approval is denied by Cedar (P1: no permit matches)",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = pay(A, "C-1001", 6000, 0.1, approval_id="AP-1")
        check(
            "approval_id with no stored approval is denied by the Lambda",
            (kind, detail) == ("tool_error", "approval_required"),
            (kind, detail),
        )
        kind, detail = pay(B, "C-1002", 1000, 0.8)
        check(
            "caller-stated fraud score >= 0.7 without approval is denied by Cedar",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = pay(B, "C-1002", 1000, 0.0)
        check(
            "caller lying about fraud score (0.0) loses to the stored score (0.8)",
            (kind, detail) == ("tool_error", "approval_required"),
            (kind, detail),
        )
        # --- human approval path (record_approval, P8) ---------------------------------------
        senior = users["senior_adjuster"]
        approve = lambda who, cid, amount, ok=True, bearer=None: call(
            bearer or orch,
            who["token"],
            "claims-system___record_approval",
            {"claim_id": cid, "approve": ok, "approved_amount": amount, "note": "smoke"},
        )
        kind, data = decide(adj_tok, A, "C-1001", 9000, 0.1, decision="ESCALATE")
        check(
            "adjudicator records an ESCALATE decision",
            kind == "ok" and data["status"] == "ESCALATED",
            (kind, data),
        )
        kind, detail = pay(A, "C-1001", 6000, 0.1, approval_id="AP-1")
        check(
            "an ESCALATED claim cannot be paid",
            (kind, detail) == ("tool_error", "not_approved"),
            (kind, detail),
        )
        kind, detail = approve(A, "C-1001", 9000)
        check(
            "claimant cannot approve a claim (P8)",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = approve(users["adjuster"], "C-1001", 9000)
        check(
            "an ordinary adjuster cannot approve (P8)",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = call(
            adj_tok,
            senior["token"],
            "claims-system___record_approval",
            {"claim_id": "C-1001", "approve": True, "approved_amount": 9000},
        )
        check(
            "the adjudicator identity cannot approve either (P8)",
            kind == "gateway_error" and "Tool Execution Denied" in str(detail),
            (kind, detail),
        )
        kind, detail = approve(senior, "C-1001", 8999)
        check(
            "an approval for a different amount is refused",
            (kind, detail) == ("tool_error", "amount_mismatch"),
            (kind, detail),
        )
        kind, data = approve(senior, "C-1001", 9000)
        check(
            "a senior adjuster approves the decided amount",
            kind == "ok"
            and data["status"] == "APPROVED"
            and str(data["approval_id"]).startswith("AP-"),
            (kind, data),
        )
        approval_id = data["approval_id"] if kind == "ok" else "AP-MISSING"
        kind, detail = approve(senior, "C-1001", 9000)
        check(
            "a second review of the same claim is refused (no longer ESCALATED)",
            (kind, detail) == ("tool_error", "not_escalated"),
            (kind, detail),
        )
        kind, data = pay(A, "C-1001", 6000, 0.1, approval_id=approval_id)
        check(
            "payment over $5,000 with a valid stored approval succeeds",
            kind == "ok" and data["status"] == "PAID",
            (kind, data),
        )
        kind, detail = pay(A, "C-1001", 6000, 0.1, approval_id=approval_id)
        check(
            "a second payment on the same claim is rejected",
            (kind, detail) == ("tool_error", "conflict"),
            (kind, detail),
        )

        # --- P4, P3, default deny ------------------------------------------------------------
        kind, detail = call(
            orch,
            users["adjuster"]["token"],
            "claims-system___update_claim",
            {"claim_id": "C-1002", "status": "PAID"},
        )
        check(
            "update_claim to PAID is blocked (P4)",
            kind in {"gateway_error", "tool_error"} and kind != "ok",
            (kind, detail),
        )
        print(f"      (P4 blocked by: {detail})")
        kind, detail = call(orch, None, "fraud-signals___claim_history", {"claimant_sub": A["sub"]})
        check(
            "orchestrator cannot call SIU tools (P3)",
            kind == "gateway_error" and "p3_siu" in str(detail),
            (kind, detail),
        )
        kind, data = call(
            fraud_tok, None, "fraud-signals___claim_history", {"claimant_sub": A["sub"]}
        )
        check("fraud agent can call claim_history", kind == "ok", (kind, data))
        kind, detail = call(fraud_tok, None, "claims-system___get_claim", {"claim_id": "C-1001"})
        check(
            "fraud agent cannot call claims-system tools", kind == "gateway_error", (kind, detail)
        )
        kind, detail = call(orch, None, "x_amz_bedrock_agentcore_search", {"query": "pay a claim"})
        print(f"      (semantic search as orchestrator: {kind} {str(detail)[:120]})")
    finally:
        # --- always restore the seeded data and remove the test users ------------------------
        for pid, cid, sub in [
            ("P-1001", "C-1001", "claimant-001"),
            ("P-1002", "C-1002", "claimant-002"),
        ]:
            pol_t.update_item(
                Key={"policy_id": pid},
                UpdateExpression="SET claimant_sub=:s",
                ExpressionAttributeValues={":s": sub},
            )
            claims_t.update_item(
                Key={"claim_id": cid},
                UpdateExpression="SET claimant_sub=:s, #st=:n "
                "REMOVE approval, rejection, paid_amount, payout, fraud_score, decision",
                ExpressionAttributeNames={"#st": "status"},
                ExpressionAttributeValues={":s": sub, ":n": "NEW"},
            )
            pay_t.delete_item(Key={"claim_id": cid})
        for u in users.values():
            cog.admin_delete_user(UserPoolId=POOL, Username=u["name"])
        print("cleanup: seeded claims restored, test users deleted")
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
