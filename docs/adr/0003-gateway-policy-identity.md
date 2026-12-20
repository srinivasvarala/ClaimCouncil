# ADR 0003: AgentCore Gateway, Cedar policy and end-user identity

Date: 2026-12-20. Status: accepted for implementation; items marked **unverified** are checked at the first deploy (see STATUS).

## Context
Spec 4.3-4.5 wants every tool behind AgentCore Gateway with Cedar enforcing payment limits, claim ownership and SIU-only tools. The AWS docs (read 2026-12-20) constrain the design:
- AgentCore Policy sees only the inbound JWT (principal `AgentCore::OAuthUser::"<sub>"`, other claims as tags) and the tool arguments (`context.input.*`). There is no entity store, so Cedar cannot look up a claim's owner or stored fraud score.
- Our orchestrator calls the gateway with its own M2M token, so the end user's identity is not in the JWT the gateway sees.
- Lambda targets receive only the tool arguments; JWT claims are not forwarded.
- A REQUEST interceptor receives the request headers (`passRequestHeaders=true`) and can rewrite `params.arguments`.

## Decision
1. **Verified identity via a REQUEST interceptor.** The orchestrator sends its M2M token as `Authorization` and the user's Cognito access token as `X-User-Token`. The interceptor Lambda verifies the user token (RS256 against the pool JWKS, issuer, `exp`, `token_use=access`, `client_id` = UI client) and overwrites `arguments.acting_user = {sub, groups}`. A caller-supplied `acting_user` is always discarded. Tools that need a user are denied when the token is missing or invalid. A prompt-injected or compromised agent therefore cannot claim to be another user.
2. **Two layers of enforcement.** Cedar (gateway): which principal may call which tool, `acting_user` present, payment amount/fraud-score/approval-id rules, no PAID via `update_claim`, default deny. Lambda (data-dependent): claim ownership (`owner == acting_user.sub` unless staff), the *stored* fraud score (never the caller's), the stored approval record (approver in `senior_adjuster`, covers the amount), idempotent single payment via a conditional put, audit write on every allow and deny.
3. **Spec deviations.** There is no `context.user`; identity arrives as `context.input.acting_user`. P2 is split between Cedar (identity must be present) and the Lambda (ownership). P1 is checked in both places.
4. **Valuation** is an OpenAPI target over a Lambda function URL with `AWS_IAM` auth (gateway signs with SigV4, service `lambda`). Fallback: a plain Lambda target.
5. **Agent principals** are identified by Cognito client: for client-credentials tokens `sub` equals the client id, so policies use `principal == AgentCore::OAuthUser::"<client id>"` (**unverified**; fallback `principal.getTag("client_id")`).
6. **Gateway and policy engine use AWS-owned encryption** (fewer key-policy failure modes for a POC). The CMK still encrypts the DynamoDB tables.
7. **Lambda packaging without Docker:** one arm64 / Python 3.12 layer (pydantic, PyJWT) built by `uv pip install --python-platform aarch64-manylinux2014` via CDK local bundling; the functions ship only the `mcp_servers` package (a test asserts it never imports the eval oracle in `data/`).
8. **Policies are validated strictly** (`FAIL_ON_ANY_FINDINGS`, the default). One Cedar statement per `CfnPolicy`; policies depend on all targets because AgentCore generates the schema from the targets' tool schemas.

## Consequences
- Local Cedar tests use `cedarpy` against a schema generated from the same Pydantic models as the tool schemas (`policies/schema.py`), so the policy tests and the deployed tool schemas cannot drift. The real schema is AgentCore's; ours is a mirror.
- `update_claim` can write `fraud_score` and `payout`, which `issue_payment` later trusts. Only the orchestrator principal may call it (Cedar), and the Lambda checks ownership; the weak point is a manipulated orchestrator. Guardrails and evals (Phases 5-6) cover that.
- No tool writes the approval record yet. The HITL step (Phase 4) must add a path, which needs its own tool, Cedar policy and test.
- Pricing (docs): Gateway $0.005 per 1,000 invocations, $0.025 per 1,000 searches, $0.02 per 100 indexed tools per month; Policy $0.000025 per authorization; no hourly charges.

## First deploy results (2026-12-20)
Verified live with the two M2M clients (no user tokens yet):
- **Principal by client id works:** the fraud client may call `vendor_watchlist`; the orchestrator is denied by `p3_siu_tools_restrict`. `tools/list` for the orchestrator shows only its 8 tools (fraud tools are filtered out).
- **Lambda return shape:** the gateway wraps our JSON string as MCP `content[0].text` with `isError:false`; business denials from the Lambda arrive as `{"ok":false,...}` inside that text (clients must parse it).
- **Interceptor deny works:** `get_claim` without `X-User-Token` returns JSON-RPC error `-32001 "verified user identity required"`. Cedar denials return `-32002 "Tool Execution Denied ... [Policy evaluation denied due to <policy>]"`.
- **Valuation:** OpenAPI target to the Lambda function URL with SigV4 (`service=lambda`) works.
- **Strict validation rejected the two forbid policies** ("Overly Restrictive": the analyzer reasons about principal types, so `forbid ... unless principal == <client>` and the `status == "PAID"` condition were flagged; the first deploy rolled back cleanly). Forbids now use `validation_mode=IGNORE_ALL_FINDINGS` (schema checks still run); permits keep strict validation.
- No cost surprises: all resources have no hourly charge.

## User-token smoke results (2026-12-20, `make smoke`, 19/19)
- **Cedar sees the interceptor-rewritten arguments.** A claimant's `get_claim` with no `acting_user` in the request passes P2 (`context.input has acting_user`), which only holds if Cedar evaluates the rewritten body. A forged `acting_user` is overwritten (still `forbidden`).
- A user access token alone is rejected by the gateway with 403 `insufficient_scope` (user tokens lack `claimcouncil/gateway.invoke`); no or garbage token gives 401.
- P1: over $5,000, or caller-stated fraud >= 0.7, without `approval_id` is denied by Cedar ("no policy applies... denied by default": there is no matching permit, which is how P1 denies). A caller lying about the fraud score loses to the stored score (Lambda). With a valid stored approval the payment succeeds once; a second payment is rejected.
- P3: the orchestrator is denied `claim_history` (`p3_siu_tools_restrict`); the fraud agent can call it but not claims-system tools.
- P4: `update_claim` with status PAID is blocked by `p4_no_paid_via_update` (Cedar), before the Lambda is reached.
- `x_amz_bedrock_agentcore_search` is not blocked by the default deny for the orchestrator (the gateway handles it natively); it was not examined further.
- The UI client now allows `ADMIN_USER_PASSWORD_AUTH` (IAM-gated) for the smoke script, which creates one temporary user per group with a random password, then restores the seeded claims and deletes the users.

## Code-review fixes (2026-12-20, after the first deploy; `make smoke` 26/26)
- **Decision writes are separated by identity (P7).** `update_claim` used to let a claim's owner write `fraud_score`, `payout` and `status`, which `issue_payment` trusts, so a prompt-injected orchestrator could set score 0 / payout N and then pay it with no approval. Now `update_claim` only moves NEW / UNDER_REVIEW / CLOSED, and a new `record_decision` tool writes decision, payout and fraud score. Cedar permits it only for a new `adjudicator` M2M client. Phase 4 contract: the LLM tool loop uses the orchestrator client; only deterministic adjudication code uses the adjudicator client (the client secret never reaches a prompt or tool list). `issue_payment` additionally requires status APPROVED.
- `issue_payment` writes the payment row and sets PAID in one DynamoDB transaction (conditioned on APPROVED and not already paid); `update_claim` and `record_decision` cannot touch a paid claim; responses never include the `approval` record.
- The interceptor injects `acting_user` only into tools whose schema declares it (not valuation or search) and always strips a caller-supplied one. The user-required list, `acting_user`-accepting list, Cedar actions and the Lambdas' `require_user` checks are kept in sync by a test (`tests/mcp/test_boundaries.py`).
- Invalid input and internal errors are audited (`INVALID`, `ERROR`), not just denials. The payment limit and fraud threshold have one definition (`mcp_servers/common/limits.py`), rendered into the Cedar policy and the tool description.
- **Not changed, on purpose:** `ADMIN_USER_PASSWORD_AUTH` stays on the UI client. A separate smoke-test client would also have to be trusted by the interceptor (the identity source), which widens the trust surface; the flag only works for callers holding IAM `AdminInitiateAuth`, who can already create users and set passwords in the pool. Revisit (disable it after smoke tests) before any production use.
- Remaining limit: the adjudicator identity can set any decision, so Phase 4 must call `record_decision` only from code that has validated the Adjudicator's output (guardrails in Phase 5 and evals in Phase 6 cover the model side).
