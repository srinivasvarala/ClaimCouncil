// P1: only the orchestrator may pay, only with a verified user, and only when the payment is
// small and low-risk OR a senior-adjuster approval id is supplied. The claims-system Lambda
// re-checks the stored fraud score and the approval record (Cedar cannot read the database).
permit (
  principal == AgentCore::OAuthUser::"{{ORCH_CLIENT}}",
  action == AgentCore::Action::"claims-system___issue_payment",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
  context.input has acting_user &&
  (
    (context.input.amount <= {{PAYMENT_LIMIT}} &&
      context.input.fraud_score.lessThan(decimal("{{FRAUD_LIMIT}}"))) ||
    (context.input has approval_id && context.input.approval_id != "")
  )
};
