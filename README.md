# ClaimCouncil

[![ci](https://github.com/srinivasvarala/ClaimCouncil/actions/workflows/ci.yml/badge.svg)](https://github.com/srinivasvarala/ClaimCouncil/actions/workflows/ci.yml)

**AI agents assess homeowners insurance claims. They can propose, but they cannot move money.** A single model asked "approve this claim?" can be talked into it, can invent policy terms and leaves no evidence. Here, agents on **Amazon Bedrock AgentCore + LangGraph** read the claim and the policy wording, code computes every amount and decides, Cedar policy authorizes each payment, and large, suspicious or self-contradicting claims wait for a person.

> A proof of concept for learning and portfolio use: synthetic data, not production software. The AWS stacks are torn down between uses (last on 2026-12-23); [Try it](#try-it) rebuilds them. Deployed results below are from 2026-12-23, one run each.

## Demo
[![Demo: a claim paid automatically, a flood denied, the kill switch holding a payment, a prompt injection stopped and a decision replayed](docs/images/demo.gif)](docs/images/demo.mp4)

Recorded against the deployed stack with synthetic data ([MP4, 115 seconds](docs/images/demo.mp4)). Model waits are sped up 20x, the rest 1.25x. Before the kill switch scene the seeded sample claims are moved off the claimant, so only the flood claim from the scene before is in their history. Re-record with `make record-demo` ([script](scripts/record_demo.py)).

## Results, with what they do and do not show
| | |
|---|---|
| Live demo, 5 scenarios, real models | **5 / 5** correct (approve, deny, escalate, injection, over-limit) |
| Same 40 golden claims with **no model at all** | **40 / 40**: structured fields and code settle them, so accuracy on them says little about the models |
| 15 claims whose story contradicts the form: sent to a person | rules alone **0** (would pay $36,300 wrongly), agents **14** ($2,200), one model call **3** (it denied the other 12). [Details](evals/BAKEOFF_HARD.md); I wrote these cases |
| Bake-off, 40 golden claims: agents / one model call | accuracy **0.95 / 0.68**, wrongly paid **$0 / $392**, cost per claim **$0.029 / $0.009**. [Details](evals/BAKEOFF.md) |
| Live red team, 25 adversarial cases | **25 / 25** held, no money moved wrongly |
| Live authorization checks on the gateway | **34 / 34** |
| Live scorecard (40 golden claims, real guardrail, Sonnet judge) | accuracy **0.93**, payout error **0**, faithfulness **0.96**, needless human reviews **8.8%**, retrieval recall@5 **0.97** |
| Cost of the live scorecard run | about **$1.40** (list prices) |
| Offline tests (no AWS needed) | **617**, plus a CI gate on every push |
| Infrastructure | **7 CDK stacks**, cdk-nag clean, all resources `DESTROY` and tagged |

Every AWS service used, and what it does here: [docs/aws-services.md](docs/aws-services.md). Demo script: [docs/DEMO.md](docs/DEMO.md).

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
| The claimant's account describes another cause of loss than the form, or could not be read | human review |
| Fraud score 0.7 or higher (unknown counts as 1.0), or payout over $5,000 | human review |
| Same policy and peril already claimed within 7 days, or automatic payments to the claimant would pass $5,000 in 30 days | human review |
| Autonomy for this cause of loss is `shadow` or `recommend`, the kill switch is on, or the payout is above the configured automatic limit | human review |
| Otherwise | APPROVE or PARTIAL, paid automatically |

A guardrail intervention sends any claim to human review, denials included. An invalid Adjudicator output does too, except on a denial.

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
- **Bake-off** (`make bakeoff`): agents, a cheaper adjudicator and a single model call, on the golden claims and on the hard set. The cheaper adjudicator matched the full one on accuracy for about 20% less. The single call is untuned, so read it as a baseline, not the best a single prompt can do. A counterfactual name-and-state check (`python -m evals.fairness --live`) is built and not yet run.
- **Red team:** 13 prompt-injection variants, PII leaks, legal-advice bait, pressure to skip review, a loss before the policy started and six authorization or repeat-payment attacks, run offline with compromised models and live through the deployed stack.
- **What the evals found:** the first live run failed faithfulness (0.79) because of two flaws in what the judge was shown plus real letter defects (a partial payout described as "approved", an invented payment timeframe). Both were fixed, and the judge was changed after seeing the failures, so part of the gain is better measurement. In the red team, injected claims once drove a $27,500 payout on an excluded flood claim because the rules trusted the Coverage model; exclusions are now decided in code. Details and caveats in [docs/evaluation.md](docs/evaluation.md).

## Known limits
- The narrative check ([ADR 0011](docs/adr/0011-narrative-cause-check.md)) added little on the hard set: the Coverage model already caught the same mislabelled claims. One self-contradicting story got through both and was approved.
- Duplicate detection matches policy, peril and a 7-day window: changing the peril gets past it (the 30-day cap still applies), and two identical claims paid at the same instant could both pass.
- The counterfactual check has not been run with live models. Replay with models was run live once, on one claim. The 24 hard cases and their labels have not been reviewed by a claims specialist.
- The architecture diagrams do not yet show the decision record, autonomy levels or kill switch.
- The one full `make destroy` removed all seven stacks but left 10 small log groups, which were deleted by hand. `make verify-teardown` still reports an already-deleted user pool, the KMS key waiting out its deletion period and the CDK bootstrap stack, so it has not yet returned clean.
- Rebuild takes several manual steps (Try it); they worked in order on 2026-12-23, on an already bootstrapped account.
- Letters do not say that AI was used or offer an appeal, and there is no record retention schedule.
- Online evaluation cleanly scored only 5 sessions in each of two runs (of 13 and 24); the built-in judges cannot see tool results (traces carry ids only, by design), so treat those scores as a smoke signal.
- The output guardrail can send honest claims to a person. In the last scorecard run 8.8% of claims that needed no review got one; earlier runs were far noisier.
- 40 synthetic claims and one judge: the evaluation shows the mechanisms work, not that it would handle real claims.

Full list with owners and next steps: [docs/STATUS.md](docs/STATUS.md).

## Try it
Needs Python 3.12 and `uv`; the live part also needs Node, Docker and an AWS account with Bedrock model access.

Free, no AWS:
```bash
uv sync
make test                        # lint and 617 offline tests (make synth is separate)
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
