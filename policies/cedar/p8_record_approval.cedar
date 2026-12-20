// P8: the human-in-the-loop approval. Only the orchestrator identity may relay it, only with a
// verified user, and only when that verified user is a senior_adjuster (Cedar sees the groups the
// gateway interceptor injected from the user's token). The Lambda re-checks the group, the stored
// ESCALATED state, the amount binding, and that the approver is not the claimant.
permit (
  principal == AgentCore::OAuthUser::"{{ORCH_CLIENT}}",
  action == AgentCore::Action::"claims-system___record_approval",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
  context.input has acting_user &&
  context.input.acting_user has groups &&
  context.input.acting_user.groups.contains("senior_adjuster")
};
