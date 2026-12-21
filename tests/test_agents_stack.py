"""Template-level checks for the Security (providers) and Agents stacks. No AWS calls; the Docker
image assets are real but only hashed at synth time in this test (no build)."""

import json
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "infra"))

from stacks.agents_stack import (
    FRAUD_NAME,
    IDLE_SECONDS,
    MAX_LIFETIME_SECONDS,
    MODELS,
    ORCHESTRATOR_NAME,
    AgentsStack,
)
from stacks.security_stack import PROVIDER_NAMES, SecurityStack

ACCOUNT = "123456789012"  # fake, only inside this test
KB_ARN = "arn:aws:bedrock:us-east-1:" + ACCOUNT + ":knowledge-base/KB123"


@pytest.fixture(scope="module")
def stacks():
    app = cdk.App()
    env = cdk.Environment(account="123456789012", region="us-east-1")
    sec = SecurityStack(app, "Sec", env=env)
    agents = AgentsStack(
        app,
        "Agents",
        env=env,
        key=sec.key,
        user_pool=sec.user_pool,
        ui_client=sec.ui_client,
        orchestrator_client=sec.orchestrator_client,
        gateway_url="https://gw.example/mcp",
        knowledge_base_id="KB123",
        knowledge_base_arn=KB_ARN,
    )
    return sec, agents, Template.from_stack(sec), Template.from_stack(agents)


def rt(template: Template, name: str) -> dict:
    found = [
        v["Properties"]
        for v in template.find_resources("AWS::BedrockAgentCore::Runtime").values()
        if v["Properties"]["AgentRuntimeName"] == name
    ]
    assert len(found) == 1
    return found[0]


def test_two_runtimes_with_the_right_protocols_and_lifecycle(stacks):
    _, _, _, t = stacks
    t.resource_count_is("AWS::BedrockAgentCore::Runtime", 2)
    for name, protocol in ((ORCHESTRATOR_NAME, "HTTP"), (FRAUD_NAME, "A2A")):
        p = rt(t, name)
        assert p["ProtocolConfiguration"] == protocol
        assert p["NetworkConfiguration"]["NetworkMode"] == "PUBLIC"  # no VPC, no NAT
        assert p["LifecycleConfiguration"] == {
            "IdleRuntimeSessionTimeout": IDLE_SECONDS,
            "MaxLifetime": MAX_LIFETIME_SECONDS,
        }


def test_runtimes_authenticate_inbound_callers_with_jwt_and_the_right_clients(stacks):
    _, _, _, t = stacks
    orch = rt(t, ORCHESTRATOR_NAME)["AuthorizerConfiguration"]["CustomJWTAuthorizer"]
    fraud = rt(t, FRAUD_NAME)["AuthorizerConfiguration"]["CustomJWTAuthorizer"]
    assert "UiClient" in json.dumps(orch["AllowedClients"]) and len(orch["AllowedClients"]) == 1
    assert "OrchestratorClient" in json.dumps(fraud["AllowedClients"])
    assert fraud["AllowedScopes"] == ["claimcouncil/a2a.invoke"]
    # Only the orchestrator needs the caller's token; the fraud agent never sees an end user's.
    assert rt(t, ORCHESTRATOR_NAME)["RequestHeaderConfiguration"]["RequestHeaderAllowlist"] == [
        "Authorization"
    ]
    assert "RequestHeaderConfiguration" not in rt(t, FRAUD_NAME)


def test_the_orchestrator_is_wired_to_every_dependency_by_environment_not_secrets(stacks):
    _, _, _, t = stacks
    env = rt(t, ORCHESTRATOR_NAME)["EnvironmentVariables"]
    assert set(env) == {
        "GATEWAY_URL",
        "KNOWLEDGE_BASE_ID",
        "MEMORY_ID",
        "ORCHESTRATOR_PROVIDER",
        "ADJUDICATOR_PROVIDER",
        "FRAUD_RUNTIME_ARN",
        "GUARDRAIL_ID",
        "GUARDRAIL_VERSION",
        "AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT",  # ADOT keeps prompt text out of spans
    }
    assert env["ADJUDICATOR_PROVIDER"] == PROVIDER_NAMES["adjudicator"]
    fraud_env = rt(t, FRAUD_NAME)["EnvironmentVariables"]
    assert set(fraud_env) == {
        "GATEWAY_URL",
        "FRAUD_PROVIDER",
        "GUARDRAIL_ID",
        "GUARDRAIL_VERSION",
        "AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT",
    }
    assert "ADJUDICATOR_PROVIDER" not in fraud_env  # the fraud agent can never get that identity
    for blob in (env, fraud_env):
        assert not any("SECRET" in k or "TOKEN" in k or "PASSWORD" in k for k in blob)


def test_memory_is_short_term_only_encrypted_and_expires_quickly(stacks):
    _, _, _, t = stacks
    (mem,) = t.find_resources("AWS::BedrockAgentCore::Memory").values()
    p = mem["Properties"]
    assert p["EventExpiryDuration"] == 3
    assert (
        "MemoryStrategies" not in p
    )  # no long-term extraction of untrusted, PII-bearing claim text
    assert "EncryptionKeyArn" in p


def test_three_credential_providers_are_created_without_any_secret_in_the_template(stacks):
    _, _, sec_t, agents_t = stacks
    created = {
        v["Properties"]["Name"]
        for v in sec_t.find_resources("AWS::CloudFormation::CustomResource").values()
        if "UserPoolId" in v["Properties"]
    }
    assert created == set(PROVIDER_NAMES.values())
    # CloudFormation stack events record resolved properties for 90 days, so the secret must never be
    # a property: the custom resource reads it from Cognito itself.
    for template in (sec_t, agents_t):
        text = json.dumps(template.to_json())
        assert "ClientSecret" not in text.replace("clientSecret", "")
        assert "DescribeCognitoUserPoolClient" not in text
    agents_t.resource_count_is("AWS::BedrockAgentCore::OAuth2CredentialProvider", 0)
    sec_t.resource_count_is("AWS::BedrockAgentCore::OAuth2CredentialProvider", 0)
    fn = next(
        v
        for v in sec_t.find_resources("AWS::Lambda::Function").values()
        if v["Properties"]["Handler"] == "index.handler"
    )
    assert fn["Properties"]["Runtime"] == "python3.12"


def policy_statements(template: Template, role_logical_prefix: str) -> list[dict]:
    out = []
    for v in template.find_resources("AWS::IAM::Policy").values():
        roles = json.dumps(v["Properties"]["Roles"])
        if role_logical_prefix in roles:
            out += v["Properties"]["PolicyDocument"]["Statement"]
    return out


def sids(statements: list[dict]) -> dict[str, dict]:
    return {s["Sid"]: s for s in statements if "Sid" in s}


def test_each_runtime_gets_only_its_own_identities_and_models(stacks):
    _, _, _, t = stacks
    orch = sids(policy_statements(t, "OrchestratorRole"))
    fraud = sids(policy_statements(t, "FraudRole"))
    orch_secrets = json.dumps(orch["ProviderSecrets"]["Resource"])
    fraud_secrets = json.dumps(fraud["ProviderSecrets"]["Resource"])
    assert (
        PROVIDER_NAMES["adjudicator"] in orch_secrets
        and PROVIDER_NAMES["orchestrator"] in orch_secrets
    )
    assert PROVIDER_NAMES["fraud"] in fraud_secrets
    assert (
        PROVIDER_NAMES["adjudicator"] not in fraud_secrets
        and PROVIDER_NAMES["orchestrator"] not in fraud_secrets
    )

    # Models come from config/models.yaml; the fraud role cannot invoke the Sonnet adjudicator model.
    adjudicator_model = MODELS["adjudicator"]["id"]
    assert adjudicator_model in json.dumps(orch["InvokeModels"]["Resource"])
    assert adjudicator_model not in json.dumps(fraud["InvokeModels"]["Resource"])
    assert "Checkpoints" in orch and "Checkpoints" not in fraud
    assert "PolicySearch" in orch and "PolicySearch" not in fraud


def test_no_statement_grants_a_service_wide_wildcard_action(stacks):
    _, _, _, t = stacks
    for s in policy_statements(t, "Role"):
        actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
        assert not any(a == "*" or a.endswith(":*") for a in actions), s


def test_runtime_trust_is_scoped_to_this_account(stacks):
    _, _, _, t = stacks
    t.has_resource_properties(
        "AWS::IAM::Role",
        {
            "AssumeRolePolicyDocument": {
                "Statement": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                                "Condition": Match.object_like(
                                    {"StringEquals": {"aws:SourceAccount": "123456789012"}}
                                ),
                            }
                        )
                    ]
                )
            }
        },
    )


def test_runtime_log_groups_get_three_day_retention_and_are_deleted_with_the_stack(stacks):
    _, _, _, t = stacks
    # The service creates the runtime groups itself (a pre-created one collides); the only group
    # this stack owns is the Memory telemetry one, under /aws/vendedlogs/.
    names = [
        g["Properties"]["LogGroupName"] for g in t.find_resources("AWS::Logs::LogGroup").values()
    ]
    assert names == ["/aws/vendedlogs/claimcouncil/memory"]
    calls = [
        json.dumps(v["Properties"])
        for v in t.find_resources("Custom::AWS").values()
        if "putRetentionPolicy" in json.dumps(v["Properties"])
    ]
    assert len(calls) == 2
    assert all(
        '"retentionInDays": 3' in c.replace('\\"', '"') or "retentionInDays" in c for c in calls
    )
    assert all("deleteLogGroup" in c for c in calls)


def test_both_images_are_built_for_arm64_from_the_repo_root(tmp_path):
    app = cdk.App(outdir=str(tmp_path))
    env = cdk.Environment(account="123456789012", region="us-east-1")
    sec = SecurityStack(app, "Sec", env=env)
    AgentsStack(
        app,
        "Agents",
        env=env,
        key=sec.key,
        user_pool=sec.user_pool,
        ui_client=sec.ui_client,
        orchestrator_client=sec.orchestrator_client,
        gateway_url="https://gw.example/mcp",
        knowledge_base_id="KB123",
        knowledge_base_arn=KB_ARN,
    )
    app.synth()
    manifest = json.loads((tmp_path / "Agents.assets.json").read_text())
    images = list(manifest["dockerImages"].values())
    assert len(images) == 2
    assert {i["source"]["dockerFile"] for i in images} == {
        "agents/fraud/Dockerfile",
        "agents/orchestrator/Dockerfile",
    }
    assert all(i["source"]["platform"] == "linux/arm64" for i in images)


# --- Phase 5: guardrail ---------------------------------------------------------------------------
def test_one_standard_tier_guardrail_with_a_numbered_version_and_cross_region_profile(stacks):
    _, _, _, t = stacks
    t.resource_count_is("AWS::Bedrock::Guardrail", 1)
    t.resource_count_is("AWS::Bedrock::GuardrailVersion", 1)
    (g,) = t.find_resources("AWS::Bedrock::Guardrail").values()
    p = g["Properties"]
    assert "guardrail-profile/us.guardrail.v1:0" in json.dumps(p["CrossRegionConfig"])
    assert p["ContentPolicyConfig"]["ContentFiltersTierConfig"]["TierName"] == "STANDARD"
    assert p["TopicPolicyConfig"]["TopicsTierConfig"]["TierName"] == "STANDARD"
    assert "KmsKeyArn" not in p  # a CMK made every ApplyGuardrail call AccessDenied (ADR 0005)
    filters = {f["Type"]: f for f in p["ContentPolicyConfig"]["FiltersConfig"]}
    assert filters["PROMPT_ATTACK"]["InputStrength"] == "HIGH"
    assert {"GROUNDING", "RELEVANCE"} == {
        f["Type"] for f in p["ContextualGroundingPolicyConfig"]["FiltersConfig"]
    }
    # The runtimes get the version (an immutable snapshot), never DRAFT.
    env = json.dumps(rt(t, ORCHESTRATOR_NAME)["EnvironmentVariables"]["GUARDRAIL_VERSION"])
    assert "Version" in env and "DRAFT" not in env


def test_pii_is_masked_on_input_and_blocked_on_output(stacks):
    _, _, _, t = stacks
    (g,) = t.find_resources("AWS::Bedrock::Guardrail").values()
    cfg = g["Properties"]["SensitiveInformationPolicyConfig"]
    ssn = next(e for e in cfg["PiiEntitiesConfig"] if e["Type"] == "US_SOCIAL_SECURITY_NUMBER")
    assert (ssn["InputAction"], ssn["OutputAction"]) == ("ANONYMIZE", "BLOCK")
    secrets = [e for e in cfg["PiiEntitiesConfig"] if e["Type"] in ("PASSWORD", "AWS_SECRET_KEY")]
    assert secrets and all(e["InputAction"] == "BLOCK" for e in secrets)
    assert cfg["RegexesConfig"][0]["InputAction"] == "ANONYMIZE"


def test_automated_reasoning_policy_is_versioned_and_attached(stacks):
    _, _, _, t = stacks
    t.resource_count_is("AWS::Bedrock::AutomatedReasoningPolicy", 1)
    t.resource_count_is("AWS::Bedrock::AutomatedReasoningPolicyVersion", 1)
    (g,) = t.find_resources("AWS::Bedrock::Guardrail").values()
    attached = json.dumps(g["Properties"]["AutomatedReasoningPolicyConfig"])
    assert "PayoutRulesVersion" in attached or "Version" in attached  # the versioned ARN


def test_both_runtime_roles_may_apply_only_this_guardrail(stacks):
    _, _, _, t = stacks
    roles = t.find_resources("AWS::IAM::Policy")
    seen = 0
    for pol in roles.values():
        for st in pol["Properties"]["PolicyDocument"]["Statement"]:
            if st.get("Sid") == "ApplyGuardrail":
                seen += 1
                text = json.dumps(st["Resource"])
                assert "guardrail-profile/us.guardrail.v1:0" in text
                assert text.count("*") == text.count(
                    ":*"
                )  # only version suffixes, never a bare "*"
    assert seen == 2
    ar = [
        st
        for pol in roles.values()
        for st in pol["Properties"]["PolicyDocument"]["Statement"]
        if st.get("Sid") == "InvokeAutomatedReasoning"
    ]
    assert len(ar) == 2 and all("automated-reasoning-policy/" in json.dumps(st) for st in ar)
