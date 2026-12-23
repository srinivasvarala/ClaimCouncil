"""ObservabilityStack (spec 4.8, ADR 0006): span retention, Gateway telemetry and the ClaimCouncil
dashboard.

CloudWatch Transaction Search (X-Ray spans into the `aws/spans` log group, which AgentCore
Observability and Evaluations read) is an account-level setting turned on by
`scripts/transaction_search.py`, BEFORE this stack is deployed: it takes about five minutes to become
ACTIVE and the Gateway trace delivery below fails until then (found by deploying). Nothing here has an
hourly charge: span ingestion is billed per GB as CloudWatch Logs (3-day retention), the dashboard is
Logs Insights widgets (no custom metrics) and the first three dashboards are free.

Unverified (see ADR 0006): the span field names the dashboard queries use (`name`, `traceId`,
`durationNano`, `attributes.*`).
"""

from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_cloudwatch as cw
from aws_cdk import aws_iam as iam
from aws_cdk import custom_resources as cr
from constructs import Construct
from stacks.telemetry_construct import VendedTelemetry

SPANS_GROUP = "aws/spans"
QUERY_WINDOW = cdk.Duration.days(3)  # matches the log retention


def _sdk(service: str, action: str, parameters: dict[str, Any], physical: str, **extra: Any):
    return cr.AwsSdkCall(
        service=service,
        action=action,
        parameters=parameters,
        physical_resource_id=cr.PhysicalResourceId.of(physical),
        **extra,
    )


def _retention() -> cr.AwsSdkCall:
    # The group only exists once Transaction Search is on and has written spans; not-found is fine.
    return _sdk(
        "CloudWatchLogs",
        "putRetentionPolicy",
        {"logGroupName": SPANS_GROUP, "retentionInDays": 3},
        SPANS_GROUP,
        ignore_error_codes_matching="ResourceNotFoundException",
    )


class ObservabilityStack(cdk.Stack):
    def __init__(
        self, scope: Construct, construct_id: str, *, gateway_arn: str, **kwargs: Any
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Transaction Search itself is turned on by scripts/transaction_search.py (an account-level
        # setting that takes ~5 minutes to become ACTIVE; a custom resource cannot wait for it, and the
        # trace delivery below needs it ACTIVE). Run it BEFORE deploying this stack.

        # Retention (3 days) on the spans group Transaction Search creates; deleted with the stack (run
        # `scripts.transaction_search --off` first at teardown).
        spans_arn = f"arn:aws:logs:{self.region}:{self.account}:log-group:{SPANS_GROUP}"
        cr.AwsCustomResource(
            self,
            "SpansRetention",
            install_latest_aws_sdk=False,
            on_create=_retention(),
            on_update=_retention(),
            # no on_delete: Transaction Search owns the group (it outlives this stack; its 3-day
            # retention keeps it nearly free). `scripts.transaction_search --off` stops new spans.
            policy=cr.AwsCustomResourcePolicy.from_statements(
                [
                    iam.PolicyStatement(
                        actions=["logs:PutRetentionPolicy"],
                        resources=[spans_arn, f"{spans_arn}:*"],
                    )
                ]
            ),
        )

        # --- Gateway telemetry (vended) -----------------------------------------------------
        VendedTelemetry(
            self,
            "GatewayTelemetry",
            name="gateway",
            resource_arn=gateway_arn,
        )

        cdk.Validations.of(self).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-IAM5",
                reason="Transaction Search settings (X-Ray destination, indexing rule, log resource "
                "policies) are account-level and do not support resource scoping.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-IAM4",
                reason="CDK's AwsCustomResource Lambda uses AWSLambdaBasicExecutionRole; CDK's code.",
            ),
            cdk.Acknowledgment(
                id="AwsSolutions-L1",
                reason="The runtime of CDK's built-in AwsCustomResource Lambda is chosen by CDK.",
            ),
        )


def _lines(query: str) -> list[str]:
    """CDK joins `query_lines` with a leading `| ` on each, so a pipe of our own would double it and
    CloudWatch rejects the whole query."""
    return [line.strip().removeprefix("|").strip() for line in query.strip().splitlines()]


def build_dashboard(scope: Construct, log_group_names: list[str]) -> cw.Dashboard:
    """The ClaimCouncil dashboard: Logs Insights widgets over the runtime log groups, where AgentCore
    Runtime writes the ADOT spans (stream `spans`; verified live: `aws/spans` stays empty for
    Runtime). No custom metrics, so no metric charges; the first three dashboards are free."""

    def table(title: str, query: str, width: int = 12) -> cw.LogQueryWidget:
        return cw.LogQueryWidget(
            title=title,
            log_group_names=log_group_names,
            query_lines=_lines(query),
            view=cw.LogQueryVisualizationType.TABLE,
            width=width,
            height=6,
        )

    def series(title: str, query: str, width: int = 12) -> cw.LogQueryWidget:
        return cw.LogQueryWidget(
            title=title,
            log_group_names=log_group_names,
            query_lines=_lines(query),
            view=cw.LogQueryVisualizationType.BAR,
            width=width,
            height=6,
        )

    return cw.Dashboard(
        scope,
        "Dashboard",
        dashboard_name="ClaimCouncil",
        default_interval=QUERY_WINDOW,
        widgets=[
            [
                cw.TextWidget(
                    markdown="**ClaimCouncil** | one trace per request. Costs are estimates "
                    "from list prices. Spans hold ids, codes and numbers only (never claim text).",
                    width=24,
                    height=2,
                )
            ],
            [
                table(
                    "Cost per request (USD, estimated)",
                    """
                    filter ispresent(attributes.cost.usd)
                    | stats sum(attributes.cost.usd) as usd, sum(attributes.tokens.in) as tokens_in, sum(attributes.tokens.out) as tokens_out by traceId
                    | sort usd desc
                    | limit 25
                    """,
                ),
                series(
                    "Decision distribution",
                    """
                    filter name = 'claim.request' and ispresent(attributes.decision.value)
                    | stats count() as requests by attributes.decision.value
                    """,
                ),
            ],
            [
                series(
                    "Escalations over time",
                    """
                    filter name = 'claim.request' and attributes.decision.value = 'ESCALATE'
                    | stats count() as escalations by bin(1h)
                    """,
                ),
                series(
                    "Guardrail interventions over time",
                    """
                    filter name = 'guardrail.apply' and attributes.guardrail.action = 'GUARDRAIL_INTERVENED'
                    | stats count() as interventions by bin(1h)
                    """,
                ),
            ],
            [
                table(
                    "Cedar / tool denials",
                    """
                    filter attributes.policy.decision = 'deny'
                    | stats count() as denials by attributes.tool.name, attributes.policy.source
                    | sort denials desc
                    """,
                ),
                table(
                    "p95 latency per graph node (ms)",
                    """
                    filter name like /^node\\./
                    | stats pct(durationNano / 1000000, 95) as p95_ms, count() as runs by name
                    | sort p95_ms desc
                    """,
                ),
            ],
            [
                series(
                    "Feedback (thumbs up/down) over time",
                    """
                    filter name = 'claim.feedback'
                    | stats count() as votes by bin(1h), attributes.feedback.value
                    """,
                ),
                table(
                    "Thumbs-down reasons",
                    """
                    filter name = 'claim.feedback' and attributes.feedback.value = 'down'
                    | stats count() as votes by attributes.feedback.reason
                    | sort votes desc
                    """,
                ),
            ],
        ],
    )
