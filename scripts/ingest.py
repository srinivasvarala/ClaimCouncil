"""Upload the policy corpus to S3, wake the database, and run a KB ingestion job.

Usage: AWS_PROFILE=claimcouncil uv run python -m scripts.ingest
"""

import argparse
import time
from pathlib import Path

import boto3

from scripts.warmup import warm

CORPUS = Path(__file__).resolve().parent.parent / "data" / "corpus"


def stack_outputs(name: str) -> dict[str, str]:
    cf = boto3.client("cloudformation")
    outs = cf.describe_stacks(StackName=name)["Stacks"][0]["Outputs"]
    return {o["OutputKey"]: o["OutputValue"] for o in outs}


def upload(bucket: str) -> int:
    s3, n = boto3.client("s3"), 0
    wanted = set()
    for f in sorted(CORPUS.rglob("*")):
        if f.is_file():
            key = f.relative_to(CORPUS).as_posix()
            wanted.add(key)
            s3.upload_file(str(f), bucket, key)
            n += 1
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):  # drop stale files
        for obj in page.get("Contents", []):
            if obj["Key"] not in wanted:
                s3.delete_object(Bucket=bucket, Key=obj["Key"])
    return n


def reset_vectors(data: dict[str, str]) -> None:
    """Delete all chunks (needed after replacing the data source, whose rows are RETAINed)."""
    arn = boto3.client("rds").describe_db_clusters(DBClusterIdentifier=data["ClusterIdentifier"])[
        "DBClusters"
    ][0]["DBClusterArn"]
    boto3.client("rds-data").execute_statement(
        resourceArn=arn,
        secretArn=data["DbSecretArn"],
        database=data["DbName"],
        sql="TRUNCATE TABLE bedrock_integration.bedrock_kb",
    )
    print("vector table cleared")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--reset", action="store_true", help="truncate the vector table before ingesting"
    )
    args = ap.parse_args()
    data, kb = stack_outputs("ClaimCouncil-Data"), stack_outputs("ClaimCouncil-KnowledgeBase")
    print(f"uploaded {upload(data['PolicyDocsBucket'])} files")
    print(f"database ready after {warm():.1f}s")
    if args.reset:
        reset_vectors(data)
    agent = boto3.client("bedrock-agent")
    job = agent.start_ingestion_job(
        knowledgeBaseId=kb["KnowledgeBaseId"], dataSourceId=kb["DataSourceId"]
    )["ingestionJob"]
    while job["status"] in ("STARTING", "IN_PROGRESS"):
        time.sleep(5)
        job = agent.get_ingestion_job(
            knowledgeBaseId=kb["KnowledgeBaseId"],
            dataSourceId=kb["DataSourceId"],
            ingestionJobId=job["ingestionJobId"],
        )["ingestionJob"]
    print("status:", job["status"], job.get("statistics", {}), job.get("failureReasons", ""))


if __name__ == "__main__":
    main()
