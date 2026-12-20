// P4: update_claim can never set status PAID. Only issue_payment (gated by P1) may.
forbid (
  principal,
  action == AgentCore::Action::"claims-system___update_claim",
  resource == AgentCore::Gateway::"{{GATEWAY_ARN}}"
)
when {
  context.input.status == "PAID"
};
