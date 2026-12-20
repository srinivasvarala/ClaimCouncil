// P3 (forbid half): nobody but the fraud agent, whatever other permits exist or get added.
forbid (
  principal,
  action in [
    AgentCore::Action::"fraud-signals___claim_history",
    AgentCore::Action::"fraud-signals___vendor_watchlist"
  ],
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
unless {
  principal == AgentCore::OAuthUser::"{{FRAUD_CLIENT}}"
};
