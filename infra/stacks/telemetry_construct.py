"""CloudWatch vended telemetry for one AgentCore resource (Gateway or Memory): APPLICATION_LOGS to a
3-day log group and TRACES to X-Ray (which Transaction Search then stores in `aws/spans`).

Log groups under /aws/vendedlogs/ need no log resource policy for delivery. Everything is DESTROY.
The AgentCore docs list delivery sources for memory and gateway resources only; runtimes emit spans
themselves through ADOT (agents/shared/telemetry.py), so they need nothing here.
"""

import aws_cdk as cdk
from aws_cdk import aws_logs as logs
from constructs import Construct


class VendedTelemetry(Construct):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        name: str,
        resource_arn: str,
        traces_after: Construct | None = None,
    ) -> None:
        super().__init__(scope, construct_id)
        self.log_group = logs.LogGroup(
            self,
            "Logs",
            log_group_name=f"/aws/vendedlogs/claimcouncil/{name}",
            retention=logs.RetentionDays.THREE_DAYS,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        def pipe(kind: str, log_type: str, destination: logs.CfnDeliveryDestination) -> None:
            source = logs.CfnDeliverySource(
                self,
                f"{kind}Source",
                name=f"claimcouncil-{name}-{kind.lower()}",
                log_type=log_type,
                resource_arn=resource_arn,
            )
            delivery = logs.CfnDelivery(
                self,
                f"{kind}Delivery",
                delivery_source_name=source.name,
                delivery_destination_arn=destination.attr_arn,
            )
            delivery.add_dependency(source)
            delivery.add_dependency(destination)
            if log_type == "TRACES" and traces_after is not None:
                # An X-RAY delivery is refused until Transaction Search is on (live deploy, ADR 0006).
                delivery.node.add_dependency(traces_after)

        logs_destination = logs.CfnDeliveryDestination(
            self,
            "LogsDestination",
            name=f"claimcouncil-{name}-cwl",
            delivery_destination_type="CWL",
            destination_resource_arn=self.log_group.log_group_arn,
        )
        traces_destination = logs.CfnDeliveryDestination(
            self,
            "TracesDestination",
            name=f"claimcouncil-{name}-xray",
            delivery_destination_type="XRAY",
        )
        pipe("Logs", "APPLICATION_LOGS", logs_destination)
        pipe("Traces", "TRACES", traces_destination)
