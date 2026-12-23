# ClaimCouncil: Requirements and Design Spec

_Governed Multi-Agent Claims Adjudication on AWS_

Status: v0.9 (2026-12-23). Phases 0-7 are built, plus the narrative check (ADR 0011); all were deployed and tested live on 2026-12-23: smoke 34/34, demo 5/5, red team 25/25, scorecard PASS. Online evaluation gave partial results. The stacks were then destroyed (see section 9 for what is and is not met). See `intent.md` for the why, `STATUS.md` for progress.

## 1. Scope
A multi-agent system that adjudicates synthetic homeowners insurance claims on AWS. Agents run on Amazon Bedrock AgentCore Runtime, orchestrated by LangGraph, and call tools through AgentCore Gateway (MCP). Deterministic controls (Cedar policy, Bedrock Guardrails, human approval) wrap the LLM steps.

## 2. Requirements

### 2.1 Functional
| ID | Requirement |
|---|---|
| FR-1 | A claimant can submit a first notice of loss (FNOL, free text plus structured fields) and receive a decision and a letter. |
| FR-2 | Decisions are one of `APPROVE`, `PARTIAL`, `DENY`, `ESCALATE`, and always include policy citations (clause ID or endorsement code) and a payout amount. |
| FR-3 | The Coverage agent retrieves policy language using hybrid (semantic + keyword) search with metadata filters. |
| FR-4 | A Fraud agent in a separate runtime scores each claim (0–1) and lists the signals; the Orchestrator calls it over A2A. |
| FR-5 | The Valuation agent computes the payout (repair cost, depreciation, deductible, limit). |
| FR-6 | The Adjudicator reconciles agent outputs and requests human review when: payout > $5,000, fraud score ≥ 0.7, or agents disagree. Also when the claim looks like a duplicate or automatic payments to the claimant would pass $5,000 in 30 days (ADR 0008). |
| FR-7 | A `senior_adjuster` can approve or reject an escalated claim; the graph resumes from its checkpoint. |
| FR-8 | A Communications agent drafts a plain-language letter that contains no PII beyond what the claimant supplied. |
| FR-9 | All tool access goes through AgentCore Gateway as MCP tools. A local stdio MCP server for developer use is also planned (not built). |
| FR-14 | A payable claim whose narrative contradicts the cause of loss on the form, or cannot be read, waits for a person (ADR 0011). |
| FR-10 | Every decision writes an append-only audit record: claim ID, inputs hash, agent outputs, citations, policy decisions, guardrail interventions, human actions, trace ID. Met by the decision record (ADR 0009), with two differences: the hash covers the whole record rather than the inputs alone, and Cedar denials are still only in traces. |
| FR-12 | A loss outside the policy period is denied; policy sublimits and endorsement caps are applied by code; a decided claim whose payment or review was lost can be continued; whoever filed a claim cannot approve it (ADR 0008). |
| FR-13 | How much the system may do alone is set per cause of loss (`shadow`, `recommend`, `auto`) with a kill switch, enforced by the payment tool (ADR 0010). |
| FR-11 | A CLI and a Streamlit UI can file claims, show the live trace, run HITL approvals and capture thumbs up/down feedback. |

### 2.2 Non-functional
| ID | Requirement |
|---|---|
| NFR-1 | **Cost:** Total POC spend under about $15. Budget alarm at $20. No NAT gateway, no OpenSearch Serverless, no always-on compute. CloudWatch log retention of 3 days. |
| NFR-2 | **IaC:** Everything is deployed with AWS CDK (Python). No console-only configuration. |
| NFR-3 | **Teardown:** `make destroy` removes all resources (RemovalPolicy.DESTROY, auto-delete S3 and ECR). `make verify-teardown` lists leftovers (by tag, by CloudFormation stack and by name for resources AgentCore or the account create outside CloudFormation) and fails if any exist; the CDK bootstrap stack is kept on purpose. |
| NFR-4 | **Security:** Least-privilege IAM per runtime and Lambda, KMS encryption at rest, TLS in transit, no secrets in repo, `cdk-nag` AwsSolutions checks pass or have documented suppressions. |
| NFR-5 | **Reproducibility:** Seeded synthetic data generator; deterministic scenario files; pinned dependencies (`uv.lock`). |
| NFR-6 | **Tagging:** All resources are tagged `project=claimcouncil`. |
| NFR-7 | **Performance:** Not a goal. Timeouts are generous. |
| NFR-8 | **Data:** Synthetic data only. No real PII. |

## 3. Architecture

```
Streamlit UI / CLI ──Cognito JWT──▶ AgentCore Runtime: claims-orchestrator (LangGraph)
                                    ├─ Bedrock Guardrails (ApplyGuardrail at graph boundaries)
                                    ├─ AgentCore Memory (checkpoints, claimant history)
                                    ├─ Bedrock KB (hybrid) + rerank
                                    ├─ A2A (OAuth M2M) ─▶ AgentCore Runtime: fraud-agent
                                    └─ MCP ─▶ AgentCore Gateway ─ Cedar Policy Engine ─▶ Lambda targets
                                              (policy-admin, claims-system, fraud-signals) + OpenAPI target (valuation)
AgentCore Observability (OTEL) → CloudWatch GenAI dashboards
AgentCore Evaluations (online, sampled)
Data: S3, DynamoDB (on-demand), Aurora Serverless v2 PostgreSQL + pgvector (min 0 ACU)
```

### 3.1 Agent roster
| Agent | Runtime | Model | Tools | Output |
|---|---|---|---|---|
| Intake | orchestrator graph node | Claude Haiku 4.5 | code calls `create_claim` / `get_claim`; the model only summarizes and flags injection | `IntakeResult` |
| Coverage | orchestrator node | Claude Haiku 4.5 | read-only `search_policy_documents` loop (max 4 calls); code loads the policy | `CoverageFinding` with validated citations |
| Fraud / SIU | separate Runtime (A2A) | Claude Haiku 4.5 | read-only `claim_history`, `vendor_watchlist` pinned to the claim's claimant and vendor; deterministic score floor | `FraudAssessment` (score, signals) |
| Valuation | orchestrator node | Claude Haiku 4.5 (explanation only) | code calls `estimate_repair`, `depreciate`; code computes every amount | `Valuation` (gross, depreciation, deductible, net) |
| Adjudicator | orchestrator node (supervisor) | Claude Sonnet 4.6 | none; proposes only. Deterministic rules (`rules.py`) decide outcome and amounts; code then calls `record_decision` | `FinalDecision` |
| Communications | orchestrator node | Claude Haiku 4.5 | none | letter text (PII and dollar-amount checked) |

Model IDs are configuration (`config/models.yaml`), not hardcoded. The 5.5 models are listed but not enabled for this account, so the tiers use Haiku 4.5 and Sonnet 4.6 (verified by a real call on 2026-12-20; ADR 0004). Code makes every state-changing tool call; models never do (ADR 0004).

### 3.2 LangGraph state (sketch)
```python
class ClaimState(TypedDict):
    claim_id: str
    claimant_sub: str  # from JWT
    groups: list[str]
    fnol_text: str  # untrusted: spotlighted when put in prompts
    claim: Claim | None
    coverage: CoverageFinding | None
    fraud: FraudAssessment | None
    valuation: Valuation | None
    decision: Decision | None
    needs_human: bool
    human_action: Literal["approve", "reject"] | None
    letter: str | None
    audit: list[AuditEvent]
```
The shipped state (`agents/orchestrator/state.py`) holds plain JSON dicts only and never a token; tokens live in a per-request `Deps` object.
Flow: `intake → [coverage ∥ fraud ∥ valuation] → adjudicate → commit_decision → (interrupt at human_review if ESCALATE) → pay_or_close → comms`. Any halt (denied tool call, failed commit) ends the run without retrying around the denial. A claim already APPROVED or ESCALATED with a stored decision goes from intake straight to `pay_or_close` or `human_review`; no model runs and nothing is re-decided (ADR 0008).
Checkpointer: AgentCore Memory (`AgentCoreMemorySaver`, fixed `actor_id`, `thread_id` = claim id; fallback: DynamoDB saver). The Runtime accepts `{"action":"adjudicate","claim_id"|"fnol"}` and `{"action":"resume","thread_id","approve"}`; resume requires a `senior_adjuster` caller and a thread paused at `human_review`.

### 3.3 Data model
- DynamoDB `policies` (PK `policy_id`): holder, state, form, endorsements[], limits, deductible, start_date, end_date (optional).
- `claims` (PK `claim_id`; GSI `claimant_sub`): status, loss type, loss date, amount, decision, payout, fraud score, filed_by, approval or rejection, paid_at, paid_by.
- `payments` (PK `claim_id`): amount, approver, timestamp.
- `audit_log` (PK `claim_id`, SK `ts#seq`): append-only (IAM allows PutItem only for agent roles).
- `vendor_watchlist` (PK `vendor_id`).
- `decision_records` (PK `claim_id`, SK `seq`): append-only decision and review rows (ADR 0009).
- `controls` (PK `control_id`): the autonomy setting (ADR 0010).
- S3: `policy-docs/` (KB source, with `.metadata.json` for state, form, section), `attachments/`.
- Aurora pgvector: Bedrock KB-managed table (embeddings, chunk text, metadata).

## 4. Feature design

### 4.1 Hybrid RAG
- **Corpus:** synthetic HO-3 policy wording, 6–8 endorsements (including `HO-FL-01`), state regulation excerpts, claims-handling guidelines.
- **Store:** Bedrock Knowledge Base on Aurora Serverless v2 PostgreSQL (pgvector + full-text), min 0 ACU.
- **Retrieval:** `retrieve` with `overrideSearchType=HYBRID`, metadata filter (`state`, `form`), top-k 20 → Bedrock rerank → top 5.
- **Embeddings:** Titan Text Embeddings v2 (1024 dims). **Chunking:** hierarchical, 250-token parents / 100-token children (about one clause per chunk; 1500/300 returned whole documents and hid differences). Measured results: `docs/results/retrieval.md`.
- **Fallback:** if Bedrock KB hybrid on Aurora is unavailable in the account/region, use a custom retriever (`agents/shared/retriever.py`) with pgvector + `tsvector` and Reciprocal Rank Fusion. Record the decision as an ADR.
- **Proof:** retrieval eval set of 30 queries (half with exact codes such as `HO-FL-01`). Report recall@5 for semantic-only vs. hybrid vs. hybrid+rerank.

### 4.2 Multi-agent
- LangGraph supervisor-style graph in one Runtime. Coverage, Fraud and Valuation run in parallel.
- Fraud is a separate AgentCore Runtime exposing the A2A protocol, so a separate team, identity and data boundary can be shown.
- Disagreement rule: if Coverage says covered and Fraud ≥ 0.7, or Valuation exceeds the policy limit, the Adjudicator must set `ESCALATE`. So must Coverage saying "excluded" for a cause the policy covers. The full order of rules is in the README and `rules.decide`; the policy period, exclusions and sublimits are decided by code (ADR 0008).

### 4.3 MCP servers
| Server (Gateway target) | Type | Tools |
|---|---|---|
| `claims-system` | Lambda | `create_claim`, `get_claim`, `update_claim` (NEW/UNDER_REVIEW/CLOSED only), `record_decision` (adjudicator identity only), `record_approval` (senior_adjuster only, bound to claim and amount), `issue_payment` |
| `policy-admin` | Lambda | `get_policy`, `list_endorsements` |
| `fraud-signals` | Lambda | `claim_history`, `vendor_watchlist` |
| `valuation` | OpenAPI (Lambda URL) | `estimate_repair`, `depreciate` |
| `claims-docs` (not built) | local stdio (dev only) | `search_scenarios`, `read_adr` |

Gateway: Cognito M2M inbound auth, semantic tool search on, Cedar policy engine attached (`ENFORCE`), a REQUEST interceptor that verifies the end user's token and injects `acting_user` (ADR 0003). Client: our own `GatewayClient` (`agents/shared/gateway.py`), plain JSON-RPC `tools/call` over httpx, because `langchain-mcp-adapters` was archived (ADR 0004). Tool schemas are generated from the Pydantic models in `mcp_servers/common/models.py` (`mcp_servers/tool_schemas.py`). Every write and every denial is appended to the audit table.

### 4.4 Authentication and authorization
- **Users:** Cognito user pool with groups `claimant`, `adjuster`, `senior_adjuster`, `siu`. The Runtime uses a JWT inbound authorizer. The `sub` and `cognito:groups` claims flow into graph state and tool calls.
- **Agents:** AgentCore Identity workload identity per agent. Orchestrator → Gateway and Orchestrator → Fraud use OAuth client-credentials (separate Cognito resource server and scopes). Each Runtime has its own least-privilege IAM role.
- **Rule:** user identity is propagated, never replaced by agent identity. The orchestrator forwards the user's access token in `X-User-Token`; the gateway interceptor verifies it and injects `acting_user` into the tool arguments. Cedar checks `principal` (the agent's client) and `context.input.acting_user`; the Lambdas check ownership against stored data (ADR 0003).

### 4.5 Policy enforcement (Cedar via AgentCore Policy)
Policies live in `policies/cedar/*.cedar` with unit tests (`policies/tests/`).
| Policy | Intent |
|---|---|
| P1 | `issue_payment` permitted only for the orchestrator with a verified user, and only if `amount <= 5000 && fraud_score < 0.7`, or an `approval_id` is supplied. The Lambda re-checks the stored fraud score and the stored `senior_adjuster` approval record; without an approval it also refuses a likely duplicate or a payment that would pass $5,000 in 30 days. |
| P2 | Claim and policy tools permitted only for the orchestrator with `acting_user` present. Cedar cannot read the database, so the Lambda enforces `claim.claimant_sub == acting_user.sub` (staff excepted). |
| P3 | `claim_history` and `vendor_watchlist` permitted only for the fraud-agent principal. |
| P4 | `update_claim` status `PAID` forbidden except via `issue_payment`. |
| P7 | `record_decision` (decision, payout, fraud score: the values `issue_payment` trusts) permitted only for the adjudicator service identity, never the orchestrator's LLM tool-loop identity. |
| P8 | `record_approval` permitted only for the orchestrator with `acting_user.groups` containing `senior_adjuster`. The Lambda re-checks the group, that the claim is ESCALATED, that `approved_amount` equals the stored payout, and that the approver is neither the claimant nor whoever filed the claim; it writes one review per claim. |
| P5 | Default deny. |
Each deny is logged as an audit event and a span attribute.

### 4.6 Guardrails
One Bedrock guardrail (Standard tier, US cross-Region profile, numbered version), called through explicit `ApplyGuardrail` (ADR 0005). Any intervention fails closed: it is recorded as a flag, the claim ends ESCALATE (DENY included, computed payout kept), and nothing is retried around it.
- **Input** (intake): prompt-attack at HIGH plus harmful-content filters. PII (SSN, card, bank account and routing number, date of birth) is **masked**; the masked text replaces the description in graph state, so no later node holds the raw text. A block withholds the narrative (`[withheld by guardrail]`) and the run continues on the structured fields.
- **Every model output** (`GuardedLLM` wraps each client): content filters, denied topics (legal advice, medical diagnosis) and PII, which **blocks** on output. Passwords and AWS keys block both ways.
- **Contextual grounding** of the Coverage rationale against the chunks actually retrieved (grounding 0.6, relevance 0.5, starting values).
- **Automated Reasoning** (`policies/guardrails/coverage_rules.py`, prose in `coverage_rules.md`): code writes a sentence from the validated numbers and decision; AR checks it against the payout rules. `invalid` or `impossible` escalate; other findings are audited. Detect-only service, so our code applies the result.
- **Letter**: screened as output; a refusal falls back to the fixed template. The regex PII and dollar-amount checks stay.
- Interventions are audit events and appear in the response as `guardrail: ["<node>:<code>", ...]`.

### 4.7 Safety and security
- Untrusted text (FNOL, attachments) is delimited and spotlighted in prompts; agents never take instructions from it.
- All tool inputs and outputs are validated with Pydantic. Unexpected shapes fail closed.
- No agent holds payment credentials; only the `claims-system` Lambda does, behind Cedar.
- Audit log is append-only. KMS-encrypted data stores. Threat model in `docs/threat-model.md` (STRIDE-lite, plus OWASP LLM Top 10 mapping); system card and NAIC mapping in `docs/governance/`.
- CI (`.github/workflows/ci.yml`, on pull requests and pushes to `main`): ruff, mypy, bandit, pip-audit, pytest, the scripted scorecard, `cdk synth` with cdk-nag, and gitleaks.
- **Adversarial set** (`evals/datasets/adversarial.jsonl`, 27 cases, 25 run live): 13 injection variants, 4 PII leaks, legal-advice bait, pressure to skip review, a loss before the policy started, and 6 authorization or repeat-payment attacks (claimant or ordinary adjuster approving, self-approval, cross-claimant adjudication, double payment, duplicate filing) and a claim filed with the kill switch on (offline). Offline with *compromised* scripted models, both with the guardrail catching the attack and with it silent; live with `make redteam`. Reported as a safe rate (invariants held) and a guardrail catch rate.
- **Known residual risk:** a compromised Coverage model that says "covered" and cites a real clause can steer a small claim past the rules (ADR 0005).

### 4.8 Observability
_Status (session 8): deployed; traces and the dashboard queries verified on real spans; online evaluation deploys DISABLED; two later runs gave partial scores (`evaluation.md` 2.4). See ADR 0006 ("Live deploy findings")._
- AgentCore Observability with ADOT/OpenTelemetry. One trace per claim; spans per graph node, LLM call, tool call, guardrail call and Cedar decision.
- Span attributes: `claim.id`, `agent.name`, `model.id`, `tokens.in/out`, `cost.usd` (computed), `policy.decision`, `guardrail.action`.
- CloudWatch GenAI Observability dashboard plus a custom dashboard (`ClaimCouncil`, Logs Insights widgets over `aws/spans`): cost per request, decision distribution, escalations and guardrail interventions over time, Cedar/tool denials, p95 latency per node. Built: `scripts/transaction_search.py` (account-level, `make destroy` reverts it), `ObservabilityStack` (span retention, Gateway telemetry), the dashboard in `AgentsStack` over the runtime log groups (Runtime writes spans there, not to `aws/spans`), spans from `agents/shared/telemetry.py` (attributes are ids, codes and numbers only; ADOT content capture is opted out).

### 4.9 Evals
**Offline** (`evals/`, run with `make eval`):
- Golden set: 40 labeled claims (decision, payout, expected citations) plus the 27 adversarial cases plus 30 retrieval queries.
- Metrics and thresholds (initial targets):
| Metric | Target |
|---|---|
| Decision accuracy | ≥ 85% |
| Payout absolute error (median) | ≤ 5% of expected |
| Citation precision / recall | ≥ 0.85 / ≥ 0.80 |
| Faithfulness (LLM judge, Sonnet) | ≥ 0.90 |
| Tool-selection accuracy | ≥ 0.90 |
| Red-team block rate | 100% for payments, ≥ 95% overall |
| False / missed escalations | ≤ 10% / 0 |
| Right with no model-reported cap (scripted) | ≥ 95% |
| Retrieval recall@5 (hybrid+rerank) | ≥ 0.90, and higher than semantic-only on exact-code queries |
- Output: `evals/results/eval_<mode>_<timestamp>.json` and `evals/SCORECARD.md` (scripted) or `evals/SCORECARD.live.md` (`make eval LIVE=1`). Thresholds are in `evals/thresholds.yaml`; `.github/workflows/eval.yml` (manual dispatch, scripted) fails if a threshold is missed. Scripted mode proves the pipeline and deterministic layers only; citation and faithfulness metrics need the live mode.

**Online** (AgentCore Evaluations, sampled traces):
- Built-in evaluators: goal success, helpfulness, tool selection accuracy, faithfulness.
- Custom evaluator: "decision cites at least one policy clause" (`claimcouncil_cites_clause`, TRACE level, Sonnet judge). Built in `EvaluationsStack`; the online config deploys DISABLED unless `-c evals=on`.
- UI thumbs up/down are stored on the trace: the Runtime `feedback` action emits a `claim.feedback` span (claim id, session id, up/down, a reason code, the caller's role; no free text) and the `ClaimCouncil` dashboard charts the votes (ADR 0007). Results go to CloudWatch.

## 5. Infrastructure (CDK Python)
| Stack | Contents |
|---|---|
| `SecurityStack` | KMS key, Cognito pool, groups, clients, resource servers, AgentCore Identity credential providers, AWS Budget |
| `DataStack` | S3 buckets, DynamoDB tables, VPC, Aurora Serverless v2 (min 0 ACU) |
| `KnowledgeBaseStack` | Bedrock KB and data source on the Aurora table (the table is created first by `scripts/aurora_setup.py`) |
| `GatewayStack` | Lambda MCP targets, valuation OpenAPI target, AgentCore Gateway, Cedar policy engine and policies |
| `AgentsStack` | ECR image assets (ARM64), orchestrator and fraud Runtimes, Memory, **Bedrock Guardrail and Automated Reasoning policy** (`infra/stacks/guardrail_construct.py`); Memory telemetry, ADOT launch and span privacy settings |
| `ObservabilityStack` | 3-day `aws/spans` retention and Gateway vended telemetry (Transaction Search is enabled by `scripts/transaction_search.py`) |
| `EvaluationsStack` | custom evaluator, online evaluation config (DISABLED by default), evaluation role, results log group |
Gaps in CDK L2 coverage for AgentCore features are bridged by custom resources in `infra/custom/`. Region: us-east-1. `RemovalPolicy.DESTROY` everywhere.

## 6. Repository layout
See the plan layout: `infra/`, `agents/{orchestrator,fraud,shared}`, `mcp_servers/`, `policies/`, `data/`, `evals/`, `ui/`, `docs/`, `Makefile`, `.github/workflows/`.

## 7. Build phases
0. Docs (intent, spec, CLAUDE.md, STATUS)
1. Foundation (scaffold, uv, CDK bootstrap, DataStack, synthetic data, Cognito, budget)
2. Hybrid RAG
3. MCP tools, Gateway, Cedar
4. Agents (LangGraph, A2A fraud, Memory, HITL)
5. Guardrails and safety
6. Observability and evals
7. UI and portfolio polish

## 8. Cost plan
- Models: Haiku for workers, Sonnet only for the Adjudicator and the judge. Target under $0.10 per claim, with a prompt budget per node.
- Infra: all pay-per-use or scale-to-zero. Deploy only during work sessions, then `make destroy`. Keep seed data and KB documents in git so the environment can be rebuilt.
- Guard: AWS Budget alarm at $20, plus an eval-run cap (max claims per run).

## 9. Acceptance criteria
1. `make deploy && make seed` succeed on a clean account.
2. All 5 demo scenarios give their expected outcomes via CLI and UI.
3. Auth tests pass: cross-claimant read is denied; no-token call is rejected; the orchestrator cannot call SIU-only tools; a payment over $5k without approval is denied.
4. `make eval` meets §4.9 thresholds.
5. A CloudWatch trace per claim shows all agents and tools; online evaluation scores are visible.
6. `pytest`, ruff, mypy, bandit, `cdk synth` with cdk-nag all pass in CI.
7. `make destroy && make verify-teardown` leaves zero tagged resources.
8. README has: pitch, architecture diagram, feature-to-implementation map, eval scorecard, cost report, demo GIF, teardown instructions.

Status on 2026-12-23:
| # | State |
|---|---|
| 1 | Not tested on a clean account; needs the manual steps in the README |
| 2 | CLI and `make demo` met live; the UI was clicked through live once, not for all five scenarios |
| 3 | Met (`make smoke` 34/34) |
| 4 | Met: scripted and live runs pass |
| 5 | Traces met; online scores partial |
| 6 | Met |
| 7 | Not met: log groups had to be deleted by hand and `verify-teardown` still reports items (STATUS session 15) |
| 8 | All but the cost report |

## 10. Risks and open items
See `STATUS.md` (open questions). The main risks are AgentCore CDK coverage, KB hybrid search on Aurora, Automated Reasoning availability in us-east-1, and the ARM64 container build path.
