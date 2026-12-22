"""CDK entrypoint. Account comes from the active AWS profile (CDK_DEFAULT_ACCOUNT), never hardcoded."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks
from stacks.agents_stack import AgentsStack
from stacks.data_stack import DataStack
from stacks.evaluations_stack import EvaluationsStack
from stacks.gateway_stack import GatewayStack
from stacks.knowledge_base_stack import KnowledgeBaseStack
from stacks.observability_stack import ObservabilityStack
from stacks.security_stack import SecurityStack

app = cdk.App()
env = cdk.Environment(
    account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
    region=os.environ.get("CDK_DEFAULT_REGION", "us-east-1"),
)

# Stacks are added per phase: Security, Data, then Gateway and Agents.
security = SecurityStack(app, "ClaimCouncil-Security", env=env)
data = DataStack(app, "ClaimCouncil-Data", env=env, key=security.key)
kb = KnowledgeBaseStack(
    app,
    "ClaimCouncil-KnowledgeBase",
    env=env,
    cluster=data.cluster,
    db_secret_arn=data.cluster.secret.secret_arn,
    docs_bucket=data.policy_docs,
    key=security.key,
)
gateway = GatewayStack(
    app,
    "ClaimCouncil-Gateway",
    env=env,
    key=security.key,
    user_pool=security.user_pool,
    ui_client=security.ui_client,
    orchestrator_client=security.orchestrator_client,
    fraud_client=security.fraud_client,
    adjudicator_client=security.adjudicator_client,
    claims=data.claims,
    policies=data.policies,
    payments=data.payments,
    audit_log=data.audit_log,
    watchlist=data.watchlist,
    records=data.records,
    controls=data.controls,
)
observability = ObservabilityStack(
    app,
    "ClaimCouncil-Observability",
    env=env,
    gateway_arn=gateway.gateway.attr_gateway_arn,
)
agents = AgentsStack(
    app,
    "ClaimCouncil-Agents",
    env=env,
    key=security.key,
    user_pool=security.user_pool,
    ui_client=security.ui_client,
    orchestrator_client=security.orchestrator_client,
    gateway_url=gateway.gateway.attr_gateway_url,
    knowledge_base_id=kb.kb.attr_knowledge_base_id,
    knowledge_base_arn=kb.kb.attr_knowledge_base_arn,
)
agents.add_dependency(observability)  # Transaction Search is on before the first span
# Online evaluation is DISABLED unless `cdk deploy -c evals=on`: it bills per evaluator run.
EvaluationsStack(
    app,
    "ClaimCouncil-Evaluations",
    env=env,
    orchestrator_runtime_id=agents.orchestrator_runtime.attr_agent_runtime_id,
    enabled=str(app.node.try_get_context("evals")).lower() == "on",
)

cdk.Tags.of(app).add("project", "claimcouncil")
# cdk-nag 3.x registers packs as policy-validation plugins (not Aspects).
cdk.Validations.of(app).add_plugins(AwsSolutionsChecks(app, verbose=True))
app.synth()
