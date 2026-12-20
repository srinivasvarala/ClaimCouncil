"""Wake the Aurora cluster (auto-paused at 0 ACU) and wait until the Data API answers.

Run before KB deploy/ingest/retrieval evals. Usage: AWS_PROFILE=claimcouncil uv run python -m scripts.warmup
"""

import time

import boto3
from botocore.exceptions import ClientError


def warm(timeout_s: int = 180) -> float:
    cf, rds = boto3.client("cloudformation"), boto3.client("rds")
    out = {
        o["OutputKey"]: o["OutputValue"]
        for o in cf.describe_stacks(StackName="ClaimCouncil-Data")["Stacks"][0]["Outputs"]
    }
    arn = rds.describe_db_clusters(DBClusterIdentifier=out["ClusterIdentifier"])["DBClusters"][0][
        "DBClusterArn"
    ]
    client = boto3.client("rds-data")
    start = time.time()
    while time.time() - start < timeout_s:
        try:
            client.execute_statement(
                resourceArn=arn,
                secretArn=out["DbSecretArn"],
                database=out["DbName"],
                sql="SELECT 1",
            )
            return time.time() - start
        except ClientError as e:
            if e.response["Error"]["Code"] != "DatabaseResumingException":
                raise
            time.sleep(5)
    raise TimeoutError("Aurora did not resume in time")


if __name__ == "__main__":
    print(f"database ready after {warm():.1f}s")
