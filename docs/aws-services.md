# AWS services and what each does here
**Agents and AI**
| Service | Implemented |
|---|---|
| **Bedrock AgentCore Runtime** | Two ARM64 container runtimes behind a Cognito JWT authorizer: the LangGraph orchestrator (HTTP) and a separate Fraud agent (A2A protocol, its own identity). |
| **AgentCore Gateway** | One MCP door to every tool. Each call passes three checks in order: Cognito machine-token scope, a Lambda interceptor that verifies the end user's token, then the Cedar policy engine. Four tool targets (claims, policy, fraud signals, valuation). |
| **AgentCore Policy (Cedar)** | Default-deny policies, one statement per file, unit tested with `cedarpy`. Payments over $5,000 or with fraud at or above 0.7 are impossible without a stored human approval. |
| **AgentCore Identity** | Three OAuth credential providers: the orchestrator, the fraud agent and the decision writer each get their own token, so only the decision writer can record a decision. |
| **AgentCore Memory** | LangGraph checkpointer: an escalated claim pauses, and a different person (a senior adjuster) resumes it in a later request. |
| **Amazon Bedrock models** | Claude Haiku 4.5 for worker agents, Claude Sonnet 4.6 for the adjudicator and the eval judge, chosen by cost tier from one config file. |
| **Bedrock Guardrails + Automated Reasoning** | Wraps every model call: prompt-attack and content filters, denied topics, PII, contextual grounding. Automated Reasoning checks each decision against formal coverage rules. Any intervention fails closed to a human. |
| **Bedrock Knowledge Bases** | Hybrid (keyword + semantic) search over policy clauses with Titan Embeddings v2 and hierarchical chunking. Hybrid more than doubles ranking quality over semantic-only on exact codes like `HO-FL-01` (MRR 0.875 vs 0.397). |

**Security and identity**
| Service | Implemented |
|---|---|
| **Amazon Cognito** | User pool with 4 role groups (claimant, adjuster, senior adjuster, SIU), 3 machine clients and the UI client. |
| **AWS Secrets Manager** | Database credentials and the agent client secrets (held by AgentCore Identity, never in CloudFormation properties). |
| **AWS KMS** | Customer-managed key for data at rest. |
| **AWS IAM** | A least-privilege role per runtime and Lambda, checked by cdk-nag. |

**Data and compute**
| Service | Implemented |
|---|---|
| **Aurora Serverless v2 (PostgreSQL + pgvector)** | The knowledge-base vector store. Scales to 0 ACU and pauses when idle. |
| **Amazon DynamoDB** | Seven on-demand tables: claims, policies, payments, vendor watchlist, an audit log written on every allow and deny, decision records and the autonomy controls. |
| **AWS Lambda** | Five ARM64 functions: four MCP tools plus the gateway interceptor. The payment tool re-checks the rules itself (defense in depth). |
| **Amazon S3, Amazon ECR** | Policy documents and attachments (encrypted); ARM64 agent images. |

**Observability, evaluation and platform**
| Service | Implemented |
|---|---|
| **OpenTelemetry (ADOT), X-Ray, CloudWatch** | One trace per claim with a span per graph node, model call, tool call and guardrail call, carrying ids, tokens and estimated cost. Claim text is kept out of traces by design. A `ClaimCouncil` dashboard is built from Logs Insights queries over the spans; thumbs up/down from the UI lands on the trace. |
| **AgentCore Evaluations** | Four built-in evaluators plus a custom "cites a policy clause" evaluator over sampled live traces. Opt-in, off by default. |
| **AWS CDK (Python)** | All seven stacks, with cdk-nag AWS Solutions checks and every suppression justified in code. |
| **AWS Budgets** | A $20 monthly alarm in the infrastructure code. |

## Governance layers
Six layers, each mapped to the AWS service that enforces it. The rule underneath is the same everywhere: a model may propose, only code and policy may decide.

![AI governance in ClaimCouncil: identity, data, model, policy, agent runtime and operations layers, with the AWS service behind each control](images/governance.png)
