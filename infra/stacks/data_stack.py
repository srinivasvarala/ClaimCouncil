"""DataStack: S3, DynamoDB (on-demand), Aurora Serverless v2 PostgreSQL (pgvector) for the KB.

Cost design: no NAT, isolated subnets only, Aurora min 0 ACU (auto-pause), DynamoDB on-demand.
"""

import aws_cdk as cdk
from aws_cdk import aws_dynamodb as ddb
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_kms as kms
from aws_cdk import aws_logs as logs
from aws_cdk import aws_rds as rds
from aws_cdk import aws_s3 as s3
from constructs import Construct

DB_NAME = "claimcouncil"


class DataStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, *, key: kms.IKey, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # --- S3 -------------------------------------------------------------------
        def bucket(cid: str) -> s3.Bucket:
            return s3.Bucket(
                self,
                cid,
                encryption=s3.BucketEncryption.KMS,
                encryption_key=key,
                bucket_key_enabled=True,
                block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
                enforce_ssl=True,
                removal_policy=cdk.RemovalPolicy.DESTROY,
                auto_delete_objects=True,
            )

        self.policy_docs = bucket("PolicyDocs")  # KB source (policy wordings + .metadata.json)
        self.attachments = bucket("Attachments")  # claim photos / invoices (synthetic)

        # --- DynamoDB (on-demand) -----------------------------------------------
        def table(cid: str, name: str, pk: str, sk: str | None = None) -> ddb.Table:
            return ddb.Table(
                self,
                cid,
                table_name=f"claimcouncil-{name}",
                partition_key=ddb.Attribute(name=pk, type=ddb.AttributeType.STRING),
                sort_key=ddb.Attribute(name=sk, type=ddb.AttributeType.STRING) if sk else None,
                billing_mode=ddb.BillingMode.PAY_PER_REQUEST,
                encryption=ddb.TableEncryption.CUSTOMER_MANAGED,
                encryption_key=key,
                removal_policy=cdk.RemovalPolicy.DESTROY,
            )

        self.policies = table("Policies", "policies", "policy_id")
        self.claims = table("Claims", "claims", "claim_id")
        self.claims.add_global_secondary_index(
            index_name="by_claimant",
            partition_key=ddb.Attribute(name="claimant_sub", type=ddb.AttributeType.STRING),
            sort_key=ddb.Attribute(name="claim_id", type=ddb.AttributeType.STRING),
        )
        self.payments = table("Payments", "payments", "claim_id")
        self.audit_log = table("AuditLog", "audit-log", "claim_id", "ts_seq")  # append-only by IAM
        self.watchlist = table("Watchlist", "vendor-watchlist", "vendor_id")
        # Decision records (ADR 0009): written with PutItem only, never updated or deleted by a role.
        self.records = table("DecisionRecords", "decision-records", "claim_id", "seq")
        self.controls = table("Controls", "controls", "control_id")  # autonomy setting (ADR 0010)

        # --- Aurora Serverless v2 PostgreSQL (KB vector store) -------------------
        # Isolated subnets, no NAT gateway. Access is via the RDS Data API only.
        self.vpc = ec2.Vpc(
            self,
            "Vpc",
            max_azs=2,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="isolated", subnet_type=ec2.SubnetType.PRIVATE_ISOLATED, cidr_mask=24
                )
            ],
        )
        self.cluster = rds.DatabaseCluster(
            self,
            "KbCluster",
            engine=rds.DatabaseClusterEngine.aurora_postgres(
                version=rds.AuroraPostgresEngineVersion.VER_16_13
            ),
            writer=rds.ClusterInstance.serverless_v2("writer"),
            serverless_v2_min_capacity=0,
            serverless_v2_max_capacity=2,
            serverless_v2_auto_pause_duration=cdk.Duration.minutes(5),
            enable_data_api=True,
            default_database_name=DB_NAME,
            credentials=rds.Credentials.from_generated_secret("clusteradmin"),
            vpc=self.vpc,
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PRIVATE_ISOLATED),
            storage_encrypted=True,
            storage_encryption_key=key,
            backup=rds.BackupProps(retention=cdk.Duration.days(1)),
            cloudwatch_logs_exports=["postgresql"],
            cloudwatch_logs_retention=logs.RetentionDays.THREE_DAYS,
            deletion_protection=False,
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        cdk.CfnOutput(self, "PolicyDocsBucket", value=self.policy_docs.bucket_name)
        cdk.CfnOutput(self, "AttachmentsBucket", value=self.attachments.bucket_name)
        cdk.CfnOutput(self, "ClusterIdentifier", value=self.cluster.cluster_identifier)
        cdk.CfnOutput(self, "DbSecretArn", value=self.cluster.secret.secret_arn)  # type: ignore[union-attr]
        cdk.CfnOutput(self, "DbName", value=DB_NAME)

        # POC acknowledgements (reasons recorded for the portfolio reviewer).
        ack = [
            ("AwsSolutions-S1", "POC: no S3 server access logging; synthetic data only."),
            ("AwsSolutions-DDB3", "POC: point-in-time recovery off; data is re-seedable."),
            ("AwsSolutions-RDS3", "POC: single writer, no Multi-AZ, to keep cost minimal."),
            (
                "AwsSolutions-RDS6",
                "KB uses the Data API with a Secrets Manager credential, not IAM auth.",
            ),
            ("AwsSolutions-RDS10", "POC: deletion protection off so `make destroy` works."),
            (
                "AwsSolutions-RDS11",
                "Cluster is in isolated subnets with no ingress; default port is fine.",
            ),
            (
                "AwsSolutions-SMG4",
                "POC: DB secret rotation not configured; cluster is short-lived.",
            ),
            ("AwsSolutions-VPC7", "POC: no VPC flow logs; isolated subnets, no ingress or egress."),
            ("AwsSolutions-L1", "auto-delete-objects helper Lambda is CDK-managed."),
            ("AwsSolutions-IAM4", "CDK-managed helper roles use AWS managed policies."),
            ("AwsSolutions-IAM5", "CDK-managed helper roles use wildcard grants."),
        ]
        cdk.Validations.of(self).acknowledge(*[cdk.Acknowledgment(id=i, reason=r) for i, r in ack])
