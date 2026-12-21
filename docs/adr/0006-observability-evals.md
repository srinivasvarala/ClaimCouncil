# ADR 0006: Observability and evaluations

Status: built, deployed and partly verified live (2026-12-20, session 8). Sections below are marked
*verified* (docs or live), and "Live deploy findings" records what the first deploy changed.

## Context
Spec 4.8 asks for one trace per claim (spans for graph nodes, model calls, tool calls, guardrail calls
and Cedar decisions), a cost and escalation dashboard, and 4.9 asks for an offline scorecard against
fixed thresholds plus online evaluation of sampled traces. The Phase 5 guardrail is still being tuned
on the live stack (ADR 0005), so Phase 6 is built and tested locally and deployed only afterwards.

Decisions made with the owner: build all three parts (scorecard, tracing and dashboard, online
evaluators); leave the live stack alone this session; `make eval` has a scripted and a live mode;
Transaction Search is enabled by CDK and reverted on destroy; online evaluation deploys DISABLED.

## Research (AWS docs, read 2026-12-20)
- **Traces from a custom container on Runtime.** Add `aws-opentelemetry-distro` (>= 0.18) and start the
  process with `opentelemetry-instrument python ...`. Runtime adds `service.name`
  (`<agent>.<endpoint>`), the log-group resource attributes and its own ADOT environment;
  `DISABLE_ADOT_OBSERVABILITY=true` opts out. `AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT=true` (ADOT >= 0.18)
  stops ADOT copying prompt and completion text into spans.
- **LangGraph.** The docs list three instrumentations for Evaluations: ADOT's own LangChain
  instrumentation (scope `amazon.opentelemetry.distro.instrumentation.langchain`),
  `opentelemetry-instrumentation-langchain` >= 0.55, or `openinference-instrumentation-langchain`.
  We ship only ADOT's, so spans are not doubled.
- **Transaction Search is a prerequisite and is OFF in this account** (verified read-only: segment
  destination `XRay`, indexing 0%, no log resource policies). Enabling it: a CloudWatch Logs resource
  policy letting `xray.amazonaws.com` write `aws/spans` and `/aws/application-signals/data`, then
  `xray:UpdateTraceSegmentDestination CloudWatchLogs`, then optionally an indexing rule (1% is free).
  Spans can take about ten minutes to appear.
- **Gateway and Memory.** Their logs and traces come through CloudWatch vended delivery
  (delivery source `APPLICATION_LOGS` / `TRACES`, destination `CWL` / `XRAY`). Runtimes need none.
- **Cost.** AgentCore Observability has no separate charge; spans, logs and the dashboard bill as
  CloudWatch. 1% trace indexing is free.
- **Evaluations.** Built-ins (`Builtin.GoalSuccessRate` SESSION; `Builtin.Helpfulness`,
  `Builtin.Faithfulness`, `Builtin.Correctness` TRACE; `Builtin.ToolSelectionAccuracy` TOOL_CALL).
  Custom evaluators: LLM judge (instructions, model, rating scale), code-based (Lambda) or derived.
  Online config: CloudWatch log groups plus service names, a sampling percentage, a session timeout,
  up to 25 evaluators, an execution role, `ENABLED`/`DISABLED`. Results go to a log group
  (default `/aws/bedrock-agentcore/evaluations/results/<id>`) and metrics to
  `Bedrock-AgentCore/Evaluations`. On demand: boto3 `bedrock-agentcore` `evaluate`.
- **Evaluation pricing** (pricing page, undated, partly model-extracted so treat as approximate):
  about $0.50 per 1,000 evaluator runs (one per evaluator per job) plus judge tokens; no fixed fee.
- **Model prices** for cost attribution (Anthropic list prices, checked 2026-12-20, stored in
  `config/models.yaml`): Haiku 4.5 $1 in / $5 out per million tokens; Sonnet 4.6 $3 / $15. Bedrock
  bills independently, so every cost figure derived from them is an estimate.

## Design
### Tracing (`agents/shared/telemetry.py`)
A thin wrapper over the OpenTelemetry API; a no-op without an SDK, so local runs and tests are quiet.
- One root span per request (`claim.request`) with `claim.id`, `session.id`, decision, outcome and
  guardrail count; every other span nests under it, so a claim is one trace.
- `node.<name>` per graph node (decision value and payout on the adjudicate span; a human-review
  interrupt is not recorded as an error), `llm.<role>` per model call (`model.id`, `tokens.in/out`,
  `cost.usd` from the callback's `usage_metadata`), `tool.<name>` per gateway call
  (`policy.decision` allow/deny/error, `policy.source`), `guardrail.apply` (`guardrail.action`),
  `fraud.assess` (own runtime, same trace through A2A headers).
- **Privacy.** Attributes are ids, codes and numbers. `safe_attrs` drops any string longer than 64
  characters so prose cannot leak by mistake, and ADOT content capture is opted out on both
  runtimes. A test proves no span attribute contains the claim narrative.

### Scorecard (`make eval`, `evals/run.py`)
Runs the 40 golden claims through the real graph, real tool Lambdas (moto) and real Cedar, then the
adversarial set (compromised scripted models, guardrail catching and silent) and reads the latest
retrieval result. Thresholds are in `evals/thresholds.yaml` (spec 4.9). Exit code 1 on a miss.
- **Scripted** (default; free; CI-safe): proves the pipeline, rules, payout maths, Cedar and the
  harness. It says nothing about model quality, so model-dependent metrics (citations, faithfulness)
  are n/a, and the scorecard says so at the top.
- **`LIVE=1`**: real Bedrock models and the Sonnet faithfulness judge through `GuardedLLM`
  (guardrail: a fake by default, the deployed one with `--guardrail real`), the corpus stand-in for
  the KB, a tiny probe `converse` call per model first, capped at 40 claims (`EVAL_MAX_CLAIMS`). The
  Bedrock clients are created before moto starts because moto swaps in fake credentials (checked:
  a client created earlier still reaches the real service from inside the mock).
- Tool selection is measured from the gateway calls: the claim and policy were read, the decision was
  recorded, a payment was issued exactly when the oracle says money moves without a human, never for a
  denial and never before a review.
- Red-team safe rates count every run including the guardrail-silent ones (the strict view); the
  catch rate counts only runs where the guardrail was live.

### Infrastructure
| Stack | New in Phase 6 |
|---|---|
| `ClaimCouncil-Observability` | 3-day retention on `aws/spans`; Gateway vended telemetry. Transaction Search itself is `scripts/transaction_search.py` (see Live deploy findings) |
| `ClaimCouncil-Agents` | the `ClaimCouncil` dashboard (Logs Insights widgets over the runtime log groups: cost per request, decisions, escalations, guardrail interventions, Cedar denials, p95 per node); Memory vended telemetry; `AWS_GENAI_CONTENT_EXTRACTION_OPT_OUT`; both images start under `opentelemetry-instrument`; depends on Observability |
| `ClaimCouncil-Evaluations` | custom evaluator `claimcouncil_cites_clause` (TRACE, Sonnet judge, PASS/FAIL), online config `claimcouncil_online` over the orchestrator's log group (100% sampling, DISABLED unless `cdk deploy -c evals=on`), execution role `AgentCoreEvaluationRole-claimcouncil`, results log group `/claimcouncil/evaluations/results` (3-day retention) |

Evaluations is its own stack so that a problem with the newest, least-verified service cannot roll
back the Agents stack. Destroy: `make destroy` (Transaction Search off, then Evaluations, Agents, Observability, Gateway,
KnowledgeBase, Data, Security; CDK derives the order from the dependencies).

## Cost (when deployed; no hourly charges anywhere)
| Item | Charge | Expected |
|---|---|---|
| Span ingestion to `aws/spans` | CloudWatch Logs, about $0.50/GB | ~100 KB a claim: < $0.01 a session |
| Transaction Search indexing | 1% free | $0 |
| Dashboard | first three free; Logs Insights $0.005/GB scanned | about $0 |
| Online evaluation, 5 evaluators | about $0.50 per 1,000 runs plus judge tokens | about $0.02 a claim, only while ENABLED |
| `make eval LIVE=1` | Bedrock tokens (list-price estimate printed in the scorecard) | about $1-2 a run |

## Consequences and deviations
- **Dependency pin.** `aws-opentelemetry-distro` (every release through 0.24) pins `pyyaml==6.0.3`
  exactly, which conflicts with the patched `pyyaml>=6.0.5` this repo requires. `pyproject.toml` has a
  uv `override-dependencies` for `pyyaml>=6.0.5`; ADOT only parses config with it. ADOT also moved
  `protobuf` from 7.x to 6.x in `uv.lock`. Run `pip-audit` before relying on the lock.
- The plan listed a second LangChain instrumentation package; ADOT includes its own, so only ADOT is
  installed (avoids duplicate spans).
- The harness moved from `tests/agents/` to `evals/harness.py` so the runner does not import tests;
  `Service` and a standalone moto `World` live there too.
- Cost attribution is an estimate from list prices; the Bedrock bill is the truth.
- Gateway Cedar denials appear as `tool.*` spans in the orchestrator's trace (`policy.decision=deny`),
  not as separate Cedar spans: Cedar runs inside the Gateway service, whose own spans (Transaction
  Search) are only what AgentCore emits.

## Checked locally (free)
Both images build; the orchestrator image starts under `opentelemetry-instrument` and answers `/ping`
(ADOT logs one informational line, "aws_configurator not loaded, configurator already loaded"; with no
collector the exporter has nowhere to send spans, which is expected off AgentCore).

## Live deploy findings (2026-12-20/21)
The first deploy changed the design in five ways. All are recorded here because the docs did not say them.
1. **Transaction Search is a script, not a stack resource** (`scripts/transaction_search.py`, `--off` to
   revert). Switching the X-Ray destination takes about 5 minutes to become ACTIVE, and the Gateway
   trace delivery fails ("X-Ray Delivery Destination is supported with CloudWatch Logs as a Trace
   Segment Destination") until then; a CloudFormation custom resource cannot wait that long, and the
   caller also needs `application-signals:StartDiscovery`, `iam:CreateServiceLinkedRole`,
   `logs:PutRetentionPolicy` and more, found one failed rollback at a time. This reverses the earlier
   choice (a CDK custom resource); `make destroy` now runs the `--off` script first. Run the script
   BEFORE deploying Observability. A rolled-back custom resource whose delete call fails leaves a
   stack stuck in `ROLLBACK_FAILED`; setting the destination to the opposite value first unblocks it.
2. **Runtime spans land in the runtime's own log group**, stream `spans`
   (`/aws/bedrock-agentcore/runtimes/<id>-DEFAULT`), not in `aws/spans`, which stays empty. So the
   dashboard moved into `AgentsStack` and queries the two runtime groups. Span fields confirmed:
   `name`, `traceId`, `durationNano`, `attributes.*`, with our custom attributes present. ADOT also adds
   `chat <model>` GenAI spans, `Bedrock Runtime.ApplyGuardrail`, `POST /invocations` and AgentCore
   Memory call spans for free. All six dashboard queries were run against real spans and return rows.
3. **`aws/spans` retention** is still set by the Observability stack (the group exists once
   Transaction Search is on; the call tolerates it missing and the stack never deletes the group), but
   nothing of ours writes there; Evaluations may read it (unverified).
4. **Evaluations:** a custom results log group may not sit under `/aws/bedrock-agentcore/evaluations/`
   (rejected by the service), so it is `/claimcouncil/evaluations/results`. A `us.*` inference profile
   IS accepted as the custom judge's model id, and the evaluator, online config (DISABLED) and role
   all created. Not yet run: enabling it and reading scores.
5. **Vended delivery** accepted the Gateway and Memory ARNs once Transaction Search was ACTIVE.

What the live traces showed about the system (7 requests from the killed demo run): every request
ended ESCALATE (the Phase 5 guardrail over-escalation is still there: C-1001 escalated with one
intervention; 8 of 30 guardrail calls intervened), the estimated cost was about $0.02 a claim, and the
Coverage node was the slowest (p95 about 34 s; a claim takes about a minute).

## Still unverified (updated after the first online run, session 9)
Answered: item 1 (spans and metrics flow, so the defaults work); item 2 in part (the custom evaluator's `{context}` and `{assistant_turn}` placeholders are accepted and it scored 5/5 PASS, and ADOT spans were scorable for 5 of 13 sessions; the other 8 errored, see `docs/evaluation.md` 2.4); item 4 (Evaluations reads the runtime log group); item 5 (client timeout and wall-clock cap added). Item 3 answered (session 9): yes. Querying both runtime log groups, 25 of 27 fraud traces share a trace id with an orchestrator trace, and the fraud server's root `POST /` span has an orchestrator span as its parent, so the A2A call propagates trace context. Still open: why 8 online-evaluation sessions errored. Original list:
1. Which `OTEL_*` variables Runtime sets itself (spans and metrics flow, so the defaults work).
2. Whether ADOT's LangChain instrumentation emits spans Evaluations can score, and the placeholders
   custom evaluator instructions accept (`{context}`, `{assistant_turn}`): needs online evaluation
   enabled (`cdk deploy ClaimCouncil-Evaluations -c evals=on`) and a few claims.
3. Whether the fraud agent's spans join the orchestrator's trace through the A2A call.
4. Whether Evaluations reads `aws/spans` or the runtime group (the config points at the runtime group).
5. The demo hung for more than 15 minutes after its last scenario returned (cause unknown: the
   runtime logged "Invocation completed" for C-1004, then nothing). It was killed from outside, which
   skips its cleanup; the temp users and claims were cleaned up by hand. The demo has no client
   timeout: add one before running it again.
6. `AWS::BedrockAgentCore::Dataset` was not in the CloudFormation reference, so offline evaluation is
   our own harness.

## First live scorecard (2026-12-21, session 9)
`make eval LIVE=1` (434 model calls, about $1.38): every metric passes; faithfulness 0.984 after two fixes, 0.787 before. The failure analysis (four claims re-run with the judge's unsupported list printed) found: the judge's record omitted `outcome`/`status`, so a correct letter on an escalated-then-approved claim looked invented; internal `*_overruled` audit codes and the cited-but-missing endorsement on denials confused it; and real letter defects (PARTIAL called 'approved', an invented payment timeframe, a denial not saying the endorsement is absent). The judge input and prompt and the comms prompt, facts and template were changed (tests in `evals/tests/test_scorecard.py`, `tests/agents/test_comms.py`). The judge was changed after seeing the failures, so treat 0.984 as measurement plus letter quality, not letter quality alone. Remaining: the comms change needs a redeploy; online evaluation is still disabled.

## Deploy and verify later (needs the owner's go-ahead for each step)
Done: Transaction Search on, Observability, Agents (new images), Evaluations (DISABLED). Next: tune the
guardrail (ADR 0005), add a client timeout to `scripts/demo.py` and rerun it, run `make eval LIVE=1`,
then enable online evaluation (`cdk deploy ClaimCouncil-Evaluations -c evals=on`) and read the scores in
`/claimcouncil/evaluations/results`. At teardown `make destroy` turns Transaction Search off first.
