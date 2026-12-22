"""claims-system tools: create_claim, get_claim, update_claim, record_decision, issue_payment.

Authorization here is the second line of defence behind Cedar: ownership and approval are checked
against stored data, which Cedar cannot see. issue_payment is the only code path that writes PAID.
"""

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from mcp_servers.common import audit, autonomy, store
from mcp_servers.common.handler import ToolError, make_handler, require_user
from mcp_servers.common.limits import (
    AUTO_PAY_WINDOW_DAYS,
    DUPLICATE_WINDOW_DAYS,
    FRAUD_LIMIT,
    PAYMENT_LIMIT,
)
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


INTERNAL_FIELDS = ("approval", "rejection", "filed_by", "paid_by", "paid_at")


def _claims_of(claimant_sub: str) -> list[dict[str, Any]]:
    """Every stored claim of one claimant (all pages: a partial list would under-count)."""
    query: dict[str, Any] = {
        "IndexName": "by_claimant",
        "KeyConditionExpression": Key("claimant_sub").eq(claimant_sub),
    }
    items: list[dict[str, Any]] = []
    while True:
        resp = store.table("CLAIMS_TABLE").query(**query)
        items += resp.get("Items", [])
        if "LastEvaluatedKey" not in resp:
            return items
        query["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _same_incident(claim: dict[str, Any], other: dict[str, Any]) -> bool:
    if (claim.get("policy_id"), claim.get("loss_type")) != (
        other.get("policy_id"),
        other.get("loss_type"),
    ):
        return False
    try:
        a = date.fromisoformat(str(claim["loss_date"]))
        b = date.fromisoformat(str(other["loss_date"]))
    except (KeyError, ValueError):
        return True  # cannot tell them apart: a human should
    return abs((a - b).days) <= DUPLICATE_WINDOW_DAYS


def _exposure(claim: dict[str, Any], statuses: tuple[str, ...]) -> tuple[list[str], int]:
    """(other claims that look like the same incident, money paid automatically to this claimant
    in the window). Computed from stored claims only."""
    others = [
        c for c in _claims_of(claim["claimant_sub"]) if c.get("claim_id") != claim["claim_id"]
    ]
    duplicates = sorted(
        str(c["claim_id"])
        for c in others
        if c.get("status") in statuses and _same_incident(claim, c)
    )
    cutoff = (datetime.now(UTC) - timedelta(days=AUTO_PAY_WINDOW_DAYS)).isoformat()
    recent = sum(
        int(c.get("paid_amount", 0))
        for c in others
        if c.get("paid_by") == "auto" and str(c.get("paid_at", "")) >= cutoff
    )
    return duplicates, recent


def _public(claim: dict[str, Any]) -> dict[str, Any]:
    """What a caller may see: never the internal approval or rejection records. The approval id
    alone is returned so an approved payment that failed can be retried (issue_payment re-checks
    the stored record)."""
    out = {k: v for k, v in claim.items() if k not in INTERNAL_FIELDS}
    if isinstance(claim.get("approval"), dict):
        out["approval_id"] = claim["approval"].get("approval_id")
    return store.from_ddb(out)


def _with_exposure(claim: dict[str, Any]) -> dict[str, Any]:
    duplicates, recent = _exposure(claim, ("PAID", "APPROVED", "ESCALATED"))
    level, limit = autonomy.effective(str(claim.get("loss_type", "")))
    return {
        **_public(claim),
        "duplicate_of": duplicates,
        "recent_auto_paid": recent,
        "autonomy": level,
        "auto_limit": limit,
    }


def _record_put(claim_id: str, kind: str, actor: str, body: str) -> dict[str, Any]:
    """One append-only row of the decision record (ADR 0009). `body` is stored as the exact JSON
    text its hash was taken over."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {
        "Put": {
            "Table": "RECORDS_TABLE",
            "Item": {
                "claim_id": claim_id,
                "seq": f"{now}#{uuid.uuid4().hex[:8]}",
                "kind": kind,
                "actor": actor,
                "record": body,
                "sha256": hashlib.sha256(body.encode()).hexdigest(),
            },
            "ConditionExpression": "attribute_not_exists(claim_id)",
        }
    }


def _parse_record(args: RecordDecisionIn) -> dict[str, Any]:
    """The record must describe the decision being stored, or nothing is stored."""
    try:
        record = json.loads(args.record_json)
        decision = record["decision"]
        matches = (decision["claim_id"], decision["decision"], decision["payout"]) == (
            args.claim_id,
            args.decision,
            args.payout,
        )
        cites = [str(c) for c in decision["citations"]]
        reasons = [str(r) for r in decision["reasons"]]
    except (ValueError, KeyError, TypeError) as exc:
        raise ToolError(
            "invalid_input", "record_json is not a decision record", claim_id=args.claim_id
        ) from exc
    if not matches:
        raise ToolError(
            "record_mismatch", "the record is for a different decision", claim_id=args.claim_id
        )
    return {"citations": cites, "reasons": reasons}


def _can_see(user, claim: dict[str, Any]) -> bool:
    return user.is_staff or claim.get("claimant_sub") == user.sub


def _prior_claims_12m(claimant_sub: str) -> int:
    """The count the fraud floor trusts is computed here from stored claims, never from the caller."""
    cutoff = (date.today() - timedelta(days=365)).isoformat()
    return sum(1 for c in _claims_of(claimant_sub) if str(c.get("report_date", "")) >= cutoff)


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
        "filed_by": user.sub,  # who typed it in: they may never approve it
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
    return _with_exposure(item)


def get_claim(args: GetClaimIn) -> dict[str, Any]:
    user = require_user(args)
    claim = _claim(args.claim_id)
    if not _can_see(user, claim):
        raise ToolError("forbidden", "claim belongs to another claimant", claim_id=args.claim_id)
    return _with_exposure(claim)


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
    summary = _parse_record(args)
    try:
        # One transaction: there is no stored decision without its record.
        store.transact_write(
            [
                {
                    "Update": {
                        "Table": "CLAIMS_TABLE",
                        "Key": {"claim_id": args.claim_id},
                        "UpdateExpression": (
                            "SET #s = :st, decision = :d, payout = :p, fraud_score = :f, "
                            "citations = :c, reasons = :r"
                        ),
                        "ConditionExpression": "attribute_exists(claim_id) AND #s <> :paid",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": {
                            ":st": STATUS_FOR_DECISION[args.decision],
                            ":d": args.decision,
                            ":p": args.payout,
                            ":f": args.fraud_score,
                            ":c": summary["citations"],
                            ":r": summary["reasons"],
                            ":paid": "PAID",
                        },
                    }
                },
                _record_put(args.claim_id, "decision", user.sub, args.record_json),
            ]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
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
    if claim.get("filed_by") == user.sub:
        raise ToolError(
            "forbidden", "an approver may not approve a claim they filed", claim_id=args.claim_id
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
        store.transact_write(
            [
                {
                    "Update": {
                        "Table": "CLAIMS_TABLE",
                        "Key": {"claim_id": args.claim_id},
                        "UpdateExpression": f"SET #s = :new, {field} = :r",
                        # One review per claim, and only while it is still ESCALATED.
                        "ConditionExpression": (
                            "#s = :esc AND attribute_not_exists(approval) "
                            "AND attribute_not_exists(rejection)"
                        ),
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": {
                            ":new": "APPROVED" if args.approve else "DENIED",
                            ":esc": "ESCALATED",
                            ":r": review,
                        },
                    }
                },
                _record_put(
                    args.claim_id,
                    "review",
                    user.sub,
                    json.dumps({"approve": args.approve, **review}, sort_keys=True),
                ),
            ]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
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
    level, auto_limit = autonomy.effective(str(claim.get("loss_type", "")))
    if level == "shadow":
        raise ToolError(
            "autonomy_shadow", "shadow mode: no payment is issued", claim_id=args.claim_id
        )
    needs_approval = (
        level != "auto" or args.amount > auto_limit or float(stored) >= FRAUD_LIMIT
    )  # auto_limit is never above PAYMENT_LIMIT
    approver = None
    if needs_approval:
        _verify_approval(claim, args)
        approver = claim["approval"].get("approver_sub")
    else:
        # The rules escalate these; re-checked here in case they were bypassed. Two identical claims
        # paid at the very same instant could both pass this read (ADR 0008).
        duplicates, recent = _exposure(claim, ("PAID",))
        if duplicates or recent + args.amount > PAYMENT_LIMIT:
            raise ToolError(
                "approval_required",
                "a possible duplicate or the automatic-payment limit needs a senior_adjuster",
                claim_id=args.claim_id,
            )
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
                        "UpdateExpression": (
                            "SET #s = :paid, paid_amount = :a, paid_at = :t, paid_by = :by"
                        ),
                        "ConditionExpression": "#s = :approved",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": {
                            ":paid": "PAID",
                            ":approved": "APPROVED",
                            ":a": args.amount,
                            ":t": now,
                            ":by": approver or "auto",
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
