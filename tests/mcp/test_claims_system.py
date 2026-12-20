from decimal import Decimal

import pytest

from mcp_servers.claims_system.handler import handler
from tests.mcp.conftest import ADJUSTER, ALICE, BOB, TABLES, call

T = "claims-system"


def claims(db):
    return db.Table(TABLES["CLAIMS_TABLE"])


def audit_rows(db):
    return db.Table(TABLES["AUDIT_TABLE"]).scan()["Items"]


def test_claimant_reads_own_claim(db):
    r = call(handler, T, "get_claim", claim_id="C-A", acting_user=ALICE)
    assert r["ok"] and r["data"]["claim_id"] == "C-A"


def test_cross_claimant_read_is_denied_and_audited(db):
    r = call(handler, T, "get_claim", claim_id="C-B", acting_user=ALICE)
    assert not r["ok"] and r["error"] == "forbidden"
    assert any(a["outcome"] == "DENIED" and a["tool"] == "get_claim" for a in audit_rows(db))


def test_staff_can_read_any_claim(db):
    assert call(handler, T, "get_claim", claim_id="C-B", acting_user=ADJUSTER)["ok"]


def test_no_acting_user_is_denied(db):
    r = call(handler, T, "get_claim", claim_id="C-A")
    assert r["error"] == "no_acting_user"


def test_unknown_field_and_bad_id_rejected(db):
    assert call(handler, T, "get_claim", claim_id="C-A", acting_user=ALICE, admin=True)[
        "error"
    ] == ("invalid_input")
    assert call(handler, T, "get_claim", claim_id="C-A'; --", acting_user=ALICE)["error"] == (
        "invalid_input"
    )


def test_unknown_tool_fails_closed(db):
    assert call(handler, T, "drop_tables")["error"] == "unknown_tool"


def test_create_claim_for_own_policy_only(db):
    base = {
        "loss_type": "fire",
        "property_type": "dwelling",
        "loss_date": "2026-12-01",
        "claimed_amount": 2000,
        "description": "kitchen fire",
    }
    ok = call(handler, T, "create_claim", policy_id="P-1", acting_user=ALICE, **base)
    assert ok["ok"] and ok["data"]["status"] == "NEW"
    assert ok["data"]["claimant_sub"] == "claimant-001"
    assert any(a["tool"] == "create_claim" and a["outcome"] == "ALLOWED" for a in audit_rows(db))
    other = call(handler, T, "create_claim", policy_id="P-1", acting_user=BOB, **base)
    assert other["error"] == "not_found"


@pytest.mark.parametrize("status", ["PAID", "APPROVED", "DENIED", "ESCALATED"])
def test_update_claim_only_allows_neutral_statuses(db, status):
    r = call(handler, T, "update_claim", claim_id="C-N", status=status, acting_user=ADJUSTER)
    assert r["error"] == "invalid_input"


@pytest.mark.parametrize("field", ["fraud_score", "payout", "decision"])
def test_update_claim_rejects_decision_fields(db, field):
    r = call(
        handler,
        T,
        "update_claim",
        claim_id="C-N",
        status="UNDER_REVIEW",
        acting_user=ALICE,
        **{field: 0},
    )
    assert r["error"] == "invalid_input"


def test_update_claim_moves_a_new_claim(db):
    r = call(handler, T, "update_claim", claim_id="C-N", status="UNDER_REVIEW", acting_user=ALICE)
    assert r["ok"] and r["data"]["status"] == "UNDER_REVIEW"


def test_update_claim_cannot_touch_a_decided_claim(db):
    r = call(handler, T, "update_claim", claim_id="C-A", status="NEW", acting_user=ALICE)
    assert r["error"] == "conflict"  # C-A is APPROVED: only record_decision/issue_payment move it


def test_update_claim_response_hides_the_approval_record(db):
    claims(db).update_item(
        Key={"claim_id": "C-N"},
        UpdateExpression="SET approval = :a",
        ExpressionAttributeValues={":a": {"approval_id": "AP-1", "approver_sub": "sr-1"}},
    )
    r = call(handler, T, "update_claim", claim_id="C-N", status="UNDER_REVIEW", acting_user=ALICE)
    assert r["ok"] and "approval" not in r["data"]


def test_record_decision_stores_status_and_numbers_as_decimal(db):
    r = call(
        handler,
        T,
        "record_decision",
        claim_id="C-N",
        decision="PARTIAL",
        payout=1200,
        fraud_score=0.35,
        acting_user=ALICE,
    )
    assert r["ok"] and r["data"]["status"] == "APPROVED" and "approval" not in r["data"]
    item = claims(db).get_item(Key={"claim_id": "C-N"})["Item"]
    assert item["fraud_score"] == Decimal("0.35") and item["payout"] == 1200
    assert any(a["tool"] == "record_decision" and a["outcome"] == "ALLOWED" for a in audit_rows(db))


@pytest.mark.parametrize(
    ("decision", "status"), [("DENY", "DENIED"), ("ESCALATE", "ESCALATED"), ("APPROVE", "APPROVED")]
)
def test_record_decision_maps_decision_to_status(db, decision, status):
    payout = 0 if decision == "DENY" else 100
    r = call(
        handler,
        T,
        "record_decision",
        claim_id="C-N",
        decision=decision,
        payout=payout,
        fraud_score=0.1,
        acting_user=ALICE,
    )
    assert r["data"]["status"] == status


def test_record_decision_rules(db):
    args = {"claim_id": "C-N", "fraud_score": 0.1}
    assert (
        call(handler, T, "record_decision", decision="DENY", payout=50, acting_user=ALICE, **args)[
            "error"
        ]
        == "invalid_input"
    )
    assert (
        call(handler, T, "record_decision", decision="APPROVE", payout=5, acting_user=BOB, **args)[
            "error"
        ]
        == "forbidden"
    )
    assert call(handler, T, "record_decision", decision="APPROVE", payout=5, **args)["error"] == (
        "no_acting_user"
    )
    assert (
        call(
            handler,
            T,
            "record_decision",
            decision="APPROVE",
            payout=5,
            fraud_score=1.5,
            claim_id="C-N",
            acting_user=ALICE,
        )["error"]
        == "invalid_input"
    )


def test_record_decision_cannot_change_a_paid_claim(db):
    approve(db, "C-A")
    pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")
    r = call(
        handler,
        T,
        "record_decision",
        claim_id="C-A",
        decision="APPROVE",
        payout=1,
        fraud_score=0.0,
        acting_user=ADJUSTER,
    )
    assert r["error"] == "conflict"


def pay(**kw):
    return call(handler, T, "issue_payment", acting_user=kw.pop("user", ALICE), **kw)


def test_payment_under_limit_succeeds_and_marks_paid(db):
    claims(db).update_item(
        Key={"claim_id": "C-A"},
        UpdateExpression="SET payout = :p",
        ExpressionAttributeValues={":p": 4000},
    )
    r = pay(claim_id="C-A", amount=4000, fraud_score=0.0)
    assert r["ok"] and r["data"]["status"] == "PAID"
    assert claims(db).get_item(Key={"claim_id": "C-A"})["Item"]["status"] == "PAID"
    assert (
        db.Table(TABLES["PAYMENTS_TABLE"]).get_item(Key={"claim_id": "C-A"})["Item"]["amount"]
        == 4000
    )


def test_payment_over_limit_needs_approval(db):
    r = pay(claim_id="C-A", amount=9000, fraud_score=0.0)
    assert r["error"] == "approval_required"
    assert "Item" not in db.Table(TABLES["PAYMENTS_TABLE"]).get_item(Key={"claim_id": "C-A"})


def approve(db, claim_id, *, groups=("senior_adjuster",), approved_amount=9000):
    claims(db).update_item(
        Key={"claim_id": claim_id},
        UpdateExpression="SET approval = :a",
        ExpressionAttributeValues={
            ":a": {
                "approval_id": "AP-1",
                "approver_sub": "sr-1",
                "approver_groups": list(groups),
                "approved_amount": approved_amount,
            }
        },
    )


def test_payment_over_limit_with_valid_approval_succeeds(db):
    approve(db, "C-A")
    r = pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")
    assert r["ok"]
    assert (
        db.Table(TABLES["PAYMENTS_TABLE"]).get_item(Key={"claim_id": "C-A"})["Item"]["approver"]
        == "sr-1"
    )


@pytest.mark.parametrize(
    "kw",
    [
        {"groups": ("adjuster",)},  # approver is not a senior_adjuster
        {"approved_amount": 100},  # approval does not cover the amount
    ],
)
def test_weak_approvals_are_rejected(db, kw):
    approve(db, "C-A", **kw)
    assert pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")["error"] == (
        "approval_required"
    )


def test_wrong_approval_id_is_rejected(db):
    approve(db, "C-A")
    assert pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-X")["error"] == (
        "approval_required"
    )


def test_stored_fraud_score_overrides_the_callers_claim(db):
    claims(db).update_item(
        Key={"claim_id": "C-A"},
        UpdateExpression="SET fraud_score = :f, payout = :p",
        ExpressionAttributeValues={":f": Decimal("0.8"), ":p": 1000},
    )
    # The caller says 0.0; the stored 0.8 wins, so approval is needed even for 1000 USD.
    assert pay(claim_id="C-A", amount=1000, fraud_score=0.0)["error"] == "approval_required"


def test_missing_stored_fraud_score_fails_closed(db):
    claims(db).update_item(Key={"claim_id": "C-A"}, UpdateExpression="REMOVE fraud_score")
    assert pay(claim_id="C-A", amount=1000, fraud_score=0.0)["error"] == "fraud_score_missing"


def test_amount_above_decided_payout_is_rejected(db):
    assert pay(claim_id="C-A", amount=9001, fraud_score=0.0)["error"] == "amount_exceeds_decision"


def test_duplicate_payment_is_rejected(db):
    approve(db, "C-A")
    assert pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")["ok"]
    assert (
        pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")["error"] == "conflict"
    )


def test_payment_on_another_claimants_claim_is_denied(db):
    assert pay(claim_id="C-B", amount=100, fraud_score=0.0)["error"] == "forbidden"


def test_paid_claim_cannot_be_updated(db):
    approve(db, "C-A")
    pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id="AP-1")
    r = call(handler, T, "update_claim", claim_id="C-A", status="NEW", acting_user=ADJUSTER)
    assert r["error"] == "conflict"
    assert any(a["tool"] == "issue_payment" and a["outcome"] == "ALLOWED" for a in audit_rows(db))


def test_get_claim_hides_the_approval_record(db):
    approve(db, "C-A")
    assert (
        "approval" not in call(handler, T, "get_claim", claim_id="C-A", acting_user=ALICE)["data"]
    )


def test_only_an_approved_claim_can_be_paid(db):
    for status in ("NEW", "UNDER_REVIEW", "DENIED", "ESCALATED"):
        claims(db).update_item(
            Key={"claim_id": "C-A"},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": status},
        )
        assert pay(claim_id="C-A", amount=100, fraud_score=0.0)["error"] == "not_approved", status
    assert "Item" not in db.Table(TABLES["PAYMENTS_TABLE"]).get_item(Key={"claim_id": "C-A"})


def test_payment_is_atomic_when_the_claim_changes_underneath(db, monkeypatch):
    """The claim stops being APPROVED between the read and the write: neither write may land."""
    from mcp_servers.claims_system import handler as h

    real = h._claim

    def stale(claim_id):
        item = real(claim_id)
        claims(db).update_item(  # a concurrent writer moves the claim after our read
            Key={"claim_id": claim_id},
            UpdateExpression="SET #s = :s",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":s": "ESCALATED"},
        )
        return item

    monkeypatch.setattr(h, "_claim", stale)
    r = pay(claim_id="C-A", amount=100, fraud_score=0.0)
    assert r["error"] == "conflict"
    assert "Item" not in db.Table(TABLES["PAYMENTS_TABLE"]).get_item(Key={"claim_id": "C-A"})
    assert claims(db).get_item(Key={"claim_id": "C-A"})["Item"]["status"] == "ESCALATED"


def test_invalid_input_and_internal_errors_are_audited(db, monkeypatch):
    call(handler, T, "get_claim", claim_id="C-A'; --", acting_user=ALICE)
    assert any(a["outcome"] == "INVALID" for a in audit_rows(db))
    from mcp_servers.claims_system import handler as h

    monkeypatch.setattr(h, "_claim", lambda _cid: (_ for _ in ()).throw(RuntimeError("boom")))
    assert call(handler, T, "get_claim", claim_id="C-A", acting_user=ALICE)["error"] == (
        "internal_error"
    )
    assert any(a["outcome"] == "ERROR" and a["claim_id"] == "C-A" for a in audit_rows(db))


def test_limits_have_one_definition():
    from mcp_servers.claims_system import handler as h
    from mcp_servers.common import limits

    assert h.PAYMENT_LIMIT is limits.PAYMENT_LIMIT or h.PAYMENT_LIMIT == limits.PAYMENT_LIMIT
    assert h.FRAUD_LIMIT == limits.FRAUD_LIMIT


# ---- record_approval (human-in-the-loop) -----------------------------------------------------
SENIOR = {"sub": "sr-1", "groups": ["senior_adjuster"]}


def escalate(db, claim_id="C-A", payout=9000, fraud=0.2):
    claims(db).update_item(
        Key={"claim_id": claim_id},
        UpdateExpression="SET #s = :s, decision = :d, payout = :p, fraud_score = :f",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":s": "ESCALATED",
            ":d": "ESCALATE",
            ":p": payout,
            ":f": Decimal(str(fraud)),
        },
    )


def review(user=SENIOR, **kw):
    args = {"claim_id": "C-A", "approve": True, "approved_amount": 9000} | kw
    return call(handler, T, "record_approval", acting_user=user, **args)


def test_senior_approval_unlocks_payment_exactly_once(db):
    escalate(db)
    r = review()
    assert r["ok"] and r["data"]["status"] == "APPROVED"
    approval_id = r["data"]["approval_id"]
    assert approval_id.startswith("AP-")
    assert (
        claims(db).get_item(Key={"claim_id": "C-A"})["Item"]["approval"]["approver_sub"] == "sr-1"
    )
    paid = pay(claim_id="C-A", amount=9000, fraud_score=0.0, approval_id=approval_id)
    assert paid["ok"] and paid["data"]["status"] == "PAID"
    assert any(a["tool"] == "record_approval" and a["outcome"] == "ALLOWED" for a in audit_rows(db))


def test_approval_does_not_leak_through_get_claim(db):
    escalate(db)
    review()
    got = call(handler, T, "get_claim", claim_id="C-A", acting_user=ADJUSTER)["data"]
    assert "approval" not in got and "rejection" not in got


@pytest.mark.parametrize("user", [ALICE, ADJUSTER, {"sub": "x", "groups": []}])
def test_only_a_senior_adjuster_may_approve(db, user):
    escalate(db)
    assert review(user=user)["error"] == "forbidden"
    assert "approval" not in claims(db).get_item(Key={"claim_id": "C-A"})["Item"]


def test_approver_cannot_be_the_claimant(db):
    escalate(db)
    own = {"sub": "claimant-001", "groups": ["claimant", "senior_adjuster"]}  # owns C-A
    assert review(user=own)["error"] == "forbidden"


def test_approval_is_bound_to_the_exact_amount(db):
    escalate(db)
    assert review(approved_amount=9001)["error"] == "amount_mismatch"
    assert review(approved_amount=1)["error"] == "amount_mismatch"


def test_only_an_escalated_claim_can_be_reviewed(db):
    # C-A is APPROVED (fixture), so a "senior approval" cannot be attached to it.
    assert review()["error"] == "not_escalated"


def test_a_claim_is_reviewed_once(db):
    escalate(db)
    assert review()["ok"]
    assert review()["error"] == "not_escalated"  # now APPROVED, no longer ESCALATED


def test_rejection_denies_the_claim_and_blocks_payment(db):
    escalate(db)
    r = review(approve=False)
    assert r["ok"] and r["data"] == {"claim_id": "C-A", "status": "DENIED", "approval_id": None}
    assert pay(claim_id="C-A", amount=9000, fraud_score=0.0)["error"] == "not_approved"


def test_zero_payout_cannot_be_approved(db):
    escalate(db, payout=0)
    assert review(approved_amount=0)["error"] == "nothing_to_approve"
    assert review(approved_amount=0, approve=False)["ok"]


def test_high_fraud_claim_needs_the_approval_even_for_a_small_payout(db):
    escalate(db, payout=1000, fraud=0.8)
    approval_id = review(approved_amount=1000)["data"]["approval_id"]
    assert pay(claim_id="C-A", amount=1000, fraud_score=0.0)["error"] == "approval_required"
    assert pay(claim_id="C-A", amount=1000, fraud_score=0.0, approval_id=approval_id)["ok"]


def test_review_requires_a_verified_user(db):
    escalate(db)
    r = call(handler, T, "record_approval", claim_id="C-A", approve=True, approved_amount=9000)
    assert r["error"] == "no_acting_user"


def test_create_claim_computes_prior_claims_from_stored_claims_not_the_caller(db):
    base = {
        "loss_type": "fire",
        "property_type": "dwelling",
        "loss_date": "2026-12-01",
        "claimed_amount": 2000,
        "description": "kitchen fire",
    }
    # A claim reported long ago does not count; a spoofed value from the caller is rejected.
    db.Table("claimcouncil-claims").put_item(
        Item={"claim_id": "C-OLD", "claimant_sub": "claimant-001", "report_date": "2020-01-01"}
    )
    first = call(handler, T, "create_claim", policy_id="P-1", acting_user=ALICE, **base)
    n = first["data"]["prior_claims_12m"]  # the fixture already holds some recent claims
    rows = db.Table("claimcouncil-claims").scan()["Items"]
    recent = [
        c for c in rows if c.get("claimant_sub") == "claimant-001" and c["claim_id"] != "C-OLD"
    ]
    assert n == len(recent) - 1  # everything stored except the old claim and the one just created
    second = call(handler, T, "create_claim", policy_id="P-1", acting_user=ALICE, **base)
    assert second["data"]["prior_claims_12m"] == n + 1
    third = call(handler, T, "create_claim", policy_id="P-1", acting_user=ALICE, **base)
    assert third["data"]["prior_claims_12m"] == n + 2
    spoof = call(
        handler, T, "create_claim", policy_id="P-1", acting_user=ALICE, prior_claims_12m=0, **base
    )
    assert spoof["error"] == "invalid_input"
