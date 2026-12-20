// P3 (permit half): the fraud agent may call the SIU-only signal tools.
permit (
  principal == AgentCore::OAuthUser::"{{FRAUD_CLIENT}}",
  action in [
    AgentCore::Action::"fraud-signals___claim_history",
    AgentCore::Action::"fraud-signals___vendor_watchlist"
  ],
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
);
