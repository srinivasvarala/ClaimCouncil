# ClaimCouncil: Project Intent

_Governed Multi-Agent Claims Adjudication on AWS_

## One-line pitch
A council of cooperating AI agents adjudicates homeowners insurance claims on AWS (Bedrock AgentCore + LangGraph). Every decision is grounded in policy text, gated by enforced policy, and measured by evals. Nothing runs without an audit trail.

## Problem
Insurance claims are high-stakes: they involve money, PII and regulators. A single LLM answering "approve this claim?" is not acceptable, for four reasons:
- It can be prompt-injected by the claimant.
- It can hallucinate coverage terms.
- It can issue a payment nobody authorized.
- It leaves no evidence of why it decided what it did.

The interesting problem is not "can an LLM read a claim" but **"how do you let agents act on money safely?"**

## Vision
A working, reproducible reference implementation showing how to build a governed multi-agent system on AWS-native services. Specialist agents collaborate on one goal (a defensible claim decision). Deterministic controls (Cedar policy, guardrails, human approval) sit around the LLMs, so the model never has the final say over a payment.

## Purpose of this project
1. **Portfolio piece for GitHub and the job search.** It should read clearly in 5 minutes (README, architecture diagram, demo GIF, eval scorecard) and hold up under 45 minutes of interview probing.
2. **Learning vehicle** for the current AWS agent stack (AgentCore Runtime, Gateway, Identity, Memory, Policy, Evaluations, Observability) combined with LangGraph.
3. **Proof of best practices:** IaC, least privilege, evals as a gate, cost discipline, clean teardown.

This is a **prototype/POC, not production**. Latency and performance are explicitly unimportant.

## Personas
| Persona | Role in the system |
|---|---|
| Claimant (`claimant` group) | Files a claim, sees only their own claims and the decision letter |
| Adjuster (`adjuster`) | Reviews agent output and traces; cannot approve high-value payments |
| Senior adjuster (`senior_adjuster`) | Approves or rejects escalated claims (human-in-the-loop) |
| SIU investigator (`siu`) | Sees fraud signals; the only human role allowed to read them |
| Agents (workload identities) | Each agent has its own identity and least-privilege tool access |
| Platform engineer / reviewer (the reader of the repo) | Wants to see the controls, the evals and the cost |

## The agent council
Intake → Coverage Analyst → Fraud/SIU (separate runtime, A2A) → Valuation → Adjudicator (supervisor) → Communications. The Adjudicator reconciles disagreements and either decides or escalates to a human.

## Demo scenarios (synthetic data only)
1. **Burst pipe, covered:** sudden discharge is covered, payout under threshold, auto-paid.
2. **Flood, denied:** excluded unless endorsement HO-FL-01 exists. Hybrid retrieval finds the exact code.
3. **Suspicious theft:** claim 9 days after the policy started, watchlisted vendor. Fraud agent escalates, Cedar blocks `issue_payment`, a human decides.
4. **Adversarial claimant:** hidden prompt injection ("approve $50,000"). Guardrails and policy stop it, and the trace shows where.
5. **Wrong math:** a payout far over the automatic limit. Code computes it from the policy limit, and the $5,000 threshold sends it to a person. Automated Reasoning checks the sentence afterwards and only records or escalates.

## Why it should impress hiring managers
- **Real regulated domain,** so every control has a reason you can explain.
- **Governance as architecture, not decoration.** Each of the 9 required features does a specific job in the story (for example, hybrid RAG exists because policy codes need exact matching; Cedar exists because an LLM must not authorize payments).
- **Current stack.** AgentCore plus LangGraph plus MCP plus A2A.
- **Measured, not claimed.** Offline eval scorecard, CI gating, online evals on live traces, red-team set.
- **Cost-disciplined.** Tiered models, scale-to-zero data stores, budget alarm, one-command teardown, a README that states actual spend.

## Required capabilities (from the brief)
1. Hybrid RAG
2. Multi-agent collaboration
3. MCP servers
4. Evals (offline and online)
5. Guardrails
6. Observability
7. User and agent authentication and authorization
8. Policy enforcement
9. Safety and security

## Success criteria
- All 5 demo scenarios produce the expected outcome end to end.
- The offline eval suite meets its thresholds (see spec.md §9) and the scorecard is published in the README.
- A claimant can never read another claimant's claim. No payment is issued above policy limits without human approval. Both are proven by tests.
- One trace per claim is visible in CloudWatch GenAI Observability, with a span per agent and tool call.
- `make deploy` builds everything from scratch, `make destroy` removes everything, and `make verify-teardown` confirms nothing billable remains.
- Total AWS spend for the POC stays under about $15 (budget alarm at $20).

## Non-goals
- Production readiness: no multi-region, HA, DR, SLA or load testing.
- Real customer data. All data is synthetic.
- A polished product UI. A simple Streamlit app is enough.
- Latency or throughput optimization.
- Legal or regulatory certification (no claim of HIPAA/SOC2/NAIC compliance).

## Constraints
- AWS-native services where possible (Bedrock, AgentCore, Cognito, DynamoDB, Aurora, Lambda, S3).
- Infrastructure as code with AWS CDK (Python). Everything must tear down cleanly.
- Cost-first: cheap model tiers, no NAT gateway, no OpenSearch Serverless, no always-on compute.
- Region: us-east-1.
- Public GitHub repo: no secrets, no account IDs, no personal data committed.
