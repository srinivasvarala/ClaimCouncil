// The valuation tools are pure calculations with no user data: the orchestrator may call them.
permit (
  principal == AgentCore::OAuthUser::"{{ORCH_CLIENT}}",
  action in [
    AgentCore::Action::"valuation___estimate_repair",
    AgentCore::Action::"valuation___depreciate"
  ],
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
);
