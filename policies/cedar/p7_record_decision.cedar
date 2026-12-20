// P7: only the adjudicator service identity may write decision fields (decision, payout, fraud
// score). issue_payment later trusts those stored values, so the orchestrator's LLM tool loop
// (a different Cognito client) must not be able to set them. Still needs a verified user.
permit (
  principal == AgentCore::OAuthUser::"{{ADJUDICATOR_CLIENT}}",
  action == AgentCore::Action::"claims-system___record_decision",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
  context.input has acting_user
};
