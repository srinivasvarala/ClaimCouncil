"""Create the Bedrock KB vector table and indexes in Aurora via the RDS Data API.

Retries with backoff because a paused (0 ACU) cluster takes ~15-30 s to resume. Logs what the
Data API does on a cold start so the behavior is documented (see docs/adr/0002).
Usage: AWS_PROFILE=claimcouncil uv run python scripts/aurora_setup.py
"""

import sys
import time

import boto3
from botocore.exceptions import ClientError

STACK = "ClaimCouncil-Data"
DIM = 1024  # Titan Text Embeddings v2
SQL = [
    "CREATE EXTENSION IF NOT EXISTS vector",
    "CREATE SCHEMA IF NOT EXISTS bedrock_integration",
    f"""CREATE TABLE IF NOT EXISTS bedrock_integration.bedrock_kb (
        id uuid PRIMARY KEY, embedding vector({DIM}), chunks text, metadata json,
        custom_metadata jsonb)""",
    (
        "CREATE INDEX IF NOT EXISTS bedrock_kb_embedding_idx ON bedrock_integration.bedrock_kb "
        "USING hnsw (embedding vector_cosine_ops) WITH (ef_construction=256)"
    ),
    (
        "CREATE INDEX IF NOT EXISTS bedrock_kb_chunks_fts_idx ON bedrock_integration.bedrock_kb "
        "USING gin (to_tsvector('english', chunks))"
    ),
    (
        "CREATE INDEX IF NOT EXISTS bedrock_kb_custom_metadata_idx ON bedrock_integration.bedrock_kb "
        "USING gin (custom_metadata)"
    ),
]


def outputs() -> dict[str, str]:
    cf = boto3.client("cloudformation")
    out = cf.describe_stacks(StackName=STACK)["Stacks"][0]["Outputs"]
    return {o["OutputKey"]: o["OutputValue"] for o in out}


def execute(client, cluster_arn: str, secret_arn: str, db: str, sql: str):
    start = time.time()
    for attempt in range(1, 9):
        try:
            res = client.execute_statement(
                resourceArn=cluster_arn, secretArn=secret_arn, database=db, sql=sql
            )
            print(f"  ok after {time.time() - start:.1f}s (attempt {attempt})")
            return res
        except ClientError as e:
            code = e.response["Error"]["Code"]
            print(f"  attempt {attempt}: {code}: {e.response['Error']['Message'][:120]}")
            time.sleep(min(5 * attempt, 30))
    raise SystemExit("gave up")


def main() -> None:
    o = outputs()
    rds = boto3.client("rds")
    cid = o["ClusterIdentifier"]
    cluster = rds.describe_db_clusters(DBClusterIdentifier=cid)["DBClusters"][0]
    cluster_arn, secret_arn, db = cluster["DBClusterArn"], o["DbSecretArn"], o["DbName"]
    print("cluster status:", cluster["Status"])
    client = boto3.client("rds-data")
    for sql in SQL:
        print(sql.split("(")[0].strip()[:70])
        execute(client, cluster_arn, secret_arn, db, sql)
    res = execute(
        client,
        cluster_arn,
        secret_arn,
        db,
        "SELECT extversion FROM pg_extension WHERE extname='vector'",
    )
    print("pgvector version:", res["records"][0][0]["stringValue"])


if __name__ == "__main__":
    sys.exit(main())
