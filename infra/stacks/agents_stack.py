"""AgentsStack: orchestrator + fraud AgentCore Runtimes, AgentCore Memory, M2M credential providers.

No hourly charges: Runtime bills per second of active CPU/memory, Memory (short-term events only)
per event, Identity is free when used through Runtime. Images are ARM64 and built from the repo by
CDK into the bootstrap ECR repository.

Secrets: the three Cognito M2M client secrets live only in AgentCore Identity credential providers
(created in the Security stack so no secret crosses a stack export) and are never given to a
Runtime as an environment variable. Each runtime role may use only its own providers; only the orchestrator runtime can use
the adjudicator provider, and only its deterministic commit module does.
"""

from pathlib import Path
from typing import Any

import aws_cdk as cdk
import yaml
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_ecr_assets as ecr_assets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import custom_resources as cr
from constructs import Construct
from stacks.guardrail_construct import Guardrail
from stacks.observability_stack import build_dashboard
from stacks.security_stack import PROVIDER_NAMES
from stacks.telemetry_construct import VendedTelemetry

ROOT = Path(__file__).resolve().parents[2]
MODELS = yaml.safe_load((ROOT / "config" / "models.yaml").read_text())["models"]
A2A_SCOPE = "claimcouncil/a2a.invoke"

ORCHESTRATOR_NAME = "claimcouncil_orchestrator"
FRAUD_NAME = "claimcouncil_fraud"
MEMORY_NAME = "claimcouncil_memory"
IDLE_SECONDS = 300  # sessions are short; idle runtimes cost nothing but free the microVM sooner
MAX_LIFETIME_SECONDS = 3600
MEMORY_EVENT_DAYS = 3  # the minimum; checkpoints are only needed while a review is pending


def _profile_ids(*roles: str) -> list[str]:
    return sorted({MODELS[r]["id"] for r in roles})


class AgentsStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        key: kms.IKey,
        user_pool: cognito.IUserPool,
        ui_client: cognito.IUserPoolClient,
        orchestrator_client: cognito.IUserPoolClient,
        gateway_url: str,
        knowledge_base_id: str,
        knowledge_base_arn: str,
        **kwargs: Any,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        issuer = f"https://cognito-idp.{self.region}.amazonaws.com/{user_pool.user_pool_id}"
        discovery = f"{issuer}/.well-known/openid-configuration"

        names = PROVIDER_NAMES  # providers (and the secrets) live in the Security stack

        # --- Memory: LangGraph checkpoints (short-term events only, no extraction strategies) ---
        self.memory = agentcore.CfnMemory(
            self,
            "Memory",
            name=MEMORY_NAME,
            event_expiry_duration=MEMORY_EVENT_DAYS,
            encryption_key_arn=key.key_arn,
            description="Orchestrator graph checkpoints; no long-term extraction of claim text.",
        )

        # --- Guardrail + Automated Reasoning policy (ADR 0005) -------------------------------
        self.guardrail = Guardrail(self, "Guardrail", key=key)
        guard_env = {
            "GUARDRAIL_ID": self.guardrail.guardrail_id,
            "GUARDRAIL_VERSION": self.guardrail.version,
        }

        VendedTelemetry(
            self, "MemoryTelemetry", name="memory", resource_arn=self.memory.attr_memory_arn
        )
        # ADOT must not copy prompt and completion text into spans (ADR 0005/0006: claimant text
        # lives only in the claims table).
        obs_env = {"AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT": "true"}

        # --- Images -------------------------------------------------------------------------
        def image(cid: str, dockerfile: str) -> ecr_assets.DockerImageAsset:
            return ecr_assets.DockerImageAsset(
                self,
                cid,
                directory=str(ROOT),
                file=dockerfile,
                platform=ecr_assets.Platform.LINUX_ARM64,
            )

        fraud_image = image("FraudImage", "agents/fraud/Dockerfile")
        orch_image = image("OrchestratorImage", "agents/orchestrator/Dockerfile")

        # --- Roles --------------------------------------------------------------------------
        def role(cid: str, runtime_name: str) -> iam.Role:
            r = iam.Role(
                self,
                cid,
                assumed_by=iam.ServicePrincipal(
                    "bedrock-agentcore.amazonaws.com",
                    conditions={
                        "StringEquals": {"aws:SourceAccount": self.account},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:*"
                        },
                    },
                ),
            )
            workload = f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default"
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="WorkloadToken",
                    actions=[
                        "bedrock-agentcore:GetWorkloadAccessToken",
                        "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    ],
                    resources=[workload, f"{workload}/workload-identity/{runtime_name}-*"],
                )
            )
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="Logs",
                    actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                    resources=[
                        f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*"
                    ],
                )
            )
            runtime_groups = f"arn:aws:logs:{self.region}:{self.account}:log-group:/aws/bedrock-agentcore/runtimes/*"
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="LogGroups",
                    actions=[
                        "logs:DescribeLogStreams",
                        "logs:CreateLogGroup",
                        "logs:PutResourcePolicy",
                    ],
                    resources=[runtime_groups],
                )
            )
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="ListLogGroups",  # read-only listing of group names, as the AgentCore role guide shows
                    actions=["logs:DescribeLogGroups"],
                    resources=[f"arn:aws:logs:{self.region}:{self.account}:log-group:*"],
                )
            )
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="Tracing",
                    actions=[
                        "xray:PutTraceSegments",
                        "xray:PutTelemetryRecords",
                        "xray:GetSamplingRules",
                        "xray:GetSamplingTargets",
                    ],
                    resources=["*"],
                )
            )
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="Metrics",
                    actions=["cloudwatch:PutMetricData"],
                    resources=["*"],
                    conditions={"StringEquals": {"cloudwatch:namespace": "bedrock-agentcore"}},
                )
            )
            return r

        def allow_models(r: iam.Role, *roles: str) -> None:
            ids = _profile_ids(*roles)
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="InvokeModels",
                    actions=["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
                    resources=[
                        *[
                            f"arn:aws:bedrock:{self.region}:{self.account}:inference-profile/{i}"
                            for i in ids
                        ],
                        # The us.* profile fans out to several US regions, hence the region wildcard.
                        *[f"arn:aws:bedrock:*::foundation-model/{i.split('.', 1)[1]}" for i in ids],
                    ],
                )
            )

        def allow_providers(r: iam.Role, *names: str) -> None:
            vault = f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:token-vault/default"
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="M2MTokens",
                    actions=["bedrock-agentcore:GetResourceOauth2Token"],
                    resources=[
                        vault,
                        *[f"{vault}/oauth2credentialprovider/{n}" for n in names],
                        f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default",
                        f"arn:aws:bedrock-agentcore:{self.region}:{self.account}:workload-identity-directory/default/workload-identity/*",
                    ],
                )
            )
            r.add_to_policy(
                iam.PolicyStatement(
                    sid="ProviderSecrets",
                    actions=["secretsmanager:GetSecretValue"],
                    resources=[
                        f"arn:aws:secretsmanager:{self.region}:{self.account}:secret:bedrock-agentcore-identity!default/oauth2/{n}-*"
                        for n in names
                    ],
                )
            )

        fraud_role = role("FraudRole", FRAUD_NAME)
        fraud_image.repository.grant_pull(fraud_role)
        allow_models(fraud_role, "fraud")
        allow_providers(fraud_role, names["fraud"])
        self.guardrail.grant_apply(fraud_role)

        orch_role = role("OrchestratorRole", ORCHESTRATOR_NAME)
        orch_image.repository.grant_pull(orch_role)
        allow_models(orch_role, "intake", "coverage", "valuation", "adjudicator", "comms")
        allow_providers(orch_role, names["orchestrator"], names["adjudicator"])
        self.guardrail.grant_apply(orch_role)
        orch_role.add_to_policy(
            iam.PolicyStatement(
                sid="Checkpoints",
                actions=[
                    "bedrock-agentcore:CreateEvent",
                    "bedrock-agentcore:GetEvent",
                    "bedrock-agentcore:ListEvents",
                    "bedrock-agentcore:DeleteEvent",
                    "bedrock-agentcore:ListSessions",
                    "bedrock-agentcore:ListActors",
                ],
                resources=[self.memory.attr_memory_arn],
            )
        )
        orch_role.add_to_policy(
            iam.PolicyStatement(
                sid="PolicySearch",
                actions=["bedrock:Retrieve"],
                resources=[knowledge_base_arn],
            )
        )
        key.grant_encrypt_decrypt(orch_role)

        # --- Runtimes -----------------------------------------------------------------------
        lifecycle = agentcore.CfnRuntime.LifecycleConfigurationProperty(
            idle_runtime_session_timeout=IDLE_SECONDS, max_lifetime=MAX_LIFETIME_SECONDS
        )
        network = agentcore.CfnRuntime.NetworkConfigurationProperty(network_mode="PUBLIC")

        def runtime(
            cid: str,
            name: str,
            asset: ecr_assets.DockerImageAsset,
            r: iam.Role,
            protocol: str,
            jwt: agentcore.CfnRuntime.CustomJWTAuthorizerConfigurationProperty,
            env: dict[str, str],
            forward_authorization: bool,
        ) -> agentcore.CfnRuntime:
            rt = agentcore.CfnRuntime(
                self,
                cid,
                agent_runtime_name=name,
                role_arn=r.role_arn,
                agent_runtime_artifact=agentcore.CfnRuntime.AgentRuntimeArtifactProperty(
                    container_configuration=agentcore.CfnRuntime.ContainerConfigurationProperty(
                        container_uri=asset.image_uri
                    )
                ),
                protocol_configuration=protocol,
                network_configuration=network,
                lifecycle_configuration=lifecycle,
                authorizer_configuration=agentcore.CfnRuntime.AuthorizerConfigurationProperty(
                    custom_jwt_authorizer=jwt
                ),
                request_header_configuration=(
                    agentcore.CfnRuntime.RequestHeaderConfigurationProperty(
                        request_header_allowlist=["Authorization"]
                    )
                    if forward_authorization
                    else None
                ),
                environment_variables=env,
            )
            rt.node.add_dependency(r)
            # The service creates /aws/bedrock-agentcore/runtimes/<id>-DEFAULT itself (a pre-created
            # group collides with it), so retention is set on that group afterwards and the group is
            # deleted with the stack.
            group = f"/aws/bedrock-agentcore/runtimes/{rt.attr_agent_runtime_id}-DEFAULT"
            retention = cr.AwsCustomResource(
                self,
                f"{cid}LogRetention",
                on_create=cr.AwsSdkCall(
                    service="CloudWatchLogs",
                    action="putRetentionPolicy",
                    parameters={"logGroupName": group, "retentionInDays": 3},
                    physical_resource_id=cr.PhysicalResourceId.of(group),
                ),
                on_update=cr.AwsSdkCall(
                    service="CloudWatchLogs",
                    action="putRetentionPolicy",
                    parameters={"logGroupName": group, "retentionInDays": 3},
                    physical_resource_id=cr.PhysicalResourceId.of(group),
                ),
                on_delete=cr.AwsSdkCall(
                    service="CloudWatchLogs",
                    action="deleteLogGroup",
                    parameters={"logGroupName": group},
                    ignore_error_codes_matching="ResourceNotFoundException",
                ),
                policy=cr.AwsCustomResourcePolicy.from_statements(
                    [
                        iam.PolicyStatement(
                            actions=[
                                "logs:PutRetentionPolicy",
                                "logs:DeleteLogGroup",
                                "logs:CreateLogGroup",
                            ],
                            resources=[
                                f"arn:aws:logs:{self.region}:{self.account}:log-group:{group}",
                                f"arn:aws:logs:{self.region}:{self.account}:log-group:{group}:*",
                            ],
                        )
                    ]
                ),
            )
            retention.node.add_dependency(rt)
            return rt

        self.fraud_runtime = runtime(
            "FraudRuntime",
            FRAUD_NAME,
            fraud_image,
            fraud_role,
            "A2A",
            agentcore.CfnRuntime.CustomJWTAuthorizerConfigurationProperty(
                discovery_url=discovery,
                allowed_clients=[orchestrator_client.user_pool_client_id],
                allowed_scopes=[A2A_SCOPE],
            ),
            {"GATEWAY_URL": gateway_url, "FRAUD_PROVIDER": names["fraud"], **guard_env, **obs_env},
            forward_authorization=False,
        )
        self.orchestrator_runtime = runtime(
            "OrchestratorRuntime",
            ORCHESTRATOR_NAME,
            orch_image,
            orch_role,
            "HTTP",
            agentcore.CfnRuntime.CustomJWTAuthorizerConfigurationProperty(
                discovery_url=discovery, allowed_clients=[ui_client.user_pool_client_id]
            ),
            {
                "GATEWAY_URL": gateway_url,
                "KNOWLEDGE_BASE_ID": knowledge_base_id,
                "MEMORY_ID": self.memory.attr_memory_id,
                "ORCHESTRATOR_PROVIDER": names["orchestrator"],
                "ADJUDICATOR_PROVIDER": names["adjudicator"],
                "FRAUD_RUNTIME_ARN": self.fraud_runtime.attr_agent_runtime_arn,
                **guard_env,
                **obs_env,
            },
            forward_authorization=True,
        )

        # Spans from both runtimes land in their own log groups (created by the service).
        self.dashboard = build_dashboard(
            self,
            [
                f"/aws/bedrock-agentcore/runtimes/{self.orchestrator_runtime.attr_agent_runtime_id}-DEFAULT",
                f"/aws/bedrock-agentcore/runtimes/{self.fraud_runtime.attr_agent_runtime_id}-DEFAULT",
            ],
        )
        cdk.CfnOutput(self, "DashboardName", value="ClaimCouncil")
        cdk.CfnOutput(
            self, "OrchestratorRuntimeArn", value=self.orchestrator_runtime.attr_agent_runtime_arn
        )
        cdk.CfnOutput(self, "FraudRuntimeArn", value=self.fraud_runtime.attr_agent_runtime_arn)
        cdk.CfnOutput(self, "GuardrailId", value=self.guardrail.guardrail_id)
        cdk.CfnOutput(self, "GuardrailVersion", value=self.guardrail.version)
        cdk.CfnOutput(self, "MemoryId", value=self.memory.attr_memory_id)

        cdk.Validations.of(self).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-IAM4",
                reason="CDK's AwsCustomResource Lambda (sets 3-day retention on the service-created "
                "runtime log groups) uses AWSLambdaBasicExecutionRole; it is CDK's code.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-L1",
                reason="The runtime of CDK's built-in AwsCustomResource Lambda is chosen by CDK.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-IAM5",
                reason="Wildcards follow the AgentCore Runtime role guide: runtime log groups/streams "
                "are named by the service; X-Ray and the bedrock-agentcore metric namespace do not "
                "support resource scoping; the us.* inference profile fans out across regions; "
                "workload identities are suffixed by the service.",
            ),
        )
