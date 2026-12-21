"""Turn CloudWatch Transaction Search on or off (spec 4.8, ADR 0006). Idempotent.

    uv run python -m scripts.transaction_search          # on: spans land in the aws/spans log group
    uv run python -m scripts.transaction_search --off    # back to the X-Ray default (do this at teardown)

An ACCOUNT-and-region setting, so it is a script and not a CDK resource: a live deploy showed the
destination takes about five minutes to become ACTIVE, and resources that need it (the Gateway trace
delivery) fail until then, which a CloudFormation custom resource cannot wait out. Indexing stays at
the free 1%. Needs admin-level permissions (logs resource policy, X-Ray settings, Application
Signals service-linked role).
"""

import argparse
import json
import sys
import time
from typing import Any

import boto3

from agents.shared import config

POLICY_NAME = "ClaimCouncilTransactionSearch"
INDEXING_PERCENT = 1
WAIT_SECONDS = 600


def policy_document(region: str, account: str) -> str:
    groups = ("aws/spans", "/aws/application-signals/data")
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "TransactionSearchXRayAccess",
                    "Effect": "Allow",
                    "Principal": {"Service": "xray.amazonaws.com"},
                    "Action": "logs:PutLogEvents",
                    "Resource": [
                        f"arn:aws:logs:{region}:{account}:log-group:{g}:*" for g in groups
                    ],
                    "Condition": {
                        "ArnLike": {"aws:SourceArn": f"arn:aws:xray:{region}:{account}:*"},
                        "StringEquals": {"aws:SourceAccount": account},
                    },
                }
            ],
        }
    )


def wait_active(xray: Any, want: str, *, seconds: int = WAIT_SECONDS, sleep: float = 15) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        cur = xray.get_trace_segment_destination()
        print(f"  destination {cur['Destination']} {cur['Status']}", file=sys.stderr)
        if cur["Destination"] == want and cur["Status"] == "ACTIVE":
            return True
        time.sleep(sleep)
    return False


def enable(logs: Any, xray: Any, region: str, account: str) -> bool:
    logs.put_resource_policy(
        policyName=POLICY_NAME, policyDocument=policy_document(region, account)
    )
    if xray.get_trace_segment_destination()["Destination"] != "CloudWatchLogs":
        xray.update_trace_segment_destination(Destination="CloudWatchLogs")
    ok = wait_active(xray, "CloudWatchLogs")
    if ok:
        xray.update_indexing_rule(
            Name="Default",
            Rule={"Probabilistic": {"DesiredSamplingPercentage": INDEXING_PERCENT}},
        )
    return ok


def disable(logs: Any, xray: Any) -> bool:
    if xray.get_trace_segment_destination()["Destination"] != "XRay":
        xray.update_trace_segment_destination(Destination="XRay")
    ok = wait_active(xray, "XRay")
    try:
        logs.delete_resource_policy(policyName=POLICY_NAME)
    except logs.exceptions.ResourceNotFoundException:
        pass
    return ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.transaction_search")
    ap.add_argument("--off", action="store_true", help="restore the X-Ray default")
    args = ap.parse_args(argv)
    region = config.region()
    session = boto3.Session(region_name=region)
    account = session.client("sts").get_caller_identity()["Account"]
    logs, xray = session.client("logs"), session.client("xray")
    ok = disable(logs, xray) if args.off else enable(logs, xray, region, account)
    print("Transaction Search " + ("off" if args.off else "on") if ok else "timed out waiting")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
