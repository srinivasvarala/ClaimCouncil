# CLAUDE.md: ClaimCouncil

Governed multi-agent insurance claims adjudication on Amazon Bedrock AgentCore + LangGraph. A portfolio POC (not production) deployed with AWS CDK (Python) and torn down after use.

## Read first (in this order)
- `docs/intent.md`: why this project exists, scenarios, success criteria, non-goals
- `docs/spec.md`: requirements (FR/NFR), design, acceptance criteria
- `docs/STATUS.md`: current phase, done, next, blockers, open questions. **Update it at the end of every work session.**

## Stack
- Python 3.12, `uv` for dependencies (`uv.lock` committed)
- AWS CDK (Python), region `us-east-1`
- Bedrock AgentCore (Runtime, Gateway, Identity, Memory, Policy, Evaluations, Observability)
- LangGraph for orchestration, our own `GatewayClient` (JSON-RPC over httpx) for MCP because `langchain-mcp-adapters` is archived (ADR 0004), A2A for the Fraud agent
- Every decision is written with its record (ADR 0009); autonomy levels and the kill switch live in the controls table, which no agent role may touch (ADR 0010). `make replay`, `make autonomy`, `make bakeoff` (paid).
- Bedrock models, cost-tiered (Nova Lite / Claude Haiku workers; Sonnet only for Adjudicator and eval judge). Model IDs live in `config/models.yaml`
- Bedrock KB on Aurora Serverless v2 pgvector (hybrid search), DynamoDB on-demand, S3, Lambda, Cognito
- Cedar for tool-level policy, Bedrock Guardrails (incl. Automated Reasoning)

## Layout (target)
`infra/` CDK app · `agents/{orchestrator,fraud,shared}` · `mcp_servers/` · `policies/` (cedar + tests, guardrail rules) · `data/` synthetic data · `evals/` · `ui/` · `docs/`

## Commands (Makefile, once created)
`make test` · `make synth` · `make data` · `make corpus` · `make seed` (dry run; `APPLY=1` writes) · `make smoke` (live gateway auth matrix incl. `record_approval`; creates and deletes temp Cognito users, costs under a cent) · `make demo` (live: the 5 scenarios through the deployed orchestrator, costs cents, writes `docs/results/demo.md`; deploy first) · `make redteam` (live: the 25-case live adversarial set in `evals/datasets/adversarial.jsonl`, costs cents to dollars, writes `docs/results/redteam.md`; needs the Phase 5 deploy) · `make deploy` · `make destroy` (leaves CDK helper Lambda log groups, delete by hand; see STATUS). A rebuild needs manual steps around `make deploy`: README "Try it" · `make bootstrap` (already done). Scripts: `scripts/warmup.py`, `scripts/ingest.py [--reset]`, `scripts/aurora_setup.py`; eval: `make eval` (the scorecard: 40 golden claims, the red team and retrieval against spec 4.9; scripted models by default, free, writes `evals/SCORECARD.md`; `LIVE=1` uses real Bedrock models and a Sonnet judge, costs about $1-2, writes `evals/SCORECARD.live.md`) and `uv run python -m evals.retrieval_eval`. Tracing: spans come from `agents/shared/telemetry.py` (ids and numbers only, never claim text). Agents live in `agents/` (offline tests in `tests/agents/` use scripted models, real tools on moto and real Cedar); seed evals in `evals/datasets/agents_seed.jsonl`. Tool Lambdas live in `mcp_servers/`, Cedar in `policies/cedar/` (one statement per file, tested with cedarpy). UI (FR-11, ADR 0007): `make ui` (Streamlit on localhost against the deployed stack; live, asks first, cents per claim), `make ui-offline` (scripted models on moto, free), `make cli ARGS="--offline demo"` (free; without `--offline` it is live and asks first); code in `ui/` (logic in `client.py`, `session.py`, `backends.py`; `app.py` only renders), shared live helpers in `scripts/live.py`. `make verify-teardown` (read-only; lists what `make destroy` left: tagged resources, stacks, Transaction Search, name probes for AgentCore, Aurora, IAM, log groups and more; exit 0 clean, 1 leftovers, 2 a check could not run; `scripts/verify_teardown.py`). Everything in the Makefile is now implemented.

## Conventions
- **Cost first.** No NAT gateway, no OpenSearch Serverless, no always-on compute. Prefer scale-to-zero or pay-per-use. Log retention 3 days. Ask before adding anything with an hourly charge.
- **Everything in CDK.** No console-only changes. All resources `RemovalPolicy.DESTROY` and tagged `project=claimcouncil`.
- **LLMs never authorize money.** Payments go only through the `issue_payment` MCP tool, which Cedar gates. Never bypass this for convenience.
- **Every model call goes through `GuardedLLM`; a guardrail intervention fails closed (ESCALATE) and is never retried** (ADR 0005).
- **New tool → Cedar policy + unit test.** **New agent behavior → eval case.** **New prompt input from users → treat as untrusted and spotlight it.**
- Validate all tool I/O with Pydantic; fail closed.
- Synthetic data only. No real PII, no secrets, account IDs or ARNs with account numbers in the repo (public GitHub).
- Don't hardcode model IDs or region; read from config.
- Keep changes small and tested. Run `make test` (ruff, mypy, pytest, cdk synth with cdk-nag) before calling work done.
- Decisions with trade-offs go in `docs/adr/NNNN-title.md`.

## Working rules
- Check the AWS docs for current AgentCore and Bedrock API/CDK shapes before writing code. These services are new and change quickly; don't rely on memory.
- Never run `cdk deploy`, create AWS resources, or call paid Bedrock models without the user's go-ahead in that session. `cdk synth` and local tests are fine.
- Always finish a session with `make destroy` guidance, and note any live resources in `docs/STATUS.md`.
