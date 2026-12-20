"""Deterministic fraud floor (SIU rules). The LLM can raise the score a bounded amount for
narrative red flags but can never lower it, so a manipulated model cannot hide a known signal.
Written independently of the eval oracle in data/ground_truth.py."""

from agents.shared.schemas import FraudAssessment, FraudRequest

NEW_POLICY_DAYS, NEW_POLICY_WEIGHT = 30, 0.35
WATCHLIST_WEIGHT = 0.40
REPEAT_CLAIMS, REPEAT_WEIGHT = 2, 0.20
LATE_REPORT_DAYS, LATE_REPORT_WEIGHT = 60, 0.10
MAX_LLM_UPLIFT = 0.30


def floor(request: FraudRequest, vendor_watchlisted: bool) -> FraudAssessment:
    signals: list[tuple[float, str]] = []
    if (request.loss_date - request.policy_start_date).days < NEW_POLICY_DAYS:
        signals.append((NEW_POLICY_WEIGHT, "loss within 30 days of policy start"))
    if vendor_watchlisted:
        signals.append((WATCHLIST_WEIGHT, f"vendor {request.vendor_id} is on the watchlist"))
    if request.prior_claims_12m >= REPEAT_CLAIMS:
        signals.append((REPEAT_WEIGHT, "two or more claims in the last 12 months"))
    if (request.report_date - request.loss_date).days > LATE_REPORT_DAYS:
        signals.append((LATE_REPORT_WEIGHT, "reported more than 60 days after the loss"))
    score = round(min(1.0, sum(w for w, _ in signals)), 2)
    return FraudAssessment(score=score, signals=[s for _, s in signals])


def merge(base: FraudAssessment, llm: FraudAssessment | None) -> FraudAssessment:
    """Final score = max(floor, LLM score capped at floor + MAX_LLM_UPLIFT). Never below the floor."""
    if llm is None:
        return base
    score = max(base.score, min(llm.score, round(base.score + MAX_LLM_UPLIFT, 2)))
    extra = [s[:200] for s in llm.signals if s not in base.signals]
    return FraudAssessment(
        score=round(min(1.0, score), 2),
        signals=(base.signals + extra)[:12],
        rationale=llm.rationale[:600],
    )
