"""claims-system tools: create_claim, get_claim, update_claim, record_decision, issue_payment.

Authorization here is the second line of defence behind Cedar: ownership and approval are checked
against stored data, which Cedar cannot see. issue_payment is the only code path that writes PAID.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from mcp_servers.common import audit, store
from mcp_servers.common.handler import ToolError, make_handler, require_user
from mcp_servers.common.limits import FRAUD_LIMIT, PAYMENT_LIMIT
from mcp_servers.common.models import (
    CreateClaimIn,
    GetClaimIn,
    IssuePaymentIn,
    RecordApprovalIn,
    RecordDecisionIn,
    UpdateClaimIn,
)

STATUS_FOR_DECISION = {
    "APPROVE": "APPROVED",
    "PARTIAL": "APPROVED",
    "DENY": "DENIED",
    "ESCALATE": "ESCALATED",
}


def _claim(claim_id: str) -> dict[str, Any]:
    item = store.table("CLAIMS_TABLE").get_item(Key={"claim_id": claim_id}).get("Item")
    if item is None:
        raise ToolError("not_found", "claim not found", claim_id=claim_id)
    return item


def _public(claim: dict[str, Any]) -> dict[str, Any]:
    """What a caller may see: never the internal approval or rejection records."""
    return store.from_ddb({k: v for k, v in claim.items() if k not in ("approval", "rejection")})


def _can_see(user, claim: dict[str, Any]) -> bool:
    return user.is_staff or claim.get("claimant_sub") == user.sub


def _prior_claims_12m(claimant_sub: str) -> int:
    """The count the fraud floor trusts is computed here from stored claims, never from the caller."""
    cutoff = (date.today() - timedelta(days=365)).isoformat()
    resp = store.table("CLAIMS_TABLE").query(
        IndexName="by_claimant",
        KeyConditionExpression=Key("claimant_sub").eq(claimant_sub),
        Limit=50,
    )
    return sum(1 for c in resp.get("Items", []) if str(c.get("report_date", "")) >= cutoff)


def create_claim(args: CreateClaimIn) -> dict[str, Any]:
    user = require_user(args)
    policy = store.table("POLICIES_TABLE").get_item(Key={"policy_id": args.policy_id}).get("Item")
    if policy is None or not (user.is_staff or policy.get("claimant_sub") == user.sub):
        # Same answer for "missing" and "not yours": do not reveal which policies exist.
        raise ToolError("not_found", "policy not found for this user")
    today = date.today()
    if args.loss_date > today:
        raise ToolError("invalid_input", "loss_date is in the future")
    claim_id = f"C-{uuid.uuid4().hex[:8].upper()}"
    item = {
        "claim_id": claim_id,
        "policy_id": args.policy_id,
        "claimant_sub": policy["claimant_sub"],
        "loss_type": args.loss_type,
        "property_type": args.property_type,
        "loss_date": args.loss_date.isoformat(),
        "report_date": today.isoformat(),
        "claimed_amount": args.claimed_amount,
        "item_age_years": args.item_age_years,
        "vendor_id": args.vendor_id,
        "prior_claims_12m": _prior_claims_12m(policy["claimant_sub"]),
        "description": args.description,
        "tags": [],
        "status": "NEW",
    }
    store.table("CLAIMS_TABLE").put_item(
        Item=item, ConditionExpression="attribute_not_exists(claim_id)"
    )
    audit.write(
        claim_id=claim_id,
        tool="create_claim",
        outcome="ALLOWED",
        actor=user.sub,
        groups=user.groups,
        detail={"policy_id": args.policy_id, "claimed_amount": args.claimed_amount},
    )
    return _public(item)


def get_claim(args: GetClaimIn) -> dict[str, Any]:
    user = require_user(args)
    claim = _claim(args.claim_id)
    if not _can_see(user, claim):
        raise ToolError("forbidden", "claim belongs to another claimant", claim_id=args.claim_id)
    return _public(claim)


def update_claim(args: UpdateClaimIn) -> dict[str, Any]:
    user = require_user(args)
    claim = _claim(args.claim_id)
    if not _can_see(user, claim):
        raise ToolError("forbidden", "claim belongs to another claimant", claim_id=args.claim_id)
    try:
        store.table("CLAIMS_TABLE").update_item(
            Key={"claim_id": args.claim_id},
            UpdateExpression="SET #s = :new",
            # Never overwrite a paid claim, and never move a decided claim back via this tool.
            ConditionExpression="attribute_exists(claim_id) AND #s IN (:n, :u)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":new": args.status, ":n": "NEW", ":u": "UNDER_REVIEW"},
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ToolError(
                "conflict",
                "claim is decided or paid; use the decision tools",
                claim_id=args.claim_id,
            ) from exc
        raise
    audit.write(
        claim_id=args.claim_id,
        tool="update_claim",
        outcome="ALLOWED",
        actor=user.sub,
        groups=user.groups,
        detail={"status": args.status},
    )
    return _public(_claim(args.claim_id))


def record_decision(args: RecordDecisionIn) -> dict[str, Any]:
    """Stores the values issue_payment later trusts. Cedar lets only the adjudicator identity
    call this tool, so the orchestrator's LLM tool loop cannot write a score or payout."""
    user = require_user(args)
    claim = _claim(args.claim_id)
    if not _can_see(user, claim):
        raise ToolError("forbidden", "claim belongs to another claimant", claim_id=args.claim_id)
    if args.decision == "DENY" and args.payout != 0:
        raise ToolError("invalid_input", "a denied claim has payout 0", claim_id=args.claim_id)
    try:
        store.table("CLAIMS_TABLE").update_item(
            Key={"claim_id": args.claim_id},
            UpdateExpression="SET #s = :st, decision = :d, payout = :p, fraud_score = :f",
            ConditionExpression="attribute_exists(claim_id) AND #s <> :paid",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=store.to_ddb(
                {
                    ":st": STATUS_FOR_DECISION[args.decision],
                    ":d": args.decision,
                    ":p": args.payout,
                    ":f": args.fraud_score,
                    ":paid": "PAID",
                }
            ),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ToolError(
                "conflict", "a paid claim cannot be changed", claim_id=args.claim_id
            ) from exc
        raise
    audit.write(
        claim_id=args.claim_id,
        tool="record_decision",
        outcome="ALLOWED",
        actor=user.sub,
        groups=user.groups,
        detail={"decision": args.decision, "payout": args.payout, "fraud_score": args.fraud_score},
    )
    return _public(_claim(args.claim_id))


def record_approval(args: RecordApprovalIn) -> dict[str, Any]:
    """Human-in-the-loop write path. Only a senior_adjuster identity (verified by the gateway
    interceptor) may call it, and only for an ESCALATED claim. The approval is bound to the claim
    and the exact decided payout, can be written once, and can never be the claimant's own."""
    user = require_user(args)
    claim = _claim(args.claim_id)
    if "senior_adjuster" not in user.groups:
        raise ToolError(
            "forbidden", "only a senior_adjuster may record an approval", claim_id=args.claim_id
        )
    if claim.get("claimant_sub") == user.sub:
        raise ToolError(
            "forbidden", "an approver may not approve their own claim", claim_id=args.claim_id
        )
    if claim.get("status") != "ESCALATED" or claim.get("decision") != "ESCALATE":
        raise ToolError(
            "not_escalated", "only an ESCALATED claim can be reviewed", claim_id=args.claim_id
        )
    payout = int(claim.get("payout", 0))
    if args.approved_amount != payout:
        raise ToolError(
            "amount_mismatch",
            "approved_amount must equal the decided payout",
            claim_id=args.claim_id,
        )
    if args.approve and payout <= 0:
        raise ToolError(
            "nothing_to_approve", "a zero payout cannot be approved", claim_id=args.claim_id
        )
    now = datetime.now(UTC).isoformat()
    approval_id = f"AP-{uuid.uuid4().hex[:10].upper()}"
    review = {
        "approval_id": approval_id,
        "approver_sub": user.sub,
        "approver_groups": list(user.groups),
        "approved_amount": args.approved_amount,
        "note": args.note,
        "reviewed_at": now,
    }
    field = "approval" if args.approve else "rejection"
    try:
        store.table("CLAIMS_TABLE").update_item(
            Key={"claim_id": args.claim_id},
            UpdateExpression=f"SET #s = :new, {field} = :r",
            # One review per claim, and only while it is still ESCALATED (not paid, not decided).
            ConditionExpression=(
                "#s = :esc AND attribute_not_exists(approval) AND attribute_not_exists(rejection)"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues=store.to_ddb(
                {
                    ":new": "APPROVED" if args.approve else "DENIED",
                    ":esc": "ESCALATED",
                    ":r": review,
                }
            ),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ToolError(
                "conflict", "claim was already reviewed", claim_id=args.claim_id
            ) from exc
        raise
    audit.write(
        claim_id=args.claim_id,
        tool="record_approval",
        outcome="ALLOWED",
        actor=user.sub,
        groups=user.groups,
        detail={
            "approve": args.approve,
            "amount": args.approved_amount,
            "approval_id": approval_id,
        },
    )
    return {
        "claim_id": args.claim_id,
        "status": "APPROVED" if args.approve else "DENIED",
        "approval_id": approval_id if args.approve else None,
    }


def _verify_approval(claim: dict[str, Any], args: IssuePaymentIn) -> None:
    approval = claim.get("approval")
    ok = (
        isinstance(approval, dict)
        and args.approval_id is not None
        and approval.get("approval_id") == args.approval_id
        and "senior_adjuster" in (approval.get("approver_groups") or [])
        and int(approval.get("approved_amount", 0)) >= args.amount
    )
    if not ok:
        raise ToolError(
            "approval_required",
            "payment needs a valid senior_adjuster approval covering this amount",
            claim_id=args.claim_id,
        )


def issue_payment(args: IssuePaymentIn) -> dict[str, Any]:
    user = require_user(args)
    claim = _claim(args.claim_id)
    if not _can_see(user, claim):
        raise ToolError("forbidden", "claim belongs to another claimant", claim_id=args.claim_id)
    if claim.get("status") == "PAID":
        raise ToolError("conflict", "claim already paid", claim_id=args.claim_id)
    if claim.get("status") != "APPROVED":
        raise ToolError(
            "not_approved", "only an APPROVED claim can be paid", claim_id=args.claim_id
        )
    # Trust the stored score, never the caller's. A missing score fails closed.
    stored = claim.get("fraud_score")
    if stored is None:
        raise ToolError(
            "fraud_score_missing",
            "no stored fraud score; run fraud review first",
            claim_id=args.claim_id,
        )
    if args.amount > int(claim.get("payout", 0)):
        raise ToolError(
            "amount_exceeds_decision", "amount exceeds the decided payout", claim_id=args.claim_id
        )
    needs_approval = args.amount > PAYMENT_LIMIT or float(stored) >= FRAUD_LIMIT
    approver = None
    if needs_approval:
        _verify_approval(claim, args)
        approver = claim["approval"].get("approver_sub")
    now = datetime.now(UTC).isoformat()
    try:
        # One transaction: the payment row and the PAID status land together or not at all, and
        # only while the claim is still APPROVED and unpaid.
        store.transact_write(
            [
                {
                    "Put": {
                        "Table": "PAYMENTS_TABLE",
                        "Item": {
                            "claim_id": args.claim_id,
                            "amount": args.amount,
                            "approver": approver or "auto",
                            "timestamp": now,
                        },
                        "ConditionExpression": "attribute_not_exists(claim_id)",
                    }
                },
                {
                    "Update": {
                        "Table": "CLAIMS_TABLE",
                        "Key": {"claim_id": args.claim_id},
                        "UpdateExpression": "SET #s = :paid, paid_amount = :a",
                        "ConditionExpression": "#s = :approved",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": {
                            ":paid": "PAID",
                            ":approved": "APPROVED",
                            ":a": args.amount,
                        },
                    }
                },
            ]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
            raise ToolError(
                "conflict", "claim already paid or no longer approved", claim_id=args.claim_id
            ) from exc
        raise
    audit.write(
        claim_id=args.claim_id,
        tool="issue_payment",
        outcome="ALLOWED",
        actor=user.sub,
        groups=user.groups,
        detail={"amount": args.amount, "approver": approver or "auto"},
    )
    return {"claim_id": args.claim_id, "status": "PAID", "amount": args.amount, "paid_at": now}


handler = make_handler(
    {
        "create_claim": (CreateClaimIn, create_claim),
        "get_claim": (GetClaimIn, get_claim),
        "update_claim": (UpdateClaimIn, update_claim),
        "record_decision": (RecordDecisionIn, record_decision),
        "record_approval": (RecordApprovalIn, record_approval),
        "issue_payment": (IssuePaymentIn, issue_payment),
    }
)
