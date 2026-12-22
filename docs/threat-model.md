# Threat model

STRIDE-lite over the data flows, plus the OWASP Top 10 for LLM applications (2025). Scope: the
deployed POC. It is a self-assessment by the builder, not an independent review or a penetration test.

## Assets and trust boundaries
Assets: claim money, claimant data, fraud signals, decision records, agent credentials.
Boundaries: claimant to Runtime (Cognito JWT), agent to Gateway (machine token plus verified user
token, Cedar), Gateway to tool Lambdas (stored-state checks), operator to account (IAM; out of scope).
Everything a claimant types is untrusted, and so is every model output.

## STRIDE
| Threat | Control | What is left |
|---|---|---|
| Spoofing a user or agent | Cognito JWT on the Runtime; interceptor verifies the user token and overwrites `acting_user`; one M2M client per agent role | User token is forwarded as is, not exchanged for a narrower one |
| Tampering with a decision | Only the adjudicator identity may `record_decision`; record written in the same transaction; hash stored with it | Orchestrator and adjudicator identities share one process. The hash detects edits only against a copy held elsewhere; an account admin can rewrite both |
| Repudiation | Audit row per tool call; decision and review records with versions and trace id | Audit writes fail open; Cedar denials are not in the audit table; no Object Lock |
| Information disclosure | Ownership checks in the Lambdas; claimant responses redacted; no claim text in traces | Raw narrative stays in the claims table and the screened one in records, with no retention limit or erasure |
| Denial of service or wallet | On-demand services, bounded tool loop, budget alarm | No per-user rate or spend limit |
| Elevation of privilege | Default-deny Cedar; payment rules re-checked in the Lambda; no agent can write the autonomy setting | An operator with table access can change anything |

## OWASP LLM Top 10 (2025)
| Risk | Control | What is left |
|---|---|---|
| LLM01 Prompt injection | Delimited and datamarked input, prompt-attack filter, code decides outcome and amounts, red team with compromised models | Injected text can still push a claim to human review |
| LLM02 Sensitive information disclosure | PII masked on input, blocked on output; letter checked for amounts and PII | Names and addresses are not masked |
| LLM03 Supply chain | Locked dependencies, pip-audit, bandit, gitleaks in CI; models pinned by id | No SBOM or image signing |
| LLM04 Data and model poisoning | No training or fine-tuning; corpus is in git and ingested by an operator | No integrity check of the indexed corpus against git |
| LLM05 Improper output handling | Pydantic validation, citations checked against retrieved text, fail closed | |
| LLM06 Excessive agency | Read-only, pinned tools; state changes by code; autonomy levels and kill switch | |
| LLM07 System prompt leakage | No secrets in prompts; letter check | Prompts are public in this repository anyway |
| LLM08 Vector and embedding weaknesses | One synthetic corpus, metadata filter by state | No tenant isolation: one knowledge base |
| LLM09 Misinformation | Code computes amounts; grounding and Automated Reasoning checks | Both are advisory or partial; a wrong "covered" verdict on a mislabelled cause can pay a small claim |
| LLM10 Unbounded consumption | Token caps, at most 4 searches per claim | No per-claimant limit on filings |

## Insurance-specific abuse
| Abuse | Control | What is left |
|---|---|---|
| Filing the same incident twice or splitting a loss | Duplicate window and 30-day automatic-payment total, re-checked at payment | A changed loss type; two payments at the same instant |
| Claiming outside the policy period | Decided by code | Dates are claimant-declared |
| Inflated or invented values | Fraud floor, payment limit | No documents or photos are checked |
| Insider files and approves | `filed_by` refused at approval | Two colluding staff; one approver for any amount |
