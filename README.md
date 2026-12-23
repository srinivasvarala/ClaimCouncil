# ClaimCouncil

[![ci](https://github.com/srinivasvarala/ClaimCouncil/actions/workflows/ci.yml/badge.svg)](https://github.com/srinivasvarala/ClaimCouncil/actions/workflows/ci.yml)

**A working build of AI governance and AWS architecture for agents that act on money.** ClaimCouncil adjudicates homeowners insurance claims with a council of cooperating agents on **Amazon Bedrock AgentCore + LangGraph**, and every control that keeps them safe is a named AWS service you can point at: identity (Cognito, AgentCore Identity), policy (AgentCore Gateway + Cedar), model safety (Bedrock Guardrails, Automated Reasoning), data protection (KMS, Secrets Manager), and operations (OpenTelemetry, CloudWatch, X-Ray, Budgets). The principle is **models propose, code decides**: no model can approve, price or pay a claim, every dollar amount comes from deterministic code, every payment passes an enforced Cedar policy, and every large or suspicious claim stops for a human.

> A proof of concept for learning and portfolio use: synthetic data, deployed and torn down with CDK, not production software. Everything below ran for real in `us-east-1`; anything not yet verified says so under [Known limits](#known-limits). The AWS stacks are torn down between uses (last on 2026-12-22); [Try it](#try-it) rebuilds them.

## Demo
[![Demo: a claim paid automatically, a flood denied, the kill switch holding a payment, a prompt injection stopped and a decision replayed](docs/images/demo.gif)](docs/images/demo.mp4)

Recorded against the deployed stack with synthetic data ([MP4, 93 seconds](docs/images/demo.mp4)). Model waits are sped up 20x, the rest 1.25x. For the kill switch scene the claim comes from a claimant with no earlier claims. Re-record with `make record-demo` ([script](scripts/record_demo.py)).

## AWS architecture
![ClaimCouncil architecture: users, AgentCore Runtime orchestrator and fraud agent, Gateway with three checks, guardrails, data, observability, evaluation and platform](docs/images/architecture.png)

A claim flows `intake → [coverage ∥ fraud ∥ valuation] → adjudicate → commit decision → (human review if escalated) → pay or close → letter`. Any denied tool call halts the run; nothing retries around a denial. A claim already decided but not finished (a failed payment, a lost review) continues from the stored decision without running a model.

### How a claim is decided
Code applies these in order ([`rules.py`](agents/orchestrator/rules.py)); the first match wins.

| Condition | Outcome |
|---|---|
| Loss dated outside the policy period, or cause excluded by the policy | DENY |
| Coverage unclear, Coverage says excluded for a covered cause, or no valuation | human review |
| A model reports a cap below the policy's own schedule that changes the amount | human review |
| Nothing payable after the deductible | DENY |
| Fraud score 0.7 or higher (unknown counts as 1.0), or payout over $5,000 | human review |
| Same policy and peril already claimed within 7 days, or automatic payments to the claimant would pass $5,000 in 30 days | human review |
| Autonomy for this cause of loss is `shadow` or `recommend`, the kill switch is on, or the payout is above the configured automatic limit | human review |
| Otherwise | APPROVE or PARTIAL, paid automatically |

A guardrail intervention sends any claim to human review, denials included. An invalid Adjudicator output does too, except on a denial.

## Governance
Six layers, each mapped to the AWS service that enforces it. The rule underneath is the same everywhere: a model may propose, only code and policy may decide.

![AI governance in ClaimCouncil: identity, data, model, policy, agent runtime and operations layers, with the AWS service behind each control](docs/images/governance.png)

## At a glance
| | |
|---|---|
| Live demo, 5 scenarios, real models | **5 / 5** correct (approve, deny, escalate, injection, over-limit) |
| Live red team, 25 adversarial cases | **25 / 25** held, no money moved wrongly |
| Live authorization checks on the gateway | **34 / 34** |
| Live scorecard (40 golden claims, Sonnet judge) | accuracy **1.00**, payout error **0**, faithfulness **0.98**, retrieval recall@5 **0.97** |
| Cost: the five-scenario live demo / the live eval run | **cents** (not itemized yet) / about **$1.40** |
| Offline tests (no AWS needed) | **577**, plus a CI gate on every push |
| Infrastructure | **7 CDK stacks**, cdk-nag clean, all resources `DESTROY` and tagged |

## AWS services and what each does here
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

## Design principles
1. **Models propose, code decides.** The adjudicator recommends; a deterministic rules module computes the outcome and every amount and overrules the model when they disagree. The policy period, excluded causes (flood, earthquake) and sublimits are decided from the claim's and policy's own data, so a swayed model cannot pay past them, and it cannot deny a covered cause on its own. Unknown fraud counts as maximum risk; invalid model output fails closed to a human.
2. **Authorization lives outside the model.** The agent presents its machine token and the claimant's token; the gateway verifies both and discards any caller-supplied identity. A forged identity, another claimant's claim and a missing token are all denied, live.
3. **Untrusted text is hostile.** Claim text is delimited and datamarked in prompts, agent tools are read-only and pinned to the claim, and the letter is checked for PII and for amounts not in validated state.
4. **Least privilege for what each caller sees.** A claimant's response carries no fraud score, fraud flag, anti-abuse reason or review card; only staff get them. Whoever filed a claim cannot approve it.
5. **Cost-first and disposable.** No NAT gateway, no always-on compute, logs expire in 3 days. `make destroy` tears it all down.

## Explain, replay, control
- **Decision record** ([ADR 0009](docs/adr/0009-decision-record.md)): every decision is stored with the agent outputs, retrieved passages, model ids, prompt and rule hashes and trace id, in the same transaction as the decision. `make replay CLAIM=C-1001` re-runs it under today's rules (free) or models (`ARGS=--models`).
- **Autonomy dial** ([ADR 0010](docs/adr/0010-autonomy.md)): `shadow`, `recommend` or `auto` per cause of loss, plus a kill switch, changed without a redeploy (`make autonomy ARGS="--kill on"`) and enforced by the payment tool.
- **Governance:** [threat model](docs/threat-model.md), [system card](docs/governance/system-card.md), [NAIC bulletin mapping](docs/governance/naic-mapping.md) (with the gaps; no compliance claim).

## Evaluation
- **Offline harness (`make eval`):** 40 golden claims, the red-team set and 30 retrieval queries, scored against thresholds that fail CI, including needless and missed escalations. Scripted models by default (free); `LIVE=1` uses real models and a Sonnet judge. See [evals/SCORECARD.live.md](evals/SCORECARD.live.md).
- **Bake-off and counterfactual check** (`make bakeoff`, `python -m evals.fairness --live`): the council against a cheaper adjudicator and a single model call, and the same claim under different names and states. Built and tested offline; not yet run with live models.
- **Red team:** 13 prompt-injection variants, PII leaks, legal-advice bait, pressure to skip review, a loss before the policy started and six authorization or repeat-payment attacks, run offline with compromised models and live through the deployed stack.
- **What the evals found:** the first live run failed faithfulness (0.79) because of two flaws in what the judge was shown plus real letter defects (a partial payout described as "approved", an invented payment timeframe). Both were fixed, and the judge was changed after seeing the failures, so part of the gain is better measurement. In the red team, injected claims once drove a $27,500 payout on an excluded flood claim because the rules trusted the Coverage model; exclusions are now decided in code. Details and caveats in [docs/evaluation.md](docs/evaluation.md).

## Known limits
- The live scorecard above predates the claim-integrity changes ([ADR 0008](docs/adr/0008-claim-integrity.md)). The demo, red team and authorization checks were re-run on them.
- Duplicate detection matches policy, peril and a 7-day window: changing the peril gets past it (the 30-day cap still applies), and two identical claims paid at the same instant could both pass.
- The bake-off and the counterfactual check have not been run with live models. Replay with models was run live once, on one claim.
- The Streamlit app has been clicked through live once; it still offers **Approve** on a $0 claim, which is refused.
- The architecture diagrams do not yet show the decision record, autonomy levels or kill switch.
- The one full `make destroy` removed all seven stacks but left 10 small log groups, which were deleted by hand. `make verify-teardown` still reports an already-deleted user pool, the KMS key waiting out its deletion period and the CDK bootstrap stack, so it has not yet returned clean.
- The rebuild steps under Try it are taken from the code; they have not been run in that order on a clean account.
- Letters do not say that AI was used or offer an appeal, and there is no record retention schedule.
- Online evaluation cleanly scored only 5 sessions in each of two runs (of 13 and 24); the built-in judges cannot see tool results (traces carry ids only, by design), so treat those scores as a smoke signal.
- About half of benign claims escalate because the output guardrail's misconduct filter flags fraud discussion. They never pay, but it is noisy.
- 40 synthetic claims and one judge: the evaluation shows the mechanisms work, not that it would handle real claims.

Full list with owners and next steps: [docs/STATUS.md](docs/STATUS.md).

## Try it
Needs Python 3.12 and `uv`; the live part also needs Node, Docker and an AWS account with Bedrock model access.

Free, no AWS:
```bash
uv sync
make test                        # lint, types and 577 offline tests (make synth is separate)
make eval                        # scorecard vs the spec thresholds (scripted models)
make cli ARGS="--offline demo"   # the five scenarios plus the refusals
make ui-offline                  # Streamlit UI with scripted models: file, trace, approve, feedback
```

Live (creates billable resources; set `AWS_PROFILE` and `BUDGET_EMAIL`):
```bash
make bootstrap                                # once per account and region
uv run python -m scripts.transaction_search   # account setting; takes about 5 minutes
npx cdk deploy ClaimCouncil-Security ClaimCouncil-Data
uv run python scripts/aurora_setup.py         # the knowledge base table and indexes
uv run python -m scripts.warmup               # the database must be awake for the next step
make deploy                                   # the remaining stacks
make seed APPLY=1                             # synthetic policies and claims
uv run python -m scripts.ingest               # policy wording into the knowledge base
make demo                                     # five scenarios through the deployed agents (cents)
make redteam                                  # 25 adversarial cases (cents)
make ui                                       # the same UI against the deployed stack
make destroy && make verify-teardown
```

## Read more
[Intent](docs/intent.md) · [Spec](docs/spec.md) · [ADRs](docs/adr/) (the research, trade-offs and what was unverified) · [Evaluation](docs/evaluation.md) · [Status](docs/STATUS.md) · [Threat model](docs/threat-model.md) · Screenshots: dashboard [costs](docs/images/dashboard-cost.png) and [trends](docs/images/dashboard-trends.png), one trace [intake](docs/images/trace-intake.png) and [agents](docs/images/trace-agents.png) · Results: [demo](docs/results/demo.md), [red team](docs/results/redteam.md), [retrieval](docs/results/retrieval.md)
