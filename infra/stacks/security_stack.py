"""SecurityStack: KMS key, Cognito (users + agent M2M clients), cost budget.

Guardrails are added in Phase 5.
"""

import os

import aws_cdk as cdk
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_cognito as cognito
from aws_cdk import aws_kms as kms
from constructs import Construct

GROUPS = {
    "claimant": "Files claims; sees only their own",
    "adjuster": "Reviews agent output and traces",
    "senior_adjuster": "Approves escalated / high-value payments",
    "siu": "Special investigations; may see fraud signals",
}
BUDGET_USD = 20


class SecurityStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.key = kms.Key(
            self,
            "DataKey",
            alias="alias/claimcouncil",
            enable_key_rotation=True,
            pending_window=cdk.Duration.days(7),
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        # --- Cognito: human users -------------------------------------------------
        self.user_pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name="claimcouncil-users",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(email=True),
            standard_attributes=cognito.StandardAttributes(
                email=cognito.StandardAttribute(required=True, mutable=False)
            ),
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
            ),
            mfa=cognito.Mfa.OPTIONAL,
            mfa_second_factor=cognito.MfaSecondFactor(otp=True, sms=False),
            account_recovery=cognito.AccountRecovery.EMAIL_ONLY,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )
        for name, desc in GROUPS.items():
            cognito.CfnUserPoolGroup(
                self,
                f"Group-{name}",
                user_pool_id=self.user_pool.user_pool_id,
                group_name=name,
                description=desc,
            )

        # Domain prefix must be unique per region; derive it from the stack id (no account id).
        suffix = cdk.Fn.select(2, cdk.Fn.split("/", self.stack_id))
        suffix = cdk.Fn.select(4, cdk.Fn.split("-", suffix))
        self.domain = self.user_pool.add_domain(
            "Domain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"claimcouncil-{suffix}"),
        )

        # --- Resource server + scopes for agent-to-agent / agent-to-gateway auth ---
        invoke_gateway = cognito.ResourceServerScope(
            scope_name="gateway.invoke", scope_description="Call tools through AgentCore Gateway"
        )
        invoke_a2a = cognito.ResourceServerScope(
            scope_name="a2a.invoke", scope_description="Call the fraud agent over A2A"
        )
        self.resource_server = self.user_pool.add_resource_server(
            "AgentApi", identifier="claimcouncil", scopes=[invoke_gateway, invoke_a2a]
        )

        # --- App clients ---------------------------------------------------------
        self.ui_client = self.user_pool.add_client(
            "UiClient",
            user_pool_client_name="claimcouncil-ui",
            generate_secret=False,
            # admin_user_password is IAM-gated (AdminInitiateAuth); used only by scripts/gateway_smoke.py.
            auth_flows=cognito.AuthFlow(user_srp=True, admin_user_password=True),
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL],
                callback_urls=["http://localhost:8501/"],
                logout_urls=["http://localhost:8501/"],
            ),
            access_token_validity=cdk.Duration.hours(1),
            prevent_user_existence_errors=True,
        )
        self.orchestrator_client = self._m2m_client(
            "OrchestratorClient",
            "claimcouncil-orchestrator-m2m",
            [
                cognito.OAuthScope.resource_server(self.resource_server, invoke_gateway),
                cognito.OAuthScope.resource_server(self.resource_server, invoke_a2a),
            ],
        )
        # Decision writer: used only by deterministic adjudication code, never in an LLM tool loop.
        self.adjudicator_client = self._m2m_client(
            "AdjudicatorClient",
            "claimcouncil-adjudicator-m2m",
            [cognito.OAuthScope.resource_server(self.resource_server, invoke_gateway)],
        )
        self.fraud_client = self._m2m_client(
            "FraudClient",
            "claimcouncil-fraud-m2m",
            [cognito.OAuthScope.resource_server(self.resource_server, invoke_gateway)],
        )

        # --- Budget alarm (email from env so it never lands in git) --------------
        email = os.environ.get("BUDGET_EMAIL")
        if email:
            budgets.CfnBudget(
                self,
                "MonthlyBudget",
                budget=budgets.CfnBudget.BudgetDataProperty(
                    budget_name="claimcouncil-monthly",
                    budget_type="COST",
                    time_unit="MONTHLY",
                    budget_limit=budgets.CfnBudget.SpendProperty(amount=BUDGET_USD, unit="USD"),
                ),
                notifications_with_subscribers=[
                    budgets.CfnBudget.NotificationWithSubscribersProperty(
                        notification=budgets.CfnBudget.NotificationProperty(
                            notification_type=ntype,
                            comparison_operator="GREATER_THAN",
                            threshold=threshold,
                            threshold_type="PERCENTAGE",
                        ),
                        subscribers=[
                            budgets.CfnBudget.SubscriberProperty(
                                subscription_type="EMAIL", address=email
                            )
                        ],
                    )
                    for ntype, threshold in (("ACTUAL", 50), ("ACTUAL", 100), ("FORECASTED", 100))
                ],
            )

        cdk.CfnOutput(self, "UserPoolId", value=self.user_pool.user_pool_id)
        cdk.CfnOutput(self, "UiClientId", value=self.ui_client.user_pool_client_id)
        cdk.CfnOutput(self, "CognitoDomain", value=self.domain.domain_name)
        cdk.CfnOutput(self, "KmsKeyArn", value=self.key.key_arn)

        cdk.Validations.of(self.user_pool).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-COG2",
                reason="POC: MFA is optional (TOTP available); enforced MFA is out of scope.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-COG8",
                reason="Plus tier is a paid add-on; not used for the POC.",
            ),
        )

    def _m2m_client(self, cid: str, name: str, scopes) -> cognito.UserPoolClient:
        return self.user_pool.add_client(
            cid,
            user_pool_client_name=name,
            generate_secret=True,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(client_credentials=True), scopes=scopes
            ),
            access_token_validity=cdk.Duration.hours(1),
        )
