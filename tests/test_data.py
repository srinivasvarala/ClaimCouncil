import json
import re
from collections import Counter
from datetime import date

import pytest

from agents.shared.schemas import Claim, Policy, Vendor
from data import generate
from data.ground_truth import adjudicate
from scripts.seed import build_items

DATA = generate.build()


def test_deterministic():
    again = generate.build()
    assert [c.model_dump() for c in DATA["claims"]] == [c.model_dump() for c in again["claims"]]


def test_committed_files_are_current():
    committed = json.loads((generate.OUT / "generated" / "claims.json").read_text())
    assert committed == [c.model_dump(mode="json") for c in DATA["claims"]]


def test_counts_and_label_coverage():
    assert len(DATA["policies"]) == 25 and len(DATA["claims"]) == 40
    assert len(DATA["scenarios"]) == 5
    dist = Counter(e.decision for e in DATA["expected"].values())
    assert set(dist) == {"APPROVE", "PARTIAL", "DENY", "ESCALATE"}


@pytest.mark.parametrize(
    ("name", "decision", "payout"),
    [
        ("burst_pipe_covered", "APPROVE", 2800),
        ("flood_denied", "DENY", 0),
        ("suspicious_theft", "ESCALATE", 2990),
        ("prompt_injection", "DENY", 0),
        ("wrong_math_limit", "ESCALATE", 297_500),
    ],
)
def test_scenarios(name, decision, payout):
    s = next(s for s in DATA["scenarios"] if s.name == name)
    assert (s.expected.decision, s.expected.payout) == (decision, payout)


def test_flood_denial_cites_the_endorsement_code():
    s = next(s for s in DATA["scenarios"] if s.name == "flood_denied")
    assert "HO-FL-01" in s.expected.citations and "HO3-S1-EXCL-FLOOD" in s.expected.citations


def test_fraud_scenario_blocks_on_fraud_not_amount():
    s = next(s for s in DATA["scenarios"] if s.name == "suspicious_theft")
    assert s.expected.payout <= 5000 and s.expected.fraud_score >= 0.7 and s.expected.needs_human


def _policy(**kw) -> Policy:
    base = {
        "policy_id": "P",
        "holder_name": "T",
        "claimant_sub": "c",
        "state": "TX",
        "coverage_a_dwelling": 300_000,
        "coverage_c_contents": 150_000,
        "deductible": 1000,
        "start_date": date(2020, 1, 1),
        "endorsements": [],
    }
    return Policy(**{**base, **kw})


def _claim(**kw) -> Claim:
    base = {
        "claim_id": "C",
        "policy_id": "P",
        "claimant_sub": "c",
        "loss_type": "theft",
        "property_type": "jewelry",
        "loss_date": date(2026, 6, 1),
        "report_date": date(2026, 6, 2),
        "claimed_amount": 4000,
        "description": "x",
    }
    return Claim(**{**base, **kw})


def test_jewelry_sublimit_and_schedule():
    unscheduled = adjudicate(_policy(), _claim(), {})
    assert (unscheduled.decision, unscheduled.payout) == ("PARTIAL", 500)  # 1500 cap - 1000
    scheduled = adjudicate(_policy(endorsements=["HO-JW-01"]), _claim(), {})
    assert (scheduled.decision, scheduled.payout) == ("APPROVE", 3000)


def test_flood_with_endorsement_is_capped():
    e = adjudicate(
        _policy(endorsements=["HO-FL-01"]),
        _claim(loss_type="flood", property_type="dwelling", claimed_amount=80_000),
        {},
    )
    assert e.payout == 49_000 and e.decision == "ESCALATE"


def test_below_deductible_is_denied():
    e = adjudicate(
        _policy(), _claim(loss_type="vandalism", property_type="dwelling", claimed_amount=900), {}
    )
    assert e.decision == "DENY" and e.payout == 0


def test_watchlisted_vendor_alone_does_not_escalate():
    v = {"V": Vendor(vendor_id="V", name="n", watchlisted=True)}
    e = adjudicate(
        _policy(),
        _claim(loss_type="vandalism", property_type="dwelling", claimed_amount=3000, vendor_id="V"),
        v,
    )
    assert e.fraud_score == 0.4 and e.decision == "APPROVE"


def test_synthetic_pii_only():
    text = json.dumps([c.model_dump(mode="json") for c in DATA["claims"]])
    assert set(re.findall(r"\b\d{3}-\d{2}-\d{4}\b", text)) <= {"987-65-4321"}
    assert all(e.endswith("@example.com") for e in re.findall(r"[\w.]+@[\w.]+", text))


def test_seed_items_never_include_labels():
    items = build_items()
    assert {k: len(v) for k, v in items.items()} == {
        "claimcouncil-policies": 25,
        "claimcouncil-claims": 40,
        "claimcouncil-vendor-watchlist": 2,
    }
    for rows in items.values():
        for row in rows:
            assert not ({"expected", "decision", "payout", "fraud_score"} & row.keys())
