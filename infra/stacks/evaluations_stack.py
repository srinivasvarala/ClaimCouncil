"""EvaluationsStack (spec 4.9, ADR 0006): AgentCore online evaluation of sampled orchestrator traces.

A separate stack on purpose: Evaluations is the newest, least-verified service in the project, so a
problem creating its resources must never roll back the Agents stack. Nothing here has an hourly
charge. Evaluation is billed per evaluator run (about $0.50 per 1,000, plus judge tokens), and only
while the config is ENABLED: it deploys DISABLED unless CDK context `evals=on` is given.

Evaluators: four built-ins (goal success, helpfulness, faithfulness, tool-selection accuracy) and one
custom LLM judge, "decision cites at least one policy clause" (spec 4.9).

Unverified until the first deploy (ADR 0006): that a `us.*` inference profile is accepted as the custom
judge's model id, the placeholders custom instructions accept, and the evaluation role's index-policy
actions.
"""

from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from constructs import Construct
from stacks.agents_stack import MODELS, ORCHESTRATOR_NAME

BUILT_IN = [
    "Builtin.GoalSuccessRate",
    "Builtin.Helpfulness",
    "Builtin.Faithfulness",
    "Builtin.ToolSelectionAccuracy",
]
CUSTOM_NAME = "claimcouncil_cites_clause"
CONFIG_NAME = "claimcouncil_online"
# The service rejects custom groups under /aws/bedrock-agentcore/evaluations/ (live deploy).
RESULTS_GROUP = "/claimcouncil/evaluations/results"
SAMPLING_PERCENT = 100  # a POC with a handful of claims: score all of them
SESSION_TIMEOUT_MINUTES = 15
INSTRUCTIONS = (
    "You evaluate an insurance claims decision. Decide whether the decision cites at least one "
    "policy clause: a clause id in square brackets such as [HO3-S1-FIRE] or a plain id like "
    "HO3-S1-WATER-SUDDEN in the citations or the reasons. Answer PASS if at least one real-looking "
    "clause is cited, FAIL if none is cited or the answer is only generic. Conversation context: "
    "{context}. The assistant's final response: {assistant_turn}."
)


class EvaluationsStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        orchestrator_runtime_id: str,
        enabled: bool,
        **kwargs: Any,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        arn = f"arn:aws:bedrock-agentcore:{self.region}:{self.account}"

        results = logs.LogGroup(
            self,
            "Results",
            log_group_name=RESULTS_GROUP,
            retention=logs.RetentionDays.THREE_DAYS,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # --- Execution role (name matches the iam:PassRole pattern in the AgentCore docs) -------
        role = iam.Role(
            self,
            "Role",
            role_name="AgentCoreEvaluationRole-claimcouncil",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {
                        "aws:SourceAccount": self.account,
                        "aws:ResourceAccount": self.account,
                    },
                    "ArnLike": {
                        "aws:SourceArn": [
                            f"{arn}:evaluator/*",
                            f"{arn}:online-evaluation-config/*",
                        ]
                    },
                },
            ),
        )
        group_arn = f"arn:aws:logs:{self.region}:{self.account}:log-group"
        role.add_to_policy(
            iam.PolicyStatement(
                sid="ReadTraces",
                actions=[
                    "logs:DescribeLogGroups",
                    "logs:StartQuery",
                    "logs:StopQuery",
                    "logs:GetQueryResults",
                    "logs:GetLogEvents",
                    "logs:FilterLogEvents",
                ],
                resources=["*"],  # Logs Insights queries are scoped by the config, not by ARN
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="SpansIndex",
                actions=["logs:DescribeIndexPolicies", "logs:PutIndexPolicy"],
                resources=[f"{group_arn}:aws/spans", f"{group_arn}:aws/spans:*"],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="WriteResults",
                actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[
                    f"{group_arn}:/aws/bedrock-agentcore/evaluations/*",
                    f"{group_arn}:{RESULTS_GROUP}",
                    f"{group_arn}:{RESULTS_GROUP}:*",
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                sid="JudgeModels",
                actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                resources=[
                    "arn:aws:bedrock:*::foundation-model/*",
                    f"arn:aws:bedrock:*:{self.account}:inference-profile/*",
                ],
            )
        )

        # --- Custom evaluator ----------------------------------------------------------------
        judge = MODELS["judge"]["id"]
        evaluator = agentcore.CfnEvaluator(
            self,
            "CitesClause",
            evaluator_name=CUSTOM_NAME,
            level="TRACE",
            description="Decision cites at least one policy clause (ClaimCouncil spec 4.9).",
            evaluator_config=agentcore.CfnEvaluator.EvaluatorConfigProperty(
                llm_as_a_judge=agentcore.CfnEvaluator.LlmAsAJudgeEvaluatorConfigProperty(
                    instructions=INSTRUCTIONS,
                    model_config=agentcore.CfnEvaluator.EvaluatorModelConfigProperty(
                        bedrock_evaluator_model_config=agentcore.CfnEvaluator.BedrockEvaluatorModelConfigProperty(
                            model_id=judge,
                            inference_config=agentcore.CfnEvaluator.InferenceConfigurationProperty(
                                max_tokens=500, temperature=0.0
                            ),
                        )
                    ),
                    rating_scale=agentcore.CfnEvaluator.RatingScaleProperty(
                        categorical=[
                            agentcore.CfnEvaluator.CategoricalScaleDefinitionProperty(
                                label="PASS", definition="At least one policy clause is cited."
                            ),
                            agentcore.CfnEvaluator.CategoricalScaleDefinitionProperty(
                                label="FAIL", definition="No policy clause is cited."
                            ),
                        ]
                    ),
                )
            ),
        )

        # --- Online evaluation (DISABLED unless context evals=on) ----------------------------
        config = agentcore.CfnOnlineEvaluationConfig(
            self,
            "Online",
            online_evaluation_config_name=CONFIG_NAME,
            description="Sampled online evaluation of the orchestrator's claim traces.",
            evaluation_execution_role_arn=role.role_arn,
            execution_status="ENABLED" if enabled else "DISABLED",
            data_source_config=agentcore.CfnOnlineEvaluationConfig.DataSourceConfigProperty(
                cloud_watch_logs=agentcore.CfnOnlineEvaluationConfig.CloudWatchLogsInputConfigProperty(
                    log_group_names=[
                        f"/aws/bedrock-agentcore/runtimes/{orchestrator_runtime_id}-DEFAULT"
                    ],
                    service_names=[f"{ORCHESTRATOR_NAME}.DEFAULT"],
                )
            ),
            rule=agentcore.CfnOnlineEvaluationConfig.RuleProperty(
                sampling_config=agentcore.CfnOnlineEvaluationConfig.SamplingConfigProperty(
                    sampling_percentage=SAMPLING_PERCENT
                ),
                session_config=agentcore.CfnOnlineEvaluationConfig.SessionConfigProperty(
                    session_timeout_minutes=SESSION_TIMEOUT_MINUTES
                ),
            ),
            evaluators=[
                *[
                    agentcore.CfnOnlineEvaluationConfig.EvaluatorReferenceProperty(evaluator_id=e)
                    for e in BUILT_IN
                ],
                agentcore.CfnOnlineEvaluationConfig.EvaluatorReferenceProperty(
                    evaluator_id=evaluator.attr_evaluator_id
                ),
            ],
            output_config=agentcore.CfnOnlineEvaluationConfig.OutputConfigProperty(
                cloud_watch_config=agentcore.CfnOnlineEvaluationConfig.CloudWatchOutputConfigProperty(
                    log_group_name=results.log_group_name,
                    result_destination="DEDICATED_LOG_GROUP",
                )
            ),
        )
        config.node.add_dependency(role)
        config.node.add_dependency(results)
        cdk.CfnOutput(
            self, "OnlineEvaluationConfigId", value=config.attr_online_evaluation_config_id
        )
        cdk.CfnOutput(self, "EvaluationsEnabled", value="true" if enabled else "false")

        cdk.Validations.of(self).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-IAM5",
                reason="Logs Insights queries cannot be scoped by ARN; the judge models are chosen by "
                "the service (built-in evaluators use cross-Region profiles), so Bedrock invoke is "
                "limited to this account's inference profiles and foundation models; results go only "
                "to the service's evaluations namespace and this stack's results group.",
            )
        )
