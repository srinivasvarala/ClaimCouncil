import json

from mcp_servers.fraud_signals.handler import handler as fraud
from mcp_servers.policy_admin.handler import handler as policy_admin
from mcp_servers.valuation.handler import handler as valuation
from tests.mcp.conftest import ADJUSTER, ALICE, BOB, call


def test_policy_owner_and_staff_can_read_others_cannot(db):
    assert call(policy_admin, "policy-admin", "get_policy", policy_id="P-1", acting_user=ALICE)[
        "ok"
    ]
    assert call(policy_admin, "policy-admin", "get_policy", policy_id="P-1", acting_user=ADJUSTER)[
        "ok"
    ]
    assert call(policy_admin, "policy-admin", "get_policy", policy_id="P-1", acting_user=BOB)[
        "error"
    ] == ("not_found")


def test_list_endorsements(db):
    r = call(policy_admin, "policy-admin", "list_endorsements", policy_id="P-1", acting_user=ALICE)
    assert r["data"]["endorsements"] == ["HO-FL-01"]


def test_claim_history_omits_free_text(db):
    r = call(fraud, "fraud-signals", "claim_history", claimant_sub="claimant-001")
    assert r["ok"] and r["data"]["claims"][0]["claim_id"] == "C-A"
    assert "description" not in r["data"]["claims"][0]


def test_vendor_watchlist(db):
    assert call(fraud, "fraud-signals", "vendor_watchlist", vendor_id="V-9")["data"]["watchlisted"]
    assert not call(fraud, "fraud-signals", "vendor_watchlist", vendor_id="V-1")["data"][
        "watchlisted"
    ]


def url_event(path, body, method="POST"):
    return {
        "rawPath": path,
        "requestContext": {"http": {"method": method}},
        "body": json.dumps(body),
    }


def test_valuation_depreciation_rules():
    r = valuation(
        url_event("/depreciate", {"property_type": "contents", "amount": 1000, "item_age_years": 4})
    )
    assert json.loads(r["body"])["depreciated_value"] == 800
    capped = valuation(
        url_event(
            "/depreciate", {"property_type": "contents", "amount": 1000, "item_age_years": 30}
        )
    )
    assert json.loads(capped["body"])["depreciation_pct"] == 0.5
    rc = valuation(
        url_event(
            "/depreciate",
            {
                "property_type": "contents",
                "amount": 1000,
                "item_age_years": 4,
                "replacement_cost_endorsement": True,
            },
        )
    )
    assert json.loads(rc["body"])["depreciated_value"] == 1000
    dwelling = valuation(
        url_event("/depreciate", {"property_type": "dwelling", "amount": 1000, "item_age_years": 9})
    )
    assert json.loads(dwelling["body"])["depreciation_pct"] == 0


def test_valuation_rejects_bad_input_and_unknown_routes():
    bad = valuation(
        url_event("/depreciate", {"property_type": "contents", "amount": -5, "item_age_years": 1})
    )
    assert bad["statusCode"] == 400
    extra = valuation(
        url_event(
            "/estimate_repair",
            {"loss_type": "fire", "property_type": "dwelling", "claimed_amount": 10, "x": 1},
        )
    )
    assert extra["statusCode"] == 400
    assert valuation(url_event("/nope", {}))["statusCode"] == 404
    assert valuation(url_event("/depreciate", {}, method="GET"))["statusCode"] == 404


def test_estimate_repair_flags_out_of_range():
    r = valuation(
        url_event(
            "/estimate_repair",
            {"loss_type": "theft", "property_type": "contents", "claimed_amount": 900_000},
        )
    )
    assert json.loads(r["body"])["within_typical_range"] is False
