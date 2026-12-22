"""GatewayStack: tool Lambdas, AgentCore Gateway (MCP, Cognito JWT), Cedar policy engine.

Order of creation: Lambdas -> policy engine -> gateway (engine attached, REQUEST interceptor) ->
targets -> policies. AgentCore generates the Cedar schema from the targets' tool schemas, so
policies must be created after the targets; they also need the concrete gateway ARN.
No hourly charges: Gateway and Policy are per-request, Lambda is pay-per-use.
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

import aws_cdk as cdk
import jsii
import yaml
from aws_cdk import aws_bedrockagentcore as agentcore
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from constructs import Construct

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from mcp_servers.tool_schemas import tool_definitions
from policies.render import rendered

GATEWAY_NAME = "claimcouncil-gateway"
ENGINE_NAME = "claimcouncil_engine"
GATEWAY_SCOPE = "claimcouncil/gateway.invoke"
LAYER_PKGS = ["pydantic>=2", "pyjwt[crypto]>=2.8"]


@jsii.implements(cdk.ILocalBundling)
class _UvBundling:
    """Build the dependency layer with uv for Lambda's arm64 / Python 3.12 (no Docker needed)."""

    def try_bundle(self, output_dir: str, *args: Any, **kwargs: Any) -> bool:
        cmd = [
            "uv", "pip", "install", "--quiet", "--target", f"{output_dir}/python",
            "--python-platform", "aarch64-manylinux2014", "--python-version", "3.12",
            "--only-binary", ":all:", *LAYER_PKGS,
        ]  # fmt: skip
        return subprocess.run(cmd, check=False).returncode == 0


def bundled_layer_code() -> lambda_.Code:
    return lambda_.Code.from_asset(
        str(ROOT / "infra" / "layer"),
        bundling=cdk.BundlingOptions(
            image=cdk.DockerImage.from_registry("public.ecr.aws/sam/build-python3.12"),
            local=_UvBundling(),
        ),
    )


def app_code() -> lambda_.Code:
    """Ship only the mcp_servers package (never data/, evals/, docs/ or the eval oracle)."""
    return lambda_.Code.from_asset(
        str(ROOT),
        exclude=["*", "!mcp_servers", "!mcp_servers/**", "**/__pycache__", "**/*.pyc"],
    )


class GatewayStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        key: kms.IKey,
        user_pool: cognito.IUserPool,
        ui_client: cognito.IUserPoolClient,
        orchestrator_client: cognito.IUserPoolClient,
        fraud_client: cognito.IUserPoolClient,
        adjudicator_client: cognito.IUserPoolClient,
        claims: ddb.ITable,
        policies: ddb.ITable,
        payments: ddb.ITable,
        audit_log: ddb.ITable,
        watchlist: ddb.ITable,
        records: ddb.ITable,
        controls: ddb.ITable,
        layer_code: lambda_.Code | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        issuer = f"https://cognito-idp.{self.region}.amazonaws.com/{user_pool.user_pool_id}"

        layer = lambda_.LayerVersion(
            self,
            "DepsLayer",
            code=layer_code or bundled_layer_code(),
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_12],
            compatible_architectures=[lambda_.Architecture.ARM_64],
            description="pydantic + PyJWT (arm64, py3.12)",
        )
        code = app_code()

        def function(
            cid: str, module: str, env: dict[str, str] | None = None, *, memory: int = 256
        ) -> lambda_.Function:
            return lambda_.Function(
                self,
                cid,
                function_name=f"claimcouncil-{cid.lower()}",
                runtime=lambda_.Runtime.PYTHON_3_12,
                architecture=lambda_.Architecture.ARM_64,
                handler=f"mcp_servers.{module}.handler.handler",
                code=code,
                layers=[layer],
                timeout=cdk.Duration.seconds(15),
                memory_size=memory,
                environment=env or {},
                log_group=logs.LogGroup(
                    self,
                    f"{cid}Logs",
                    retention=logs.RetentionDays.THREE_DAYS,
                    removal_policy=cdk.RemovalPolicy.DESTROY,
                ),
            )

        tables = {
            "CLAIMS_TABLE": claims.table_name,
            "POLICIES_TABLE": policies.table_name,
            "PAYMENTS_TABLE": payments.table_name,
            "AUDIT_TABLE": audit_log.table_name,
            "WATCHLIST_TABLE": watchlist.table_name,
            "RECORDS_TABLE": records.table_name,
            "CONTROLS_TABLE": controls.table_name,
        }

        def env(*names: str) -> dict[str, str]:
            return {n: tables[n] for n in names}

        def audit_put(fn: lambda_.Function) -> None:
            # Append-only: PutItem and nothing else on the audit table.
            audit_log.grant(fn, "dynamodb:PutItem")
            key.grant_encrypt_decrypt(fn)

        self.claims_fn = function(
            "ClaimsSystem",
            "claims_system",
            env(
                "CLAIMS_TABLE",
                "POLICIES_TABLE",
                "PAYMENTS_TABLE",
                "AUDIT_TABLE",
                "RECORDS_TABLE",
                "CONTROLS_TABLE",
            ),
        )
        claims.grant(self.claims_fn, "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem")
        # create_claim computes prior_claims_12m itself from the by_claimant index (found live in
        # session 8: without this grant every FNOL failed with AccessDenied -> denied:internal_error)
        self.claims_fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Query"], resources=[f"{claims.table_arn}/index/by_claimant"]
            )
        )
        policies.grant(self.claims_fn, "dynamodb:GetItem")
        payments.grant(self.claims_fn, "dynamodb:PutItem")
        records.grant(self.claims_fn, "dynamodb:PutItem")  # append-only, like the audit log
        controls.grant(self.claims_fn, "dynamodb:GetItem")  # read only: an operator sets it
        audit_put(self.claims_fn)

        self.policy_fn = function(
            "PolicyAdmin", "policy_admin", env("POLICIES_TABLE", "AUDIT_TABLE")
        )
        policies.grant(self.policy_fn, "dynamodb:GetItem")
        audit_put(self.policy_fn)

        self.fraud_fn = function(
            "FraudSignals",
            "fraud_signals",
            env("CLAIMS_TABLE", "WATCHLIST_TABLE", "AUDIT_TABLE"),
        )
        self.fraud_fn.add_to_role_policy(  # Query on the by_claimant index only, not the table
            iam.PolicyStatement(
                actions=["dynamodb:Query"], resources=[f"{claims.table_arn}/index/by_claimant"]
            )
        )
        watchlist.grant(self.fraud_fn, "dynamodb:GetItem")
        audit_put(self.fraud_fn)

        self.valuation_fn = function("Valuation", "valuation")  # pure functions: no data access
        self.valuation_url = self.valuation_fn.add_function_url(
            auth_type=lambda_.FunctionUrlAuthType.AWS_IAM
        )

        self.interceptor_fn = function(
            "Interceptor",
            "gateway_interceptor",
            {"USER_POOL_ISSUER": issuer, "USER_CLIENT_ID": ui_client.user_pool_client_id},
        )

        # --- Gateway role -------------------------------------------------------------------
        gateway_arn_pattern = (
            f"arn:{self.partition}:bedrock-agentcore:{self.region}:{self.account}"
            f":gateway/{GATEWAY_NAME}-*"
        )
        engine = agentcore.CfnPolicyEngine(
            self, "PolicyEngine", name=ENGINE_NAME, description="ClaimCouncil Cedar policies"
        )
        role = iam.Role(
            self,
            "GatewayRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock-agentcore.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {"aws:SourceArn": gateway_arn_pattern},
                },
            ),
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunction"],
                resources=[
                    f.function_arn
                    for f in (
                        self.claims_fn,
                        self.policy_fn,
                        self.fraud_fn,
                        self.valuation_fn,
                        self.interceptor_fn,
                    )
                ],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["lambda:InvokeFunctionUrl"],
                resources=[self.valuation_fn.function_arn],
                conditions={"StringEquals": {"lambda:FunctionUrlAuthType": "AWS_IAM"}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=[
                    "bedrock-agentcore:AuthorizeAction",
                    "bedrock-agentcore:PartiallyAuthorizeActions",
                    "bedrock-agentcore:GetPolicyEngine",
                ],
                resources=[engine.attr_policy_engine_arn, gateway_arn_pattern],
            )
        )

        # --- Gateway ------------------------------------------------------------------------
        self.gateway = agentcore.CfnGateway(
            self,
            "Gateway",
            name=GATEWAY_NAME,
            description="ClaimCouncil MCP tools behind Cedar policy",
            role_arn=role.role_arn,
            protocol_type="MCP",
            authorizer_type="CUSTOM_JWT",
            authorizer_configuration=agentcore.CfnGateway.AuthorizerConfigurationProperty(
                custom_jwt_authorizer=agentcore.CfnGateway.CustomJWTAuthorizerConfigurationProperty(
                    discovery_url=f"{issuer}/.well-known/openid-configuration",
                    allowed_clients=[
                        orchestrator_client.user_pool_client_id,
                        fraud_client.user_pool_client_id,
                        adjudicator_client.user_pool_client_id,
                    ],
                    allowed_scopes=[GATEWAY_SCOPE],
                )
            ),
            protocol_configuration=agentcore.CfnGateway.GatewayProtocolConfigurationProperty(
                mcp=agentcore.CfnGateway.MCPGatewayConfigurationProperty(
                    search_type="SEMANTIC",
                    instructions="Insurance claim tools. Policy decides who may call what.",
                )
            ),
            policy_engine_configuration=agentcore.CfnGateway.GatewayPolicyEngineConfigurationProperty(
                arn=engine.attr_policy_engine_arn, mode="ENFORCE"
            ),
            interceptor_configurations=[
                agentcore.CfnGateway.GatewayInterceptorConfigurationProperty(
                    interception_points=["REQUEST"],
                    interceptor=agentcore.CfnGateway.InterceptorConfigurationProperty(
                        lambda_=agentcore.CfnGateway.LambdaInterceptorConfigurationProperty(
                            arn=self.interceptor_fn.function_arn
                        )
                    ),
                    input_configuration=agentcore.CfnGateway.InterceptorInputConfigurationProperty(
                        pass_request_headers=True
                    ),
                )
            ],
        )
        self.gateway.node.add_dependency(role)

        # --- Targets ------------------------------------------------------------------------
        iam_role_provider = agentcore.CfnGatewayTarget.CredentialProviderConfigurationProperty(
            credential_provider_type="GATEWAY_IAM_ROLE"
        )
        functions = {
            "claims-system": self.claims_fn,
            "policy-admin": self.policy_fn,
            "fraud-signals": self.fraud_fn,
        }
        self.targets: dict[str, agentcore.CfnGatewayTarget] = {}
        for name, fn in functions.items():
            self.targets[name] = agentcore.CfnGatewayTarget(
                self,
                f"Target-{name}",
                gateway_identifier=self.gateway.attr_gateway_identifier,
                name=name,
                description=f"{name} tools (Lambda)",
                credential_provider_configurations=[iam_role_provider],
                target_configuration=agentcore.CfnGatewayTarget.TargetConfigurationProperty(
                    mcp=agentcore.CfnGatewayTarget.McpTargetConfigurationProperty(
                        lambda_=agentcore.CfnGatewayTarget.McpLambdaTargetConfigurationProperty(
                            lambda_arn=fn.function_arn,
                            tool_schema=agentcore.CfnGatewayTarget.ToolSchemaProperty(
                                inline_payload=tool_definitions(
                                    name
                                )  # raw dicts reach jsii as maps: camelCase
                            ),
                        )
                    )
                ),
            )

        # Valuation: OpenAPI target -> Lambda function URL, called with the gateway role (SigV4).
        host = cdk.Fn.select(2, cdk.Fn.split("/", self.valuation_url.url))
        spec = yaml.safe_load((ROOT / "mcp_servers/valuation/openapi.yaml").read_text())
        spec["servers"] = [{"url": cdk.Fn.join("", ["https://", host])}]
        self.targets["valuation"] = agentcore.CfnGatewayTarget(
            self,
            "Target-valuation",
            gateway_identifier=self.gateway.attr_gateway_identifier,
            name="valuation",
            description="Valuation tools (OpenAPI over Lambda function URL, IAM auth)",
            credential_provider_configurations=[
                agentcore.CfnGatewayTarget.CredentialProviderConfigurationProperty(
                    credential_provider_type="GATEWAY_IAM_ROLE",
                    credential_provider=agentcore.CfnGatewayTarget.CredentialProviderProperty(
                        iam_credential_provider=agentcore.CfnGatewayTarget.IamCredentialProviderProperty(
                            service="lambda", region=self.region
                        )
                    ),
                )
            ],
            target_configuration=agentcore.CfnGatewayTarget.TargetConfigurationProperty(
                mcp=agentcore.CfnGatewayTarget.McpTargetConfigurationProperty(
                    open_api_schema=agentcore.CfnGatewayTarget.ApiSchemaConfigurationProperty(
                        inline_payload=self.to_json_string(spec)
                    )
                )
            ),
        )

        # --- Cedar policies (after the targets: the schema comes from them) ------------------
        values = {
            "GATEWAY_ARN": self.gateway.attr_gateway_arn,
            "ORCH_CLIENT": orchestrator_client.user_pool_client_id,
            "FRAUD_CLIENT": fraud_client.user_pool_client_id,
            "ADJUDICATOR_CLIENT": adjudicator_client.user_pool_client_id,
        }
        self.cedar_policies: list[agentcore.CfnPolicy] = []
        for name, statement in rendered(values).items():
            # AgentCore's analyzer reasons about principal *types*, so it flags "forbid unless
            # principal == <one client>" and condition-only forbids as "Overly Restrictive" (seen
            # at the first deploy, 2026-12-20). Schema checks still run; permits keep strict validation.
            is_forbid = any(line.lstrip().startswith("forbid") for line in statement.splitlines())
            policy = agentcore.CfnPolicy(
                self,
                f"Policy-{name}",
                name=name,
                validation_mode="IGNORE_ALL_FINDINGS" if is_forbid else None,
                policy_engine_id=engine.attr_policy_engine_id,
                definition=agentcore.CfnPolicy.PolicyDefinitionProperty(
                    cedar=agentcore.CfnPolicy.CedarPolicyProperty(statement=statement)
                ),
            )
            for target in self.targets.values():
                policy.node.add_dependency(target)
            self.cedar_policies.append(policy)

        cdk.CfnOutput(self, "GatewayUrl", value=self.gateway.attr_gateway_url)
        cdk.CfnOutput(self, "GatewayId", value=self.gateway.attr_gateway_identifier)

        cdk.Validations.of(self).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-IAM4",
                reason="AWSLambdaBasicExecutionRole (CloudWatch Logs write) on each tool Lambda.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-IAM5",
                reason="Wildcards: gateway ARN suffix is generated by AgentCore (name-*); "
                "DynamoDB index ARN and KMS data-key actions are scoped to one table/key.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-L1",
                reason="Runtime pinned to Python 3.12 to match the project interpreter and layer.",
            ),
        )
