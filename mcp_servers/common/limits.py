"""Business thresholds. ONE definition: the Lambda, the Cedar policies (rendered by
policies/render.py) and the tool descriptions all read these."""

PAYMENT_LIMIT = 5_000  # USD; above this a senior_adjuster approval is required (FR-6)
FRAUD_LIMIT = 0.7  # fraud score at or above this needs approval (FR-6)
# Automatic payments to one claimant in this window may not add up to more than PAYMENT_LIMIT, so a
# large loss cannot be split into small claims that each pay without a human.
AUTO_PAY_WINDOW_DAYS = 30
# Another claim on the same policy for the same peril this close in time may be the same incident.
DUPLICATE_WINDOW_DAYS = 7
