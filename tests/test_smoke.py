import importlib


def test_infra_importable():
    assert importlib.import_module("aws_cdk.aws_bedrockagentcore").CfnRuntime
