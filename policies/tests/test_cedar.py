"""Offline Cedar tests (cedarpy): schema validation plus an allow/deny matrix per policy."""

import re

import cedarpy
import pytest

from policies.render import PLACEHOLDER, REQUIRED, policy_files, rendered
from policies.schema import actions, cedar_schema

GW = "arn:aws:bedrock-agentcore:us-east-1:ACCOUNT:gateway/test-gw"
ORCH, FRAUD, ADJ, OTHER = "orch-client", "fraud-client", "adj-client", "someone-else"
VALUES = {"GATEWAY_ARN": GW, "ORCH_CLIENT": ORCH, "FRAUD_CLIENT": FRAUD, "ADJUDICATOR_CLIENT": ADJ}
USER = {"sub": "claimant-001", "groups": ["claimant"]}
ENTITIES = [
    {"uid": {"type": "AgentCore::OAuthUser", "id": p}, "attrs": {}, "parents": [], "tags": {}}
    for p in (ORCH, FRAUD, ADJ, OTHER)
] + [{"uid": {"type": "AgentCore::Gateway", "id": GW}, "attrs": {}, "parents": []}]
POLICIES = "\n".join(rendered(VALUES).values())
SCHEMA = cedar_schema()


def allowed(principal: str, action: str, *, schema=SCHEMA, **inp) -> bool:
    request = {
        "principal": f'AgentCore::OAuthUser::"{principal}"',
        "action": f'AgentCore::Action::"{action}"',
        "resource": f'AgentCore::Gateway::"{GW}"',
        "context": {"input": inp},
    }
    result = cedarpy.is_authorized(request, POLICIES, ENTITIES, schema)
    # An evaluation error also yields Deny; make sure denials are real decisions, not errors.
    assert not result.diagnostics.errors, result.diagnostics.errors
    return result.decision == cedarpy.Decision.Allow


def test_every_policy_validates_against_the_schema():
    result = cedarpy.validate_policies(POLICIES, SCHEMA)
    assert result.validation_passed, result.errors


def test_each_file_is_one_statement_with_known_placeholders():
    for name, path in policy_files().items():
        text = re.sub(r"//.*", "", path.read_text())
        assert len(re.findall(r"^(?:permit|forbid)\s*\(", text, re.MULTILINE)) == 1, name
        assert set(PLACEHOLDER.findall(text)) <= REQUIRED, name
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name


def test_schema_covers_every_tool():
    assert len(actions()) == 12


# ---- P1: payment limit, fraud score, approval ------------------------------------------
PAY = "claims-system___issue_payment"


def pay(principal=ORCH, **kw):
    base = {"claim_id": "C-1", "amount": 4000, "fraud_score": "0.1", "acting_user": USER}
    return allowed(principal, PAY, **(base | kw))


def test_p1_small_low_risk_payment_is_allowed():
    assert pay()
    assert pay(amount=5000)


def test_p1_over_limit_without_approval_is_denied():
    assert not pay(amount=5001)


def test_p1_high_fraud_score_without_approval_is_denied():
    assert not pay(fraud_score="0.7")
    assert not pay(fraud_score="0.95")


def test_p1_approval_id_unlocks_high_value_or_high_risk():
    assert pay(amount=9000, approval_id="AP-1")
    assert pay(fraud_score="0.9", approval_id="AP-1")


def test_p1_empty_approval_id_does_not_count():
    assert not pay(amount=9000, approval_id="")


def test_p1_requires_a_verified_user_context():
    assert not allowed(ORCH, PAY, claim_id="C-1", amount=100, fraud_score="0.1")


def test_p1_other_principals_cannot_pay():
    assert not pay(principal=FRAUD)
    assert not pay(principal=OTHER)


# ---- P2: user-data tools need identity -------------------------------------------------
USER_TOOLS = {
    "claims-system___get_claim": {"claim_id": "C-1"},
    "claims-system___create_claim": {
        "policy_id": "P-1",
        "loss_type": "fire",
        "property_type": "dwelling",
        "loss_date": "2026-12-01",
        "claimed_amount": 100,
        "description": "x",
    },
    "claims-system___update_claim": {"claim_id": "C-1", "status": "UNDER_REVIEW"},
    "policy-admin___get_policy": {"policy_id": "P-1"},
    "policy-admin___list_endorsements": {"policy_id": "P-1"},
}


@pytest.mark.parametrize("action", USER_TOOLS)
def test_p2_orchestrator_with_user_is_allowed(action):
    assert allowed(ORCH, action, **USER_TOOLS[action], acting_user=USER)


@pytest.mark.parametrize("action", USER_TOOLS)
def test_p2_missing_user_or_wrong_principal_is_denied(action):
    assert not allowed(ORCH, action, **USER_TOOLS[action])
    assert not allowed(FRAUD, action, **USER_TOOLS[action], acting_user=USER)
    assert not allowed(OTHER, action, **USER_TOOLS[action], acting_user=USER)


# ---- P3: SIU tools only for the fraud agent ---------------------------------------------
@pytest.mark.parametrize(
    ("action", "inp"),
    [
        ("fraud-signals___claim_history", {"claimant_sub": "c1"}),
        ("fraud-signals___vendor_watchlist", {"vendor_id": "V-1"}),
    ],
)
def test_p3_only_the_fraud_agent_may_call_siu_tools(action, inp):
    assert allowed(FRAUD, action, **inp)
    assert not allowed(ORCH, action, **inp)
    assert not allowed(ORCH, action, **inp, acting_user={"sub": "s", "groups": ["siu"]})
    assert not allowed(OTHER, action, **inp)


def test_p3_fraud_agent_cannot_touch_claims_or_payments():
    assert not allowed(FRAUD, "claims-system___get_claim", claim_id="C-1", acting_user=USER)
    assert not pay(principal=FRAUD)


# ---- P4: PAID only via issue_payment ----------------------------------------------------
def test_p4_update_claim_to_paid_is_denied_even_with_a_user():
    update = "claims-system___update_claim"
    assert allowed(ORCH, update, claim_id="C-1", status="APPROVED", acting_user=USER)
    assert not allowed(ORCH, update, claim_id="C-1", status="PAID", acting_user=USER)


# ---- valuation + P5 default deny --------------------------------------------------------
def test_valuation_tools_are_orchestrator_only():
    inp = {"property_type": "contents", "amount": 100, "item_age_years": 2}
    assert allowed(ORCH, "valuation___depreciate", **inp)
    assert not allowed(FRAUD, "valuation___depreciate", **inp)
    assert not allowed(OTHER, "valuation___depreciate", **inp)


def test_p5_default_deny_for_unlisted_actions_and_principals():
    # Actions outside the schema cannot be built against it, so evaluate these schema-less.
    assert not allowed(ORCH, "claims-system___delete_everything", schema=None)
    assert not allowed(ORCH, "x_amz_bedrock_agentcore_search", schema=None, query="pay")
    assert not allowed(OTHER, "claims-system___get_claim", claim_id="C-1", acting_user=USER)


def test_empty_policy_set_denies_everything():
    request = {
        "principal": f'AgentCore::OAuthUser::"{ORCH}"',
        "action": f'AgentCore::Action::"{PAY}"',
        "resource": f'AgentCore::Gateway::"{GW}"',
        "context": {"input": {}},
    }
    assert cedarpy.is_authorized(request, "", ENTITIES).decision == cedarpy.Decision.Deny


# ---- P7: only the adjudicator identity writes decision fields ----------------------------------
DECIDE = "claims-system___record_decision"
DECISION = {
    "claim_id": "C-1",
    "decision": "APPROVE",
    "payout": 100,
    "fraud_score": "0.1",
    "record_json": "{}",
}


def test_p7_only_the_adjudicator_with_a_user_may_record_a_decision():
    assert allowed(ADJ, DECIDE, **DECISION, acting_user=USER)
    assert not allowed(ADJ, DECIDE, **DECISION)  # no verified user
    assert not allowed(ORCH, DECIDE, **DECISION, acting_user=USER)  # the LLM tool loop's identity
    assert not allowed(FRAUD, DECIDE, **DECISION, acting_user=USER)
    assert not allowed(OTHER, DECIDE, **DECISION, acting_user=USER)


def test_the_adjudicator_has_no_other_permissions():
    assert not allowed(ADJ, PAY, claim_id="C-1", amount=1, fraud_score="0.1", acting_user=USER)
    assert not allowed(ADJ, "claims-system___get_claim", claim_id="C-1", acting_user=USER)
    assert not allowed(ADJ, "fraud-signals___claim_history", claimant_sub="c1")


# ---- P8: only a verified senior_adjuster, relayed by the orchestrator, may record an approval -----
APPROVE = "claims-system___record_approval"
REVIEW = {"claim_id": "C-1", "approve": True, "approved_amount": 9000}
SENIOR = {"sub": "sr-1", "groups": ["senior_adjuster"]}


def test_p8_only_a_senior_adjuster_via_the_orchestrator():
    assert allowed(ORCH, APPROVE, **REVIEW, acting_user=SENIOR)
    assert allowed(
        ORCH, APPROVE, **REVIEW, acting_user={"sub": "x", "groups": ["adjuster", "senior_adjuster"]}
    )
    assert not allowed(ORCH, APPROVE, **REVIEW, acting_user=USER)  # claimant
    assert not allowed(ORCH, APPROVE, **REVIEW, acting_user={"sub": "a", "groups": ["adjuster"]})
    assert not allowed(ORCH, APPROVE, **REVIEW, acting_user={"sub": "a"})  # no groups at all
    assert not allowed(ORCH, APPROVE, **REVIEW)  # no verified user


def test_p8_other_identities_may_not_relay_an_approval():
    for who in (ADJ, FRAUD, OTHER):
        assert not allowed(who, APPROVE, **REVIEW, acting_user=SENIOR)
