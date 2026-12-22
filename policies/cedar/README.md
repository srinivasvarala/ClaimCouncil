# Cedar policies

One Cedar statement per file (each becomes one `AWS::BedrockAgentCore::Policy`). Placeholders
`{{GATEWAY_ARN}}`, `{{ORCH_CLIENT}}`, `{{FRAUD_CLIENT}}`, `{{ADJUDICATOR_CLIENT}}`, `{{PAYMENT_LIMIT}}`, `{{FRAUD_LIMIT}}` are filled by `policies/render.py`.

| File | Policy |
|---|---|
| `p1_payment_limit` | P1 payment limit, fraud score, approval |
| `p2_user_tools_need_identity` | P2 user-data tools need a verified user |
| `p3_siu_tools_permit` / `p3_siu_tools_restrict` | P3 SIU tools: fraud agent only |
| `p4_no_paid_via_update` | P4 no PAID status except via `issue_payment` |
| (none) | P5 default deny: AgentCore denies any action without a matching `permit` |
| `p7_record_decision` | P7 only the adjudicator identity writes decision/payout/fraud score |
| `p6_orchestrator_valuation` | orchestrator may call the valuation tools |

Data-dependent rules (claim ownership, stored fraud score, approval records) live in the Lambdas:
so do the filer-cannot-approve rule and the duplicate and 30-day-total checks on
payments (ADR 0008). AgentCore Policy only sees the JWT and `context.input`. See `docs/adr/0003-*`.
