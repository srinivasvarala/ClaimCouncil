"""CloudFormation custom resource: an AgentCore Identity OAuth2 credential provider for one Cognito
M2M client, created WITHOUT the client secret ever passing through CloudFormation.

CloudFormation records resolved resource properties in stack events (kept for 90 days), so a secret
passed as a property is readable by anyone who can describe stack events. Here the template carries
only ids; this function reads the secret from Cognito itself and hands it straight to AgentCore.
It never logs the event, the secret or the API responses.
"""

import boto3
from botocore.exceptions import ClientError


def handler(event, _context):
    props = event["ResourceProperties"]
    name = props["Name"]
    control = boto3.client("bedrock-agentcore-control")
    kind = event["RequestType"]

    if kind == "Delete":
        try:
            control.delete_oauth2_credential_provider(name=event["PhysicalResourceId"])
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
        return {"PhysicalResourceId": event["PhysicalResourceId"]}

    secret = boto3.client("cognito-idp").describe_user_pool_client(
        UserPoolId=props["UserPoolId"], ClientId=props["ClientId"]
    )["UserPoolClient"]["ClientSecret"]
    args = {
        "name": name,
        "credentialProviderVendor": "CustomOauth2",
        "oauth2ProviderConfigInput": {
            "customOauth2ProviderConfig": {
                "oauthDiscovery": {"discoveryUrl": props["DiscoveryUrl"]},
                "clientId": props["ClientId"],
                "clientSecret": secret,
            }
        },
    }
    if kind == "Create":
        control.create_oauth2_credential_provider(**args)
    else:
        control.update_oauth2_credential_provider(**args)
    return {"PhysicalResourceId": name}
