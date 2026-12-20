# ClaimCouncil

**Governed Multi-Agent Claims Adjudication on AWS**

A council of cooperating AI agents adjudicates homeowners insurance claims on Amazon Bedrock AgentCore with LangGraph. Every decision is grounded in policy text, gated by enforced policy (Cedar), and measured by evals. Agents never authorize money on their own.

> Proof of concept for learning and portfolio use. All data is synthetic. Not production software.

## Status
Phases 0-2 done: project docs, CDK foundation (Cognito, KMS, DynamoDB, Aurora), synthetic data, and hybrid RAG on a Bedrock Knowledge Base.
Hybrid retrieval more than doubles ranking quality over semantic-only search (MRR 0.875 vs 0.397; see [retrieval results](docs/results/retrieval.md)).
Done: hybrid RAG (Phase 2) and MCP tools behind AgentCore Gateway with Cedar policy and verified end-user identity (Phase 3). Phase 4 (agents) is done and was deployed and verified live: a LangGraph orchestrator and an A2A Fraud agent on AgentCore Runtime, checkpoints in AgentCore Memory, and human approval by a senior adjuster. `make smoke` passes 34/34 and all five demo scenarios pass with real models ([results](docs/results/demo.md)); 338 offline tests and 13 eval cases back it. Next: guardrails (Phase 5).

## Read more
- [Project intent](docs/intent.md): problem, scenarios, success criteria
- [Requirements and design](docs/spec.md)
- [Current status](docs/STATUS.md)
- [Architecture decisions](docs/adr/)

## Capabilities
Hybrid RAG, multi-agent collaboration, MCP servers, offline and online evals, guardrails, observability, user and agent authN/authZ, policy enforcement, safety and security. Infrastructure is AWS CDK (Python) and tears down with one command.
