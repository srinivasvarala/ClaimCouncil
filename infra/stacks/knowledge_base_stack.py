"""KnowledgeBaseStack: Bedrock Knowledge Base on the Aurora pgvector table + S3 data source.

Prerequisites (outside CDK, see scripts/aurora_setup.py): the table bedrock_integration.bedrock_kb
with HNSW and GIN full-text indexes. The cluster must be awake when this stack is created or
updated (scripts/warmup.py), because Bedrock validates database access at creation time.
"""

import aws_cdk as cdk
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_rds as rds
from aws_cdk import aws_s3 as s3
from constructs import Construct
from stacks.data_stack import DB_NAME

EMBED_MODEL = "amazon.titan-embed-text-v2:0"
RERANK_MODEL = "cohere.rerank-v3-5:0"
EMBED_DIM = 1024
TABLE = "bedrock_integration.bedrock_kb"
# About one clause per chunk: the first run with 1500/300 returned ~whole documents (recall saturated).
PARENT_TOKENS = 250
CHILD_TOKENS = 100


class KnowledgeBaseStack(cdk.Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        cluster: rds.IDatabaseCluster,
        db_secret_arn: str,
        docs_bucket: s3.IBucket,
        key: kms.IKey,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # --- Service role (least privilege; statements follow the AWS KB permissions guide) ---
        role = iam.Role(
            self,
            "KbRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={
                    "StringEquals": {"aws:SourceAccount": self.account},
                    "ArnLike": {
                        "aws:SourceArn": f"arn:aws:bedrock:{self.region}:{self.account}:knowledge-base/*"
                    },
                },
            ),
        )
        embed_arn = f"arn:aws:bedrock:{self.region}::foundation-model/{EMBED_MODEL}"
        role.add_to_policy(
            iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[embed_arn])
        )
        # Retrieval-time reranking runs as this role (Retrieve API with a reranking configuration).
        rerank_arn = f"arn:aws:bedrock:{self.region}::foundation-model/{RERANK_MODEL}"
        role.add_to_policy(
            iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[rerank_arn])
        )
        role.add_to_policy(iam.PolicyStatement(actions=["bedrock:Rerank"], resources=["*"]))
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:ListBucket"],
                resources=[docs_bucket.bucket_arn],
                conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"],
                resources=[docs_bucket.arn_for_objects("*")],
                conditions={"StringEquals": {"aws:ResourceAccount": self.account}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["kms:Decrypt"],
                resources=[key.key_arn],
                conditions={"StringEquals": {"kms:ViaService": f"s3.{self.region}.amazonaws.com"}},
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(actions=["rds:DescribeDBClusters"], resources=[cluster.cluster_arn])
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["rds-data:ExecuteStatement", "rds-data:BatchExecuteStatement"],
                resources=[cluster.cluster_arn],
            )
        )
        role.add_to_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"], resources=[db_secret_arn]
            )
        )

        # --- Knowledge Base ---
        self.kb = bedrock.CfnKnowledgeBase(
            self,
            "PolicyKb",
            name="claimcouncil-policy-kb",
            description="Synthetic HO-3 policy wording, endorsements, state notes, guidelines",
            role_arn=role.role_arn,
            knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
                type="VECTOR",
                vector_knowledge_base_configuration=bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                    embedding_model_arn=embed_arn,
                    embedding_model_configuration=bedrock.CfnKnowledgeBase.EmbeddingModelConfigurationProperty(
                        bedrock_embedding_model_configuration=bedrock.CfnKnowledgeBase.BedrockEmbeddingModelConfigurationProperty(
                            dimensions=EMBED_DIM, embedding_data_type="FLOAT32"
                        )
                    ),
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type="RDS",
                rds_configuration=bedrock.CfnKnowledgeBase.RdsConfigurationProperty(
                    resource_arn=cluster.cluster_arn,
                    credentials_secret_arn=db_secret_arn,
                    database_name=DB_NAME,
                    table_name=TABLE,
                    field_mapping=bedrock.CfnKnowledgeBase.RdsFieldMappingProperty(
                        primary_key_field="id",
                        vector_field="embedding",
                        text_field="chunks",
                        metadata_field="metadata",
                        custom_metadata_field="custom_metadata",
                    ),
                ),
            ),
        )
        self.kb.node.add_dependency(role)

        # Hierarchical chunking: small child chunks match precisely, parents give a little context.
        self.data_source = bedrock.CfnDataSource(
            self,
            "PolicyDocsSource",
            name="policy-docs-clauses",
            knowledge_base_id=self.kb.attr_knowledge_base_id,
            data_source_configuration=bedrock.CfnDataSource.DataSourceConfigurationProperty(
                type="S3",
                s3_configuration=bedrock.CfnDataSource.S3DataSourceConfigurationProperty(
                    bucket_arn=docs_bucket.bucket_arn
                ),
            ),
            vector_ingestion_configuration=bedrock.CfnDataSource.VectorIngestionConfigurationProperty(
                chunking_configuration=bedrock.CfnDataSource.ChunkingConfigurationProperty(
                    chunking_strategy="HIERARCHICAL",
                    hierarchical_chunking_configuration=bedrock.CfnDataSource.HierarchicalChunkingConfigurationProperty(
                        level_configurations=[
                            bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(
                                max_tokens=PARENT_TOKENS
                            ),
                            bedrock.CfnDataSource.HierarchicalChunkingLevelConfigurationProperty(
                                max_tokens=CHILD_TOKENS
                            ),
                        ],
                        overlap_tokens=20,
                    ),
                )
            ),
            # RETAIN: deleting a data source with DELETE needs the (possibly paused) database;
            # the vector rows are removed anyway when the Aurora cluster is destroyed.
            data_deletion_policy="RETAIN",
        )

        self.kb_role = role
        cdk.CfnOutput(self, "KnowledgeBaseId", value=self.kb.attr_knowledge_base_id)
        cdk.CfnOutput(self, "DataSourceId", value=self.data_source.attr_data_source_id)

        cdk.Validations.of(self).acknowledge(
            cdk.Acknowledgment(
                id="AwsSolutions-IAM5",
                reason="Wildcards: s3:GetObject on docs bucket objects; bedrock:Rerank does not support "
                "resource-level scoping (InvokeModel is scoped to the one rerank model).",
            )
        )
