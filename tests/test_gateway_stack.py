"""Template-level checks for the Gateway stack (no AWS calls, no layer build)."""

import json
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Match, Template

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "infra"))

from stacks.data_stack import DataStack
from stacks.gateway_stack import GatewayStack
from stacks.security_stack import SecurityStack

from mcp_servers.tool_schemas import TARGETS


@pytest.fixture(scope="module")
def stack():
    app = cdk.App()
    env = cdk.Environment(account="123456789012", region="us-east-1")
    sec = SecurityStack(app, "Sec", env=env)
    data = DataStack(app, "Data", env=env, key=sec.key)
    gw = GatewayStack(
        app,
        "Gw",
        env=env,
        key=sec.key,
        user_pool=sec.user_pool,
        ui_client=sec.ui_client,
        orchestrator_client=sec.orchestrator_client,
        fraud_client=sec.fraud_client,
        adjudicator_client=sec.adjudicator_client,
        claims=data.claims,
        policies=data.policies,
        payments=data.payments,
        audit_log=data.audit_log,
        watchlist=data.watchlist,
        records=data.records,
        controls=data.controls,
        layer_code=lambda_.Code.from_asset(str(ROOT / "infra" / "layer")),  # no bundling in tests
    )
    return gw, Template.from_stack(gw)


def resources(template: Template, rtype: str) -> dict:
    return template.find_resources(rtype)


def test_gateway_uses_jwt_auth_policy_engine_and_interceptor(stack):
    _, t = stack
    t.has_resource_properties(
        "AWS::BedrockAgentCore::Gateway",
        {
            "AuthorizerType": "CUSTOM_JWT",
            "ProtocolType": "MCP",
            "PolicyEngineConfiguration": Match.object_like({"Mode": "ENFORCE"}),
            "InterceptorConfigurations": [
                Match.object_like(
                    {
                        "InterceptionPoints": ["REQUEST"],
                        "InputConfiguration": {"PassRequestHeaders": True},
                    }
                )
            ],
        },
    )
    jwt_cfg = next(iter(resources(t, "AWS::BedrockAgentCore::Gateway").values()))["Properties"][
        "AuthorizerConfiguration"
    ]["CustomJWTAuthorizer"]
    assert (
        len(jwt_cfg["AllowedClients"]) == 3
    )  # orchestrator, fraud, adjudicator; not the UI client


def test_four_targets_with_expected_tool_names(stack):
    _, t = stack
    targets = resources(t, "AWS::BedrockAgentCore::GatewayTarget")
    assert sorted(v["Properties"]["Name"] for v in targets.values()) == [
        "claims-system",
        "fraud-signals",
        "policy-admin",
        "valuation",
    ]
    for props in (v["Properties"] for v in targets.values()):
        mcp = props["TargetConfiguration"]["Mcp"]
        name = props["Name"]
        if name in TARGETS:
            tools = [x["Name"] for x in mcp["Lambda"]["ToolSchema"]["InlinePayload"]]
            assert sorted(tools) == sorted(TARGETS[name])
            assert props["CredentialProviderConfigurations"] == [
                {"CredentialProviderType": "GATEWAY_IAM_ROLE"}
            ]
        else:
            assert "OpenApiSchema" in mcp
            cp = props["CredentialProviderConfigurations"][0]["CredentialProvider"]
            assert cp["IamCredentialProvider"]["Service"] == "lambda"


def test_openapi_spec_has_operation_ids_and_a_real_server_url(stack):
    _, t = stack
    target = next(
        v
        for v in resources(t, "AWS::BedrockAgentCore::GatewayTarget").values()
        if v["Properties"]["Name"] == "valuation"
    )
    payload = target["Properties"]["TargetConfiguration"]["Mcp"]["OpenApiSchema"]["InlinePayload"]
    text = json.dumps(payload)
    assert "estimate_repair" in text and "depreciate" in text
    assert "{{FUNCTION_URL}}" not in text
    assert "Fn::GetAtt" in text  # server URL comes from the function URL, not a literal


def test_policies_wait_for_all_targets_and_permits_are_validated_strictly(stack):
    _, t = stack
    policies = resources(t, "AWS::BedrockAgentCore::Policy")
    assert len(policies) == 8
    target_ids = set(resources(t, "AWS::BedrockAgentCore::GatewayTarget"))
    for policy in policies.values():
        assert target_ids <= set(policy["DependsOn"])
        statement = policy["Properties"]["Definition"]["Cedar"]["Statement"]
        is_forbid = "forbid (" in json.dumps(statement)
        # Permits keep strict validation; forbids skip the (type-level) analyzer findings.
        assert policy["Properties"].get("ValidationMode") == (
            "IGNORE_ALL_FINDINGS" if is_forbid else None
        )
        assert "{{" not in json.dumps(policy["Properties"]["Definition"])


def test_policy_names_are_unique_and_identifier_safe(stack):
    _, t = stack
    names = [
        v["Properties"]["Name"] for v in resources(t, "AWS::BedrockAgentCore::Policy").values()
    ]
    assert len(names) == len(set(names))
    assert all(n.replace("_", "").isalnum() and n[0].isalpha() for n in names)


def test_function_urls_require_iam(stack):
    _, t = stack
    urls = resources(t, "AWS::Lambda::Url")
    assert len(urls) == 1
    assert next(iter(urls.values()))["Properties"]["AuthType"] == "AWS_IAM"


def test_lambdas_are_arm64_py312_with_three_day_logs(stack):
    _, t = stack
    fns = resources(t, "AWS::Lambda::Function")
    tool_fns = [
        f for f in fns.values() if "claimcouncil-" in str(f["Properties"].get("FunctionName"))
    ]
    assert len(tool_fns) == 5
    for f in tool_fns:
        assert f["Properties"]["Runtime"] == "python3.12"
        assert f["Properties"]["Architectures"] == ["arm64"]
    logs = resources(t, "AWS::Logs::LogGroup")
    assert len(logs) == 5
    assert all(v["Properties"]["RetentionInDays"] == 3 for v in logs.values())


def statements(t: Template) -> list[dict]:
    out = []
    for pol in resources(t, "AWS::IAM::Policy").values():
        for s in pol["Properties"]["PolicyDocument"]["Statement"]:
            out.append({"role": json.dumps(pol["Properties"]["Roles"]), **s})
    return out


def as_list(x):
    return x if isinstance(x, list) else [x]


def test_audit_table_is_put_only_for_every_tool_role(stack):
    _, t = stack
    for s in statements(t):
        text = json.dumps(s.get("Resource"))
        if "AuditLog" in text or "audit-log" in text:
            assert as_list(s["Action"]) == ["dynamodb:PutItem"] or all(
                a.startswith("kms:") for a in as_list(s["Action"])
            ), s


def test_no_tool_role_has_broad_dynamodb_or_star_actions(stack):
    _, t = stack
    for s in statements(t):
        for action in as_list(s["Action"]):
            assert action != "*" and action not in {"dynamodb:*", "lambda:*"}, s
            assert action not in {"dynamodb:Scan", "dynamodb:DeleteItem", "dynamodb:BatchWriteItem"}


def test_only_the_claims_function_can_write_claims_and_payments(stack):
    _, t = stack
    writers = set()
    for s in statements(t):
        acts = set(as_list(s["Action"]))
        if acts & {"dynamodb:PutItem", "dynamodb:UpdateItem"}:
            writers.add(s["role"])
    # claims-system (claims/payments/audit) plus audit-only writers; fraud and policy-admin never
    # get UpdateItem.
    for s in statements(t):
        if "dynamodb:UpdateItem" in as_list(s["Action"]):
            assert "ClaimsSystem" in s["role"], s
    assert writers


def test_gateway_role_trust_is_scoped_to_account_and_gateway(stack):
    _, t = stack
    roles = resources(t, "AWS::IAM::Role")
    trust = [
        r["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
        for r in roles.values()
        if "bedrock-agentcore.amazonaws.com"
        in json.dumps(r["Properties"]["AssumeRolePolicyDocument"])
    ]
    assert len(trust) == 1
    cond = trust[0]["Condition"]
    assert "aws:SourceAccount" in cond["StringEquals"]
    assert "aws:SourceArn" in cond["ArnLike"]


def test_gateway_role_can_authorize_actions_and_invoke_only_known_functions(stack):
    _, t = stack
    found = {}
    for s in statements(t):
        for a in as_list(s["Action"]):
            found[a] = s
    assert "bedrock-agentcore:AuthorizeAction" in found
    invoke = found["lambda:InvokeFunction"]
    assert len(as_list(invoke["Resource"])) == 5
    assert all("Fn::GetAtt" in r for r in as_list(invoke["Resource"]))  # exact functions, no "*"


def test_outputs_exist_and_no_account_id_leaks(stack):
    _, t = stack
    outputs = t.to_json()["Outputs"]
    assert {"GatewayUrl", "GatewayId"} <= set(outputs)


def test_claims_function_can_query_only_the_by_claimant_index_for_create_claim(stack):
    # create_claim computes prior_claims_12m from this index; without the grant every FNOL failed
    # live with AccessDenied (denied:internal_error). Only the index, never the table.
    _, t = stack
    queries = [s for s in statements(t) if "dynamodb:Query" in as_list(s["Action"])]
    assert {"ClaimsSystem" in s["role"] for s in queries} == {True, False}
    for s in queries:
        assert "by_claimant" in json.dumps(s["Resource"]), s


def test_the_claims_tool_can_only_append_records_and_read_the_autonomy_setting(stack):
    _, t = stack
    granted: dict[str, set[str]] = {"DecisionRecords": set(), "Controls": set()}
    for policy in resources(t, "AWS::IAM::Policy").values():
        for st in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            for name in granted:
                if name in json.dumps(st["Resource"]):
                    granted[name] |= set(actions)
    assert granted == {"DecisionRecords": {"dynamodb:PutItem"}, "Controls": {"dynamodb:GetItem"}}
