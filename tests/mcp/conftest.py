"""moto-backed DynamoDB fixtures for tool tests (no AWS calls)."""

import json
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from mcp_servers.common import store

TABLES = {
    "CLAIMS_TABLE": "claimcouncil-claims",
    "POLICIES_TABLE": "claimcouncil-policies",
    "PAYMENTS_TABLE": "claimcouncil-payments",
    "AUDIT_TABLE": "claimcouncil-audit-log",
    "WATCHLIST_TABLE": "claimcouncil-vendor-watchlist",
    "RECORDS_TABLE": "claimcouncil-decision-records",
    "CONTROLS_TABLE": "claimcouncil-controls",
}
ALICE = {"sub": "claimant-001", "groups": ["claimant"]}
BOB = {"sub": "claimant-002", "groups": ["claimant"]}
ADJUSTER = {"sub": "adj-1", "groups": ["adjuster"]}


def ctx(target: str, tool: str) -> SimpleNamespace:
    name = f"{target}___{tool}"
    return SimpleNamespace(
        client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": name})
    )


def record_for(claim_id: str, decision: str, payout: int, **_: object) -> str:
    """The smallest record_json record_decision accepts for this decision."""
    d = {"claim_id": claim_id, "decision": decision, "payout": payout}
    return json.dumps({"decision": {**d, "citations": ["HO3-S1-FIRE"], "reasons": []}})


def call(handler, target: str, tool: str, **args):
    if tool == "record_decision":
        args.setdefault("record_json", record_for(**args))
    return handler(args, ctx(target, tool))


@pytest.fixture
def db(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
        for env, name in TABLES.items():
            monkeypatch.setenv(env, name)
        store.reset()
        ddb = boto3.resource("dynamodb")

        def make(name, pk, sk=None, gsi=False):
            keys = [{"AttributeName": pk, "KeyType": "HASH"}]
            attrs = [{"AttributeName": pk, "AttributeType": "S"}]
            if sk:
                keys.append({"AttributeName": sk, "KeyType": "RANGE"})
                attrs.append({"AttributeName": sk, "AttributeType": "S"})
            kwargs = {}
            if gsi:
                attrs.append({"AttributeName": "claimant_sub", "AttributeType": "S"})
                kwargs["GlobalSecondaryIndexes"] = [
                    {
                        "IndexName": "by_claimant",
                        "KeySchema": [
                            {"AttributeName": "claimant_sub", "KeyType": "HASH"},
                            {"AttributeName": "claim_id", "KeyType": "RANGE"},
                        ],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                ]
            ddb.create_table(
                TableName=name,
                KeySchema=keys,
                AttributeDefinitions=attrs,
                BillingMode="PAY_PER_REQUEST",
                **kwargs,
            )

        make(TABLES["CLAIMS_TABLE"], "claim_id", gsi=True)
        make(TABLES["POLICIES_TABLE"], "policy_id")
        make(TABLES["PAYMENTS_TABLE"], "claim_id")
        make(TABLES["AUDIT_TABLE"], "claim_id", "ts_seq")
        make(TABLES["WATCHLIST_TABLE"], "vendor_id")
        make(TABLES["RECORDS_TABLE"], "claim_id", "seq")
        make(TABLES["CONTROLS_TABLE"], "control_id")

        ddb.Table(TABLES["POLICIES_TABLE"]).put_item(
            Item={
                "policy_id": "P-1",
                "claimant_sub": "claimant-001",
                "state": "TX",
                "endorsements": ["HO-FL-01"],
                "deductible": 1000,
            }
        )
        for cid, sub in (("C-A", "claimant-001"), ("C-B", "claimant-002")):
            ddb.Table(TABLES["CLAIMS_TABLE"]).put_item(
                Item={
                    "claim_id": cid,
                    "claimant_sub": sub,
                    "status": "APPROVED",
                    "payout": 9000,
                    "fraud_score": 0,
                    "loss_type": "fire",
                    "claimed_amount": 9000,
                    "report_date": "2026-11-01",
                    "description": "synthetic",
                }
            )
        ddb.Table(TABLES["CLAIMS_TABLE"]).put_item(
            Item={
                "claim_id": "C-N",
                "claimant_sub": "claimant-001",
                "status": "NEW",
                "loss_type": "fire",
                "claimed_amount": 500,
                "report_date": "2026-12-01",
                "description": "synthetic",
            }
        )
        ddb.Table(TABLES["WATCHLIST_TABLE"]).put_item(
            Item={"vendor_id": "V-9", "watchlisted": True, "reason": "synthetic"}
        )
        yield ddb
        store.reset()
