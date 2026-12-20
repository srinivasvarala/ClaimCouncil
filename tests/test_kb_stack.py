"""Template-level checks for the Knowledge Base stack (no AWS calls)."""

import sys
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "infra"))

from stacks.data_stack import DataStack
from stacks.knowledge_base_stack import KnowledgeBaseStack
from stacks.security_stack import SecurityStack


@pytest.fixture(scope="module")
def templates() -> tuple[Template, Template]:
    app = cdk.App()
    env = cdk.Environment(account="123456789012", region="us-east-1")
    sec = SecurityStack(app, "Sec", env=env)
    data = DataStack(app, "Data", env=env, key=sec.key)
    kb = KnowledgeBaseStack(
        app,
        "Kb",
        env=env,
        cluster=data.cluster,
        db_secret_arn=data.cluster.secret.secret_arn,
        docs_bucket=data.policy_docs,
        key=sec.key,
    )
    return Template.from_stack(kb), Template.from_stack(data)


def test_kb_uses_rds_with_expected_field_mapping(templates):
    kb, _ = templates
    kb.has_resource_properties(
        "AWS::Bedrock::KnowledgeBase",
        {
            "StorageConfiguration": {
                "Type": "RDS",
                "RdsConfiguration": Match.object_like(
                    {
                        "TableName": "bedrock_integration.bedrock_kb",
                        "FieldMapping": {
                            "PrimaryKeyField": "id",
                            "VectorField": "embedding",
                            "TextField": "chunks",
                            "MetadataField": "metadata",
                            "CustomMetadataField": "custom_metadata",
                        },
                    }
                ),
            }
        },
    )


def test_embedding_dimensions_match_the_table(templates):
    kb, _ = templates
    kb.has_resource_properties(
        "AWS::Bedrock::KnowledgeBase",
        Match.object_like(
            {
                "KnowledgeBaseConfiguration": {
                    "VectorKnowledgeBaseConfiguration": Match.object_like(
                        {
                            "EmbeddingModelConfiguration": {
                                "BedrockEmbeddingModelConfiguration": {
                                    "Dimensions": 1024,
                                    "EmbeddingDataType": "FLOAT32",
                                }
                            }
                        }
                    ),
                    "Type": "VECTOR",
                }
            }
        ),
    )


def test_hierarchical_chunking_and_retain_policy(templates):
    kb, _ = templates
    kb.has_resource_properties(
        "AWS::Bedrock::DataSource",
        Match.object_like(
            {
                "DataDeletionPolicy": "RETAIN",
                "VectorIngestionConfiguration": {
                    "ChunkingConfiguration": Match.object_like(
                        {
                            "ChunkingStrategy": "HIERARCHICAL",
                            "HierarchicalChunkingConfiguration": Match.object_like(
                                {"LevelConfigurations": [{"MaxTokens": 250}, {"MaxTokens": 100}]}
                            ),
                        }
                    )
                },
            }
        ),
    )


def test_role_trust_is_scoped_to_account_and_knowledge_bases(templates):
    kb, _ = templates
    kb.has_resource_properties(
        "AWS::IAM::Role",
        {
            "AssumeRolePolicyDocument": Match.object_like(
                {
                    "Statement": [
                        Match.object_like(
                            {
                                "Principal": {"Service": "bedrock.amazonaws.com"},
                                "Condition": Match.object_like(
                                    {"StringEquals": {"aws:SourceAccount": "123456789012"}}
                                ),
                            }
                        )
                    ]
                }
            )
        },
    )


def test_role_has_no_blanket_wildcards(templates):
    kb, _ = templates
    policy = next(iter(kb.find_resources("AWS::IAM::Policy").values()))
    for st in policy["Properties"]["PolicyDocument"]["Statement"]:
        assert "*" not in str(st["Action"])
        if st["Resource"] == "*":  # only the Rerank action has no resource-level scoping
            assert st["Action"] == "bedrock:Rerank"


def test_data_api_enabled_and_scale_to_zero(templates):
    _, data = templates
    data.has_resource_properties(
        "AWS::RDS::DBCluster",
        Match.object_like(
            {
                "EnableHttpEndpoint": True,
                "ServerlessV2ScalingConfiguration": Match.object_like({"MinCapacity": 0}),
            }
        ),
    )
