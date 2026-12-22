"""scripts/verify_teardown.py against fake clients: clean, dirty, bootstrap kept, unreadable probes."""

import io
from types import SimpleNamespace as NS

import pytest

from scripts import verify_teardown as vt


def make(**over):
    """Fake clients for an account with nothing of ours in it; `over` replaces one client's calls."""

    def empty(key, **extra):
        return lambda **kw: {key: [], **extra}

    c = NS(
        tagging=NS(get_resources=empty("ResourceTagMappingList")),
        cfn=NS(list_stacks=empty("StackSummaries")),
        xray=NS(get_trace_segment_destination=lambda: {"Destination": "XRay", "Status": "ACTIVE"}),
        logs=NS(
            describe_resource_policies=empty("resourcePolicies"),
            describe_log_groups=empty("logGroups"),
        ),
        ddb=NS(list_tables=empty("TableNames")),
        s3=NS(list_buckets=empty("Buckets")),
        rds=NS(describe_db_clusters=empty("DBClusters")),
        kms=NS(
            list_aliases=empty("Aliases"),
            describe_key=lambda KeyId: {"KeyMetadata": {"KeyState": "Enabled"}},
        ),
        lam=NS(list_functions=empty("Functions")),
        cognito=NS(list_user_pools=empty("UserPools")),
        secrets=NS(list_secrets=empty("SecretList")),
        agentcore=NS(
            list_agent_runtimes=empty("agentRuntimes"),
            list_gateways=empty("items"),
            list_memories=empty("memories"),
            list_oauth2_credential_providers=empty("credentialProviders"),
            list_policy_engines=empty("policyEngines"),
            list_evaluators=lambda **kw: {"evaluators": [{"evaluatorName": "Builtin.Helpfulness"}]},
            list_online_evaluation_configs=empty("onlineEvaluationConfigs"),
        ),
        bedrock=NS(list_guardrails=empty("guardrails")),
        bedrock_agent=NS(list_knowledge_bases=empty("knowledgeBaseSummaries")),
        cloudwatch=NS(list_dashboards=empty("DashboardEntries")),
        iam=NS(list_roles=empty("Roles")),
    )
    for name, value in over.items():
        setattr(c, name, value)
    return c


def test_an_empty_account_is_clean():
    r = vt.run(make())
    assert (r.exit_code, r.leftovers, r.unverified) == (0, [], [])


def test_the_cdk_bootstrap_and_pending_deletions_are_kept_not_failed():
    boot = {
        "ResourceARN": "arn:aws:s3:::cdk-hnb659fds-assets",
        "Tags": [{"Key": "project", "Value": "claimcouncil"}],
    }
    boot2 = {
        "ResourceARN": "arn:aws:iam::1:role/x",
        "Tags": [{"Key": "aws:cloudformation:stack-name", "Value": "CDKToolkit"}],
    }
    c = make(
        tagging=NS(get_resources=lambda **kw: {"ResourceTagMappingList": [boot, boot2]}),
        cfn=NS(
            list_stacks=lambda **kw: {
                "StackSummaries": [
                    {"StackName": "CDKToolkit", "StackStatus": "CREATE_COMPLETE"},
                    {"StackName": "ClaimCouncil-Agents", "StackStatus": "DELETE_COMPLETE"},
                ]
            }
        ),
        kms=NS(
            list_aliases=lambda **kw: {
                "Aliases": [{"AliasName": "alias/claimcouncil-key", "TargetKeyId": "k"}]
            },
            describe_key=lambda KeyId: {"KeyMetadata": {"KeyState": "PendingDeletion"}},
        ),
    )
    r = vt.run(c)
    assert r.exit_code == 0 and r.leftovers == []
    assert {f.kind for f in r.kept} >= {"tagged resource", "CloudFormation stack", "KMS key"}


def test_every_kind_of_leftover_is_found_and_the_exit_code_is_1():
    c = make(
        tagging=NS(
            get_resources=lambda **kw: {
                "ResourceTagMappingList": [
                    {"ResourceARN": "arn:aws:dynamodb:::table/x", "Tags": []}
                ]
            }
        ),
        cfn=NS(
            list_stacks=lambda **kw: {
                "StackSummaries": [
                    {"StackName": "ClaimCouncil-Data", "StackStatus": "DELETE_FAILED"}
                ]
            }
        ),
        xray=NS(
            get_trace_segment_destination=lambda: {
                "Destination": "CloudWatchLogs",
                "Status": "ACTIVE",
            }
        ),
        logs=NS(
            describe_resource_policies=lambda **kw: {
                "resourcePolicies": [{"policyName": vt.TS_POLICY}]
            },
            describe_log_groups=lambda **kw: {
                "logGroups": [
                    {
                        "logGroupName": "/aws/bedrock-agentcore/runtimes/claimcouncil_orchestrator-1-DEFAULT"
                    }
                ]
                if kw["logGroupNamePrefix"].startswith("/aws/bedrock")
                else []
            },
        ),
        ddb=NS(list_tables=lambda **kw: {"TableNames": ["claimcouncil-claims", "other"]}),
        s3=NS(
            list_buckets=lambda **kw: {
                "Buckets": [{"Name": "ClaimCouncil-docs"}, {"Name": "unrelated"}]
            }
        ),
        rds=NS(
            describe_db_clusters=lambda **kw: {
                "DBClusters": [
                    {
                        "DBClusterIdentifier": "abc",
                        "TagList": [{"Key": "project", "Value": "claimcouncil"}],
                    }
                ]
            }
        ),
        secrets=NS(
            list_secrets=lambda **kw: {
                "SecretList": [{"Name": "bedrock-agentcore-identity!x/claimcouncil-m2m"}]
            }
        ),
        agentcore=NS(
            **{
                **vars(make().agentcore),
                "list_agent_runtimes": lambda **kw: {
                    "agentRuntimes": [{"agentRuntimeName": "claimcouncil_fraud"}]
                },
            }
        ),
    )
    r = vt.run(c)
    kinds = {f.kind for f in r.leftovers}
    assert r.exit_code == 1
    assert kinds >= {
        "tagged resource",
        "CloudFormation stack",
        "account setting",
        "logs resource policy",
        "log group",
        "DynamoDB table",
        "S3 bucket",
        "Aurora cluster",
        "secret",
        "AgentCore runtime",
    }
    assert not any(f.name == "other" or f.name == "unrelated" for f in r.leftovers)
    assert not any("Builtin" in f.name for f in r.leftovers)  # built-in evaluators are not ours


def test_a_probe_that_cannot_run_is_unverified_and_never_a_pass():
    def denied(**kw):
        raise PermissionError("nope")

    r = vt.run(make(rds=NS(describe_db_clusters=denied)))
    assert r.exit_code == 2 and r.unverified == [("aurora clusters", "PermissionError")]
    # a real leftover outranks an inconclusive probe
    r = vt.run(
        make(
            rds=NS(describe_db_clusters=denied),
            ddb=NS(list_tables=lambda **kw: {"TableNames": ["claimcouncil-x"]}),
        )
    )
    assert r.exit_code == 1 and r.unverified


def test_paginated_lists_are_read_to_the_end():
    pages = {
        None: {"TableNames": ["a"], "LastEvaluatedTableName": "a"},
        "a": {"TableNames": ["claimcouncil-late"]},
    }
    r = vt.run(
        make(ddb=NS(list_tables=lambda **kw: pages[kw.get("ExclusiveStartTableName")])),
        only={"dynamodb tables"},
    )
    assert [f.name for f in r.leftovers] == ["claimcouncil-late"]


def test_only_limits_the_probes_and_render_says_what_happened():
    out = io.StringIO()
    c = make(ddb=NS(list_tables=lambda **kw: {"TableNames": ["claimcouncil-x"]}))
    r = vt.run(c, only={"dynamodb tables"})
    vt.render(r, out)
    text = out.getvalue()
    assert "LEFTOVERS" in text and "claimcouncil-x" in text and "NOT CLEAN" in text
    clean = io.StringIO()
    vt.render(vt.run(make()), clean)
    assert "CLEAN: nothing left." in clean.getvalue() and "Cohere" in clean.getvalue()


@pytest.mark.parametrize("name", ["claimcouncil", "ClaimCouncil-Agents", "x-CLAIMCOUNCIL-y"])
def test_matching_is_case_insensitive(name):
    assert vt.matches(name) and not vt.matches("claim-council")


def test_iam_roles_are_found_but_the_cdk_bootstrap_roles_are_not():
    roles = {
        "Roles": [
            {"RoleName": "AgentCoreEvaluationRole-claimcouncil"},
            {"RoleName": "cdk-hnb659fds-deploy-role-1-us-east-1"},
            {"RoleName": "unrelated"},
        ]
    }
    r = vt.run(make(iam=NS(list_roles=lambda **kw: roles)), only={"iam roles"})
    assert [f.name for f in r.leftovers] == ["AgentCoreEvaluationRole-claimcouncil"]


def test_only_agentcore_runtime_log_groups_get_the_hand_delete_note():
    groups = {
        "/aws/bedrock-agentcore/runtimes/claimcouncil_fraud-x-DEFAULT": "/aws/bedrock-agentcore/runtimes/claimcouncil",
        "/aws/lambda/ClaimCouncil-Data-Fn": "/aws/lambda/ClaimCouncil",
    }
    fake = lambda **kw: {
        "logGroups": [
            {"logGroupName": n} for n, p in groups.items() if p == kw["logGroupNamePrefix"]
        ]
    }
    c = make(
        logs=NS(
            describe_resource_policies=lambda **kw: {"resourcePolicies": []},
            describe_log_groups=fake,
        )
    )
    notes = {f.name: f.note for f in vt.run(c, only={"log groups"}).leftovers}
    assert "by hand" in notes["/aws/bedrock-agentcore/runtimes/claimcouncil_fraud-x-DEFAULT"]
    assert notes["/aws/lambda/ClaimCouncil-Data-Fn"] == ""
