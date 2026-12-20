// P2: claim and policy tools run only for the orchestrator and only with a verified user
// identity (injected by the gateway interceptor). "Claimants see only their own claims" is then
// enforced in the Lambda, which compares the stored owner with acting_user.sub.
permit (
  principal == AgentCore::OAuthUser::"{{ORCH_CLIENT}}",
  action in [
    AgentCore::Action::"claims-system___create_claim",
    AgentCore::Action::"claims-system___get_claim",
    AgentCore::Action::"claims-system___update_claim",
    AgentCore::Action::"policy-admin___get_policy",
    AgentCore::Action::"policy-admin___list_endorsements"
  ],
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
  context.input has acting_user
};
