# STATUS: ClaimCouncil

_Governed Multi-Agent Claims Adjudication on AWS_

Last updated: 2026-12-20 (end of session 6; Phase 4 deployed, verified, committed and pushed)

## Current phase
**Phase 4 (agents) is complete: deployed, verified live and committed (1a435bd platform, d639fdc agents, b3b1e20 README and STATUS; all pushed to origin/main).** Live results after the code-review fixes were redeployed: `make smoke` 34/34 and `make demo` 5/5 scenarios with real models (`docs/results/demo.md`). Local gate: `make test` (ruff + 343 tests) and `make synth` (cdk-nag) clean; mypy clean on `agents mcp_servers policies scripts` except one old error in `scripts/aurora_setup.py:81`. Working tree clean except any doc edits made after the commits.

**Next: Phase 5 (guardrails and safety)**, see the plan below. Nothing blocks it; all five stacks are still deployed (no hourly charges; Aurora auto-pauses). Run `make destroy` when the work block ends (order: Agents, Gateway, KnowledgeBase, Data, Security; never yet exercised).

## Next session: Phase 5 plan (guardrails and safety)
Follow the CLAUDE.md working rules: research current AWS docs first, write `docs/adr/0005-...md`, show plan, resource list and cost, ask before deploying anything.
1. Everything through b3b1e20 is pushed; `origin/main` is current.
2. **Research (read-only)** Bedrock Guardrails in us-east-1: content filters, prompt-attack filter, PII filters, denied topics, contextual grounding, and **Automated Reasoning** (availability, cost, CDK L1 shape `CfnGuardrail`). Spec 4.6 and 4.7 are the requirements. Check whether `ApplyGuardrail` or attaching a guardrail to `ChatBedrockConverse` fits our `BedrockLLM` seam (`agents/shared/llm.py`).
3. **Build** (local first, FakeLLM tests): a guardrail in CDK (SecurityStack or new), wired into `BedrockLLM` for every worker and the Adjudicator; input guardrail on FNOL text and output guardrail on letters; a guardrail intervention must fail closed (escalate), never retry around it; keep the existing spotlighting, Pydantic validation and PII check on letters as further layers.
4. **Adversarial eval set** (`evals/datasets/`): injection variants (hidden instructions, role-play, tool-call smuggling, amount manipulation), PII leakage into letters, attempts to get the Adjudicator to approve or to pay without review. Offline cases use scripted models; live cases run through `make demo`-style script. New agent behavior needs an eval case.
5. **Known gaps to consider**: an ESCALATE with payout 0 (valuation unavailable) can only be rejected (ADR 0004); `make eval` does not exist yet (Phase 6); the old secret events in the Security stack's CloudFormation history (ADR 0004 decision 11) end with `make destroy`.
6. Update STATUS, spec, README, ADR; run `make test`, mypy, `make synth`; deploy only with the user's go-ahead (ask for `BUDGET_EMAIL` at deploy time).

## Done
- GitHub repo is public and named `ClaimCouncil` (display name ClaimCouncil; AWS stack/table names and the `project=claimcouncil` tag intentionally keep the lowercase name, because renaming them would force a destroy and redeploy).
- Decision: GitHub repo is **public**. Never commit keys, account IDs, ARNs with account numbers, or `.env`. Add gitleaks to CI and a pre-commit check before the first push.
- CDK bootstrapped in the account (us-east-1)
- Use case chosen: insurance claims adjudication ("ClaimCouncil")
- Decisions: Bedrock AgentCore + LangGraph; AWS CDK (Python); cost-tiered models; us-east-1
- Plan approved
- `docs/intent.md`, `docs/spec.md`, `CLAUDE.md`, `docs/STATUS.md` written
- Folder renamed `ai-governance-control-plane` -> `claimcouncil`
- AWS CDK CLI installed (2.1151.0)
- Docker CLI present (28.3.0); host is arm64, so ARM64 AgentCore images build natively
- Bedrock model access confirmed by user (Nova Lite, Haiku, Sonnet in us-east-1)
- AWS SSO profile `claimcouncil` works (verified with `sts get-caller-identity`; AdministratorAccess permission set)
- Repo scaffold: `pyproject.toml` (uv, py3.12; dependency groups infra/agents/dev), `Makefile`, `cdk.json`, `infra/app.py` (tags + cdk-nag), `config/models.yaml`, `.gitignore`, README stub, smoke test. `ruff` and `pytest` pass; `cdk synth` runs (no stacks yet)
- ADR 0001: AgentCore L1 `Cfn*` constructs exist in aws-cdk-lib 2.279.0 for Runtime, Gateway, GatewayTarget, Memory, PolicyEngine, Policy, Evaluator, OnlineEvaluationConfig, WorkloadIdentity, so no custom resources needed
- `SecurityStack` written (KMS key, Cognito pool + 4 groups + resource server + UI and two M2M clients + domain, optional $20 budget via `BUDGET_EMAIL` env). Synth passes cdk-nag. **Deployed 2026-12-19** (budget alerts go to the user's email, supplied via `BUDGET_EMAIL` at deploy time only).
- `DataStack` written (`infra/stacks/data_stack.py`): 2 KMS-encrypted S3 buckets, 5 on-demand DynamoDB tables, VPC with 2 isolated subnets (no NAT), Aurora PG 16.13 Serverless v2 (min 0 ACU, 5 min auto-pause, max 2 ACU, Data API on). Synth passes cdk-nag with documented acknowledgements. **Deployed 2026-12-20** (about 8.5 minutes).
- Synthetic data generator (seeded, deterministic): `data/generate.py` -> 25 policies, 15 vendors (2 watchlisted), 40 claims (5 scenarios + 35 random), labels in `data/generated/golden.jsonl`, scenario files in `data/scenarios/`. Ground-truth rules (eval oracle only, never used by agents) in `data/ground_truth.py`; clause catalog in `data/clauses.py` (Phase 2 corpus will expand it). Label mix: 12 APPROVE, 7 PARTIAL, 15 DENY, 6 ESCALATE.
- `scripts/seed.py` (dry run by default; `make seed APPLY=1` writes policies, claims and the watchlist to DynamoDB; labels are never loaded). 17 tests pass.
- Phase 2 corpus written (local only): `data/corpus_gen.py` -> `data/corpus/` (12 Markdown docs + Bedrock KB `.metadata.json` sidecars: HO-3 wording with 20 clauses, 5 endorsements, 5 state regulation notes, claims-handling guidelines; 45 bracketed markers like `[HO-FL-01]`, all fictional). 30 retrieval queries in `evals/datasets/retrieval.jsonl` (15 exact-code, 15 natural-language); a chunk is relevant if it contains the expected `[ID]` marker, so labels are chunking-independent. 25 tests pass. `make corpus` regenerates.
- `KnowledgeBaseStack` written (`infra/stacks/knowledge_base_stack.py`): Bedrock KB (type VECTOR) on the Aurora table via RDS config, Titan Embeddings v2 (1024 dims), hierarchical chunking (1500/300 tokens, 60 overlap), S3 data source on the PolicyDocs bucket (deletion policy RETAIN), least-privilege service role (trust scoped to this account and KBs; S3 read, kms:Decrypt via S3, rds-data on the cluster, secret read, InvokeModel on the Titan model only). Synth passes cdk-nag; `cdk diff`: Security unchanged, Data gains 3 exports. `scripts/warmup.py` wakes the cluster. 33 tests pass. **Deployed 2026-12-20** (KB id and data source id are in the stack outputs; not secret). 12/12 docs ingested via `scripts/ingest.py` (uploads corpus, warms DB, runs the ingestion job). IAM was extended with `bedrock:Rerank` + InvokeModel on the rerank model after the first rerank attempt got AccessDenied.
- Verified (CLI, read-only): Titan Embeddings v2 and Cohere Rerank 3.5 (`cohere.rerank-v3-5:0`) are ACTIVE in us-east-1 (Amazon Rerank 1.0 is not).
- **Phase 2 complete.** Chunking changed to 250/100 tokens (data source renamed `policy-docs-clauses`, vector table reset with `scripts/ingest.py --reset`). Final retrieval eval (30 queries, k=5), full table in `docs/results/retrieval.md`: semantic MRR 0.397 / recall@1 0.10; hybrid MRR 0.875 / recall@1 0.77; hybrid+rerank MRR 0.867 / recall@1 0.80 (rerank helps exact codes, hurts natural-language queries; hybrid alone is the default).
- Cohere Rerank 3.5 subscribed (Marketplace agreement accepted by the user's request: usage-based $0.002/search unit, no fixed fee). Propagation took about 2-5 minutes; direct rerank and KB rerank now work.
- Paused-cluster test: first KB Retrieve fails after ~4 s with a "resuming after being auto-paused" ValidationException, retry succeeds. `agents/shared/retriever.py` has resume-aware retry (unit-tested). 37 tests pass.
- Note: cdk-nag 3.x registers packs via `Validations.of(app).add_plugins(...)`, not Aspects; suppress with `Validations.of(x).acknowledge(cdk.Acknowledgment(id=..., reason=...))`; Cognito Plus-tier rule is now COG8

## GitHub
- Public repo: https://github.com/srinivasvarala/ClaimCouncil (branch `main`, remote `origin`). Commits use the GitHub no-reply email, set repo-locally (`git config --local user.email`); never use the personal address.
- Description and 14 topics are set (aws, amazon-bedrock, bedrock-agentcore, langgraph, multi-agent, rag, hybrid-search, mcp, guardrails, cedar, aws-cdk, genai, llm-evaluation, observability). The description lists the full target feature set; the README status section says which phases are done. Consider a roadmap table (done / in progress per capability) in the README.
- To do on GitHub: add a gitleaks workflow, and enable secret scanning + push protection in repo settings.
- **Phase 3 research (2026-12-20)** is in `docs/adr/0003-gateway-policy-identity.md` (docs findings, design, unverified items). Key facts: Cedar sees only the JWT and `context.input`; Lambda targets get only the tool arguments; a REQUEST interceptor can read headers and rewrite arguments; Gateway/Policy have no hourly charge.
- **Phase 3 code (local, tested):** `mcp_servers/` (claims_system, policy_admin, fraud_signals, valuation behind a function URL, gateway_interceptor, shared `common/`; Pydantic `extra=forbid` I/O, fail closed, audit write on every allow/deny, `tool_schemas.py` generates the gateway tool schemas from the models); `policies/cedar/*.cedar` (P1, P2, P3 permit+restrict, P4, valuation permit; P5 is the engine's default deny) with `policies/render.py`, `policies/schema.py` (Cedar schema generated from the same models) and `policies/tests/test_cedar.py` (cedarpy allow/deny matrix, schema validation); `infra/stacks/gateway_stack.py` (5 Lambdas on arm64/py3.12 with a uv-built layer, function URL with AWS_IAM, policy engine, gateway with Cognito JWT + interceptor, 4 targets, 6 policies; 35 resources); `tests/mcp/` (moto) and `tests/test_gateway_stack.py`. 147 tests pass, mypy clean, `make synth` clean under cdk-nag.
- `cdk diff` (read-only) against the live stacks: Security and Data only gain CloudFormation exports; KnowledgeBase unchanged; Gateway is all new. The diff showed a Budget replacement only because the shell had a placeholder `BUDGET_EMAIL`: **use the real address at deploy time**.

## Phase 4 (agents) work log, 2026-12-20, session 6
Research and decisions are in `docs/adr/0004-agents-runtime-memory-identity.md` (read it first). Built and tested locally, not deployed:
- **Orchestrator** (`agents/orchestrator/`): LangGraph graph intake → [coverage ∥ fraud ∥ valuation] → adjudicate → commit_decision → human_review (interrupt) → pay_or_close → comms; deterministic `rules.py` decides outcome and every amount; `commit.py` is the only module that touches the adjudicator identity; `service.py` + `app.py` are the Runtime entrypoint (adjudicate / resume).
- **Fraud agent** (`agents/fraud/`): A2A server, deterministic score floor plus a bounded read-only LLM loop.
- **Shared** (`agents/shared/`): schemas, `GatewayClient`, A2A client, M2M token provider, LLM seam with `FakeLLM`, spotlighting, KB search.
- **`record_approval` tool + Cedar P8** (claims-system Lambda, `tool_schemas.py`, `policies/cedar/p8_record_approval.cedar`) with unit tests and live smoke cases.
- **CDK**: `AgentsStack` (2 ARM64 Runtimes, Memory, 2 least-privilege roles, 3-day log groups); the three AgentCore Identity credential providers are in `SecurityStack` so no secret crosses a stack export. `make synth` clean under cdk-nag.
- **Containers**: both ARM64 images build and answer locally (`/ping`, A2A card, unauthenticated call returns a bare error).
- **Evals**: `evals/datasets/agents_seed.jsonl` (5 scenarios + 8 golden claims) run offline end to end in `evals/tests/test_agents_eval.py`. `scripts/demo.py` (`make demo`) runs the 5 scenarios live and writes `docs/results/demo.md`.
- `make destroy` order: **Agents, Gateway, KnowledgeBase, Data, Security** (never exercised; do it in a throwaway moment). Run it when the work block ends.

### Deploy notes (done)
Deployed Security, Gateway and Agents; `BUDGET_EMAIL` was supplied at deploy time only. Live results and the problems found by deploying are at the end of ADR 0004. Models in use: Haiku 4.5 (workers) and Sonnet 4.6 (Adjudicator, judge): the 5.5 family is listed but not enabled for this account.
Later phases: 5 guardrails and safety, 6 observability and evals, 7 UI and polish.

Other pending items: implement `make verify-teardown`; **`make destroy` has never been run, test it in a throwaway moment before relying on it** (order: Gateway, KnowledgeBase, Data, Security; the Cohere agreement and CDKToolkit stay); add gitleaks to CI and pre-commit. Git: everything through Phase 4 is committed and pushed to origin/main (run `make test` before committing; `tests/test_no_secrets.py` guards against ARNs and keys). `/security-review` failed because `origin/HEAD` is not set locally: run `git remote set-head origin -a` first.

## Session handoff notes (read before touching AWS)
- **Phase 4 lessons (details in ADR 0004):** this account can invoke only Haiku 4.5, Sonnet 4.6 and Opus 4.5/4.6 (the 5.5 family is listed but AccessDenied; probe with a tiny `bedrock-runtime converse` call before assuming a model works); AgentCore creates the runtime log group itself (do not pre-create it); a JWT runtime session belongs to one user (use a new session id when a different user calls); a claim's LangGraph thread keeps state, so new runs on a finished claim use a fresh thread; keep model text fields short (strict Pydantic caps fail closed); never pass a secret as a CloudFormation property (stack events keep resolved properties for 90 days).
- **Deploy commands** (the user approves each deploy; set `BUDGET_EMAIL` only in the shell for the command): `npx cdk deploy ClaimCouncil-<Stack> --exclusively --require-approval never` (run long deploys in the background; the Agents stack takes about 5-15 minutes, mostly the image build and runtimes). Tool Lambda code changes need the Gateway stack redeployed; agent code or `config/models.yaml` changes need the Agents stack.
- **Live scripts:** `make smoke` (34 checks, temp users), `make demo` (5 scenarios, real models, writes `docs/results/demo.md`). Both restore seeded claims and delete temp users in `finally`. Debug a single live claim with a throwaway script that imports `scripts.demo` (set `PYTHONPATH=.`); runtime logs: `aws logs tail /aws/bedrock-agentcore/runtimes/<runtime id>-DEFAULT`.
- AWS profile `claimcouncil` (IAM Identity Center SSO, AdministratorAccess), region us-east-1. SSO sessions expire after hours: run `! aws sso login --profile claimcouncil` (the user types this), then `export AWS_PROFILE=claimcouncil AWS_REGION=us-east-1`. Never put the account ID, keys or the user's email in repo files (public repo; `tests/test_no_secrets.py` guards ARNs/keys).
- CDK deploys need `BUDGET_EMAIL` set in the shell or CloudFormation drops the budget in the Security stack. Ask the user for the address at deploy time; do not store it.
- Aurora is at min 0 ACU and may be paused: run `uv run python -m scripts.warmup` before KB or Data API work; use `agents/shared/retriever.py` for retrieval (it retries on resume).
- cdk-nag 3.x: packs register via `Validations.of(app).add_plugins(...)`; suppress with `cdk.Validations.of(x).acknowledge(cdk.Acknowledgment(id=..., reason=...))`. `make synth` errors with "no stacks" only if no stack is defined. `cdk bootstrap` must run outside the project dir.
- macOS `sed -i` needs `sed -i ''`; prefer small Python edits. Ruff is strict (unsafe fixes OK: `uv run ruff check --fix --unsafe-fixes .`).
- Do not deploy, seed, or call paid Bedrock without the user's go-ahead (CLAUDE.md). The user prefers: show synth/resource list and cost, then ask.
- Test suite: `uv run pytest -q` (343 tests, all local, no AWS; `make smoke` is the live one; moto for DynamoDB, cedarpy for Cedar). `make synth` builds the Lambda layer with `uv` (needs network, no Docker); `rm -rf cdk.out` to force a rebuild.
- `cdk diff` is not purely local: it uploads the template to the bootstrap bucket and creates/deletes a CloudFormation change set. With a placeholder `BUDGET_EMAIL` it shows a spurious Budget replacement, and its output contains the deployed email, so never paste that output into repo files. Docs of record: `docs/intent.md`, `docs/spec.md`, ADRs in `docs/adr/`, results in `docs/results/`.

## Blockers
- None for local work. Docker Desktop must be running for `cdk deploy` of the Agents stack (it builds two ARM64 images).
- Node v25.8 is not a jsii-supported version (warning silenced in Makefile/cdk.json). Switch to Node 24 LTS if odd CDK errors appear.

## Live AWS resources
- `ClaimCouncil-Agents` stack (us-east-1, deployed 2026-12-20): AgentCore Runtimes `claimcouncil_orchestrator` (HTTP) and `claimcouncil_fraud` (A2A), AgentCore Memory `claimcouncil_memory`, 2 IAM roles, 2 log-retention custom resources (3-day logs), 2 ARM64 images in the CDK bootstrap ECR repo. ARNs and ids are in the stack outputs. No hourly charges. The Security stack creates 3 AgentCore Identity credential providers (`*-m2m`) through a custom-resource Lambda that reads the secrets from Cognito itself, so they never appear in CloudFormation properties or events (secrets exposed before 2026-12-20's fix stay in old events until `make destroy`). The Gateway stack now has 8 policies including P8 and the `record_approval` tool. Local images `claimcouncil-*:local` exist on the dev machine only.
- `ClaimCouncil-Gateway` stack (us-east-1, deployed 2026-12-20): AgentCore Gateway `claimcouncil-gateway` (id and URL in the stack outputs), policy engine `claimcouncil_engine` with 6 policies, 4 targets, 5 Lambdas (arm64, 3-day logs), 1 Lambda layer, 1 IAM-auth function URL. No hourly charges (per-request only). The Data/Security stacks were also updated (new exports only; Budget unchanged, email taken from the deployed stack, not stored).
- `ClaimCouncil-KnowledgeBase` stack (us-east-1): Bedrock KB `claimcouncil-policy-kb`, data source `policy-docs-clauses`, service role. Vector rows live in the Aurora table and disappear with the cluster. Also: Cohere Rerank 3.5 Marketplace agreement on the account (usage-based; no charge unless used; not removed by `make destroy`).
- `ClaimCouncil-Data` stack (us-east-1): 2 S3 buckets, 5 DynamoDB tables, VPC (2 isolated subnets, no NAT), Aurora PG 16.13 Serverless v2 (min 0 / max 2 ACU, auto-pause 5 min, Data API), DB secret. Idle cost: storage plus about $0.40/month for the secret. **Run `make destroy` when a work block ends** (destroy order: Agents, Gateway, KnowledgeBase, Data, Security). KB table `bedrock_integration.bedrock_kb` (vector(1024), HNSW, GIN full-text 'english', GIN metadata) exists; pgvector 0.8.1.
- `ClaimCouncil-Security` stack (us-east-1): KMS key + alias, Cognito user pool (4 groups, resource server, UI client + 3 M2M clients: orchestrator, fraud, adjudicator; hosted domain), $20 monthly budget. Remove with `make destroy`. NOTE: redeploys need `BUDGET_EMAIL` set or the budget is dropped.
- `CDKToolkit` CloudFormation stack (us-east-1): CDK bootstrap S3 bucket, ECR repo, IAM roles. Created 2026-12-19. Negligible cost. NOT removed by `make destroy`; delete manually only when retiring the whole project.

## Research findings (2026-12-20): Aurora + hybrid search for the KB
- **Hybrid on Aurora is supported:** AWS announced `HYBRID` search for Aurora PostgreSQL KBs in April 2025 (not Zurich/GovCloud). Needs a GIN full-text index on the chunk text: `CREATE INDEX ... USING gin (to_tsvector('simple', chunks))` (docs suggest `'english'` for English content). A third-party source warns of silent fallback to semantic search if the text index is missing, so the plan includes a test that hybrid beats semantic on exact-code queries.
- **KB table prerequisites (from AWS docs):** pgvector >= 0.5.0 (any Aurora PG 16+; 15.4+; 14.9+; 13.12+); RDS Data API enabled; a Secrets Manager secret for a DB user; table columns `id uuid PK`, `embedding vector(1024)` (Titan v2), `chunks text`, `metadata json`, optional `custom_metadata jsonb` (+ GIN index); HNSW index with `vector_cosine_ops`. Table fields can't change after the KB is created. Cluster must be in the same account.
- **0 ACU / auto-pause:** needs Aurora PG >= 16.3 / 15.7 / 14.12 / 13.15. Idle timeout 300 s to 86,400 s. No instance charge while paused; storage still billed. Resume ~15 s (30 s+ after a day paused). An open connection (or RDS Proxy) prevents pausing.
- **Data API wakes a paused cluster:** AWS docs say a Data API request resumes a paused writer. Tested: it returns `DatabaseResumingException` first, then succeeds on retry.
- **CDK:** `rds.DatabaseCluster` has `serverless_v2_min_capacity`, `serverless_v2_auto_pause_duration` and `enable_data_api`, so no custom resource is needed.
- **S3 Vectors rejected:** it is cheaper but supports semantic search only (AWS docs), which defeats the hybrid-RAG requirement.
- **Verified via AWS CLI (2026-12-20, us-east-1):** Aurora PG 16.13-16.16 and 17.4-17.12 all report Serverless v2 `MinCapacity 0.0`, so 0 ACU is available. Pricing (AWS Price List API): **$0.12 per ACU-hour, $0.10 per GB-month storage, $0.20 per million I/Os**.
- **Cost model:** active at the 0.5 ACU floor = $0.06/hour (a 4-hour session is about $0.24); left running 24/7 at 0.5 ACU = about $44/month; paused = storage only (a few GB is well under $1/month). Cluster should be destroyed after each work block anyway.
- **Measured after deploy (2026-12-20):**
  - Data API works on Aurora PG 16.13 Serverless v2 in us-east-1.
  - A new cluster stayed at the 2 ACU max for about 25 minutes (creation + setup work + a lingering connection) before pausing; capacity then showed 0.0. `DBInstanceStatus` stays `available` while paused, so use the `ServerlessDatabaseCapacity` metric to check.
  - **Cold start:** first Data API call on a paused cluster returns `DatabaseResumingException` after ~2.6 s ("resuming after being auto-paused. Please wait a few seconds"); retrying succeeded about 16 s after the first call. Retry logic is therefore required (`scripts/aurora_setup.py` has it).
  - **Bedrock KB retrieval does NOT retry on its own** (verified): first Retrieve on a paused cluster fails after ~4 s with a ValidationException mentioning the resume; a retry ~10 s later succeeded. Handled by `agents/shared/retriever.py`.

## Open questions
0. Request access to the Claude 5.5 models for this account (currently AccessDenied); then set them in `config/models.yaml` and redeploy Agents.
1. **Automated Reasoning guardrails:** availability and cost in us-east-1.
2. **Bedrock KB behavior on a paused Aurora cluster** (Phase 2 test). Fallbacks: warm-up call before KB operations, or min 0.5 ACU during short sessions.
