# ADR 0001: Use AgentCore L1 (Cfn*) constructs in aws-cdk-lib

Date: 2026-12-19. Status: accepted.

## Context
We need Runtime, Gateway, Memory, Policy (Cedar), Evaluations and Identity under IaC.

## Decision
`aws-cdk-lib` 2.279.0 ships L1 constructs for all of these (`CfnRuntime`, `CfnGateway`, `CfnGatewayTarget`, `CfnMemory`, `CfnPolicyEngine`, `CfnPolicy`, `CfnEvaluator`, `CfnOnlineEvaluationConfig`, `CfnWorkloadIdentity`). Use them directly. Write thin in-repo wrappers where we want defaults (tags, log retention, least-privilege roles). No custom resources unless a property is missing.

## Consequences
Verbose but fully declarative and covered by `cdk destroy`. Revisit if the alpha L2 package becomes stable.
