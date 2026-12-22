"""The decision record and replay (ADR 0009): real graph, tool Lambdas (moto) and Cedar."""

import hashlib
import json

from boto3.dynamodb.conditions import Key

from agents.orchestrator.replay import diff, model_replay, rules_replay
from agents.shared.guardrail import FakeGuardrail
from evals.harness import SENIOR, Service, claimant, payment, scenario_claim, stored


def records(db, claim_id):
    table = db.Table("claimcouncil-decision-records")
    return table.query(KeyConditionExpression=Key("claim_id").eq(claim_id))["Items"]


def decide(seeded, name="burst_pipe_covered", **kw):
    claim = scenario_claim(name)
    svc = Service(claim, **kw)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    return claim, svc, out


def test_a_decision_is_stored_with_everything_it_was_made_from(seeded):
    claim, _, out = decide(seeded)
    (row,) = records(seeded, claim.claim_id)
    assert row["kind"] == "decision"
    assert row["sha256"] == hashlib.sha256(row["record"].encode()).hexdigest()
    record = json.loads(row["record"])
    assert record["decision"]["payout"] == out["payout"]
    assert record["decision"]["rationale"] and record["decision"]["citations"]
    assert record["claim"]["description"] and record["policy"]["policy_id"] == claim.policy_id
    assert set(record["outputs"]) == {"intake", "coverage", "fraud", "valuation", "proposal"}
    assert record["evidence"] and "[" in record["evidence"][0]["text"]
    assert record["versions"]["models"]["adjudicator"]
    assert "agents/orchestrator/rules.py" in record["versions"]["files"]
    assert stored(seeded, claim.claim_id)["citations"] == record["decision"]["citations"]
    assert "SENTINEL" not in row["record"]  # no token of any identity


def test_a_human_review_adds_its_own_row(seeded):
    claim, svc, out = decide(seeded, "wrong_math_limit")
    svc.call({"action": "resume", "thread_id": out["thread_id"], "approve": True}, SENIOR)
    decision, review = records(seeded, claim.claim_id)
    assert (decision["kind"], review["kind"]) == ("decision", "review")
    body = json.loads(review["record"])
    assert body["approve"] is True and body["approver_sub"] == SENIOR["sub"]


def test_a_decision_cannot_be_stored_with_another_decisions_record(seeded):
    claim, svc, _ = decide(seeded, "wrong_math_limit")
    (row,) = records(seeded, claim.claim_id)
    adj = svc.gateways[1]
    out = adj.call(
        "claims-system___record_decision",
        {
            "claim_id": claim.claim_id,
            "decision": "APPROVE",
            "payout": 5,
            "fraud_score": 0.0,
            "record_json": row["record"],
        },
    )
    assert getattr(out, "code", None) == "record_mismatch"
    assert len(records(seeded, claim.claim_id)) == 1


def test_replay_with_unchanged_rules_shows_no_difference(seeded):
    claim, svc, _ = decide(seeded)
    record = json.loads(records(seeded, claim.claim_id)[0]["record"])
    before = payment(seeded, claim.claim_id)
    assert diff(record["decision"], rules_replay(record)) == {}
    replayed = model_replay(record, svc.agents.llm, FakeGuardrail())
    assert diff(record["decision"], replayed) == {}
    assert len(records(seeded, claim.claim_id)) == 1  # a replay writes nothing
    assert payment(seeded, claim.claim_id) == before


def test_replay_reports_what_a_rule_change_would_alter(seeded, monkeypatch):
    claim, _, _ = decide(seeded)
    record = json.loads(records(seeded, claim.claim_id)[0]["record"])
    monkeypatch.setattr("agents.orchestrator.rules.PAYMENT_LIMIT", 100)
    changed = diff(record["decision"], rules_replay(record))
    assert changed["decision"] == ["APPROVE", "ESCALATE"]


def test_a_continued_claim_keeps_its_stored_citations(seeded):
    claim, _, out = decide(seeded, "wrong_math_limit")
    again = Service(claim).call(
        {"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim)
    )
    assert again["citations"] == out["citations"]
    assert "continued_from_stored_decision" in again["reasons"]
