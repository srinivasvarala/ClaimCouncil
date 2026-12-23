"""Template checks for the Observability and Evaluations stacks and the telemetry wiring of the
Agents stack. No AWS calls."""

import json
import re
import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "infra"))

from stacks.agents_stack import MODELS, AgentsStack
from stacks.evaluations_stack import BUILT_IN, CUSTOM_NAME, EvaluationsStack
from stacks.observability_stack import SPANS_GROUP, ObservabilityStack
from stacks.security_stack import SecurityStack

ACCOUNT = "123456789012"  # fake, only inside this test
GATEWAY_ARN = f"arn:aws:bedrock-agentcore:us-east-1:{ACCOUNT}:gateway/gw-1"
KB_ARN = f"arn:aws:bedrock:us-east-1:{ACCOUNT}:knowledge-base/KB123"


def build(evals_enabled: bool = False):
    app = cdk.App()
    env = cdk.Environment(account=ACCOUNT, region="us-east-1")
    sec = SecurityStack(app, "Sec", env=env)
    obs = ObservabilityStack(app, "Obs", env=env, gateway_arn=GATEWAY_ARN)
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
    ev = EvaluationsStack(
        app,
        "Evals",
        env=env,
        orchestrator_runtime_id=agents.orchestrator_runtime.attr_agent_runtime_id,
        enabled=evals_enabled,
    )
    return Template.from_stack(obs), Template.from_stack(agents), Template.from_stack(ev)


@pytest.fixture(scope="module")
def templates():
    return build()


def custom(t: Template, action: str) -> list[dict]:
    return [
        v["Properties"]
        for v in t.find_resources("Custom::AWS").values()
        if action in json.dumps(v["Properties"])
    ]


def test_transaction_search_is_a_script_not_a_stack_resource(templates):
    obs, _, _ = templates
    # X-Ray settings need ~5 minutes to turn ACTIVE; a custom resource cannot wait (ADR 0006).
    assert not custom(obs, "updateTraceSegmentDestination")
    assert not custom(obs, "updateIndexingRule")
    assert not custom(obs, "putResourcePolicy")


def test_span_retention_is_three_days_tolerates_a_missing_group_and_never_deletes_it(templates):
    obs, _, _ = templates
    ret = custom(obs, "putRetentionPolicy")
    assert len(ret) == 1
    params = json.loads(ret[0]["Create"])["parameters"]
    assert params == {"logGroupName": SPANS_GROUP, "retentionInDays": 3}
    assert "ResourceNotFoundException" in ret[0]["Create"]  # deployed before Transaction Search
    assert "Delete" not in ret[0]  # the group belongs to Transaction Search, not this stack


def test_gateway_and_memory_telemetry_go_to_short_lived_vended_log_groups_and_xray(templates):
    obs, agents, _ = templates
    for t, name in ((obs, "gateway"), (agents, "memory")):
        groups = t.find_resources("AWS::Logs::LogGroup")
        vended = [
            g
            for g in groups.values()
            if g["Properties"].get("LogGroupName") == f"/aws/vendedlogs/claimcouncil/{name}"
        ]
        assert len(vended) == 1 and vended[0]["Properties"]["RetentionInDays"] == 3
        assert vended[0]["DeletionPolicy"] == "Delete"
        types = sorted(
            s["Properties"]["LogType"]
            for s in t.find_resources("AWS::Logs::DeliverySource").values()
        )
        assert types == ["APPLICATION_LOGS", "TRACES"]
        dests = sorted(
            d["Properties"]["DeliveryDestinationType"]
            for d in t.find_resources("AWS::Logs::DeliveryDestination").values()
        )
        assert dests == ["CWL", "XRAY"]
        t.resource_count_is("AWS::Logs::Delivery", 2)


def test_the_dashboard_covers_cost_decisions_escalations_guardrail_and_cedar(templates):
    obs, agents, _ = templates
    obs.resource_count_is("AWS::CloudWatch::Dashboard", 0)  # it lives with the runtimes it reads
    agents.resource_count_is("AWS::CloudWatch::Dashboard", 1)
    (dash,) = agents.find_resources("AWS::CloudWatch::Dashboard").values()
    body = json.dumps(dash["Properties"]["DashboardBody"])
    for needle in (
        "attributes.cost.usd",
        "attributes.decision.value",
        "ESCALATE",
        "GUARDRAIL_INTERVENED",
        "attributes.policy.decision",
        "pct(durationNano",
        "claim.feedback",
        "/aws/bedrock-agentcore/runtimes/",  # spans are in the runtime log groups, not aws/spans
    ):
        assert needle in body
    assert "claim.narrative" not in body and "description" not in body
    assert not re.search(r"\|\s*\|", body), "a doubled pipe makes CloudWatch reject the query"


def test_both_runtimes_keep_prompt_text_out_of_spans(templates):
    _, agents, _ = templates
    runtimes = agents.find_resources("AWS::BedrockAgentCore::Runtime").values()
    assert len(runtimes) == 2
    for r in runtimes:
        env = r["Properties"]["EnvironmentVariables"]
        assert env["AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT"] == "true"
        assert "DISABLE_ADOT_OBSERVABILITY" not in env


def test_evaluators_are_four_built_ins_plus_the_custom_clause_judge(templates):
    _, _, ev = templates
    (custom_ev,) = ev.find_resources("AWS::BedrockAgentCore::Evaluator").values()
    p = custom_ev["Properties"]
    assert p["EvaluatorName"] == CUSTOM_NAME and p["Level"] == "TRACE"
    judge = p["EvaluatorConfig"]["LlmAsAJudge"]
    assert judge["ModelConfig"]["BedrockEvaluatorModelConfig"]["ModelId"] == MODELS["judge"]["id"]
    assert [r["Label"] for r in judge["RatingScale"]["Categorical"]] == ["PASS", "FAIL"]
    (online,) = ev.find_resources("AWS::BedrockAgentCore::OnlineEvaluationConfig").values()
    ids = online["Properties"]["Evaluators"]
    assert [e["EvaluatorId"] for e in ids[:4]] == BUILT_IN
    assert "Fn::GetAtt" in ids[4]["EvaluatorId"]


def test_online_evaluation_is_off_unless_asked_for_and_results_expire():
    for flag, expect in ((False, "DISABLED"), (True, "ENABLED")):
        _, _, ev = build(flag)
        (online,) = ev.find_resources("AWS::BedrockAgentCore::OnlineEvaluationConfig").values()
        assert online["Properties"]["ExecutionStatus"] == expect
    _, _, ev = build(False)
    ev.has_resource_properties(
        "AWS::Logs::LogGroup",
        {"LogGroupName": Match.string_like_regexp("evaluations/results"), "RetentionInDays": 3},
    )


def test_the_evaluation_role_trusts_only_agentcore_in_this_account_and_writes_only_its_logs(
    templates,
):
    _, _, ev = templates
    (role,) = ev.find_resources("AWS::IAM::Role").values()
    assert role["Properties"]["RoleName"].startswith("AgentCoreEvaluationRole")
    trust = json.dumps(role["Properties"]["AssumeRolePolicyDocument"])
    assert "bedrock-agentcore.amazonaws.com" in trust
    assert "aws:SourceAccount" in trust and "aws:ResourceAccount" in trust
    assert "evaluator/*" in trust and "online-evaluation-config/*" in trust
    pol = json.dumps(
        [p["Properties"]["PolicyDocument"] for p in ev.find_resources("AWS::IAM::Policy").values()]
    )
    assert (
        "/aws/bedrock-agentcore/evaluations/*" in pol and "/claimcouncil/evaluations/results" in pol
    )
    assert "bedrock:InvokeModel" in pol and "iam:PassRole" not in pol
