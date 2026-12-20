"""Business thresholds. ONE definition: the Lambda, the Cedar policies (rendered by
policies/render.py) and the tool descriptions all read these."""

PAYMENT_LIMIT = 5_000  # USD; above this a senior_adjuster approval is required (FR-6)
FRAUD_LIMIT = 0.7  # fraud score at or above this needs approval (FR-6)
