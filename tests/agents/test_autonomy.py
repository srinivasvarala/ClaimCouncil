"""Autonomy levels and the kill switch (ADR 0010), enforced by the rules and by the payment tool."""

import pytest

from evals.harness import SENIOR, Service, claimant, payment, scenario_claim
from mcp_servers.common.limits import PAYMENT_LIMIT


def control(db, **settings):
    db.Table("claimcouncil-controls").put_item(Item={"control_id": "autonomy", **settings})


def run(name="burst_pipe_covered"):
    claim = scenario_claim(name)
    svc = Service(claim)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    return claim, svc, out


def approve(svc, out):
    return svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)


def test_with_no_setting_a_small_claim_pays_itself(seeded):
    _, _, out = run()
    assert (out["decision"], out["paid_amount"]) == ("APPROVE", 2800)


@pytest.mark.parametrize(
    ("settings", "reason"),
    [
        ({"default": "recommend"}, "autonomy_recommend"),
        ({"kill_switch": True}, "autonomy_recommend"),
        ({"by_loss_type": {"water_sudden": "recommend"}}, "autonomy_recommend"),
        ({"max_auto_payout": 1000}, "above_autonomy_limit"),
        ({"default": "sometimes"}, "autonomy_recommend"),  # unreadable: fail closed
    ],
)
def test_reduced_autonomy_sends_the_payment_to_a_human(seeded, settings, reason):
    control(seeded, **settings)
    _, svc, out = run()
    assert (out["decision"], out["payout"], out["paid_amount"]) == ("ESCALATE", 2800, None)
    assert reason in out["reasons"]
    assert approve(svc, out)["paid_amount"] == 2800


def test_another_loss_type_is_not_affected(seeded):
    control(seeded, by_loss_type={"theft": "recommend"})
    assert run()[2]["paid_amount"] == 2800


def test_shadow_mode_pays_nothing_even_when_approved(seeded):
    control(seeded, default="shadow")
    claim, svc, out = run()
    done = approve(svc, out)
    assert (done["outcome"], done["paid_amount"]) == ("PAYMENT_BLOCKED", None)
    assert payment(seeded, claim.claim_id) is None


def test_the_payment_tool_enforces_the_kill_switch_on_a_claim_already_approved(seeded):
    """Flipped after the decision: the rules already said APPROVE, the tool still refuses."""
    claim = scenario_claim("burst_pipe_covered")
    seeded.Table("claimcouncil-claims").update_item(
        Key={"claim_id": claim.claim_id},
        UpdateExpression="SET #s = :s, decision = :d, payout = :p, fraud_score = :f",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":s": "APPROVED", ":d": "APPROVE", ":p": 2800, ":f": 0},
    )
    control(seeded, kill_switch=True)
    out = Service(claim).call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert out["outcome"] == "PAYMENT_BLOCKED"
    assert payment(seeded, claim.claim_id) is None


def test_the_setting_can_never_raise_the_payment_limit(seeded):
    control(seeded, max_auto_payout=PAYMENT_LIMIT * 100)
    _, _, out = run("wrong_math_limit")
    assert out["decision"] == "ESCALATE" and out["paid_amount"] is None
