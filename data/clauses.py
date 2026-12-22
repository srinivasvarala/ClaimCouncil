"""Clause catalog shared by the ground-truth rules and the Phase 2 policy-corpus generator.

IDs are what the Coverage agent must cite. Endorsement codes (HO-XX-NN) are exact-match
tokens, which is why hybrid (keyword + semantic) retrieval matters.
"""

CLAUSES: dict[str, str] = {
    "HO3-S1-WATER-SUDDEN": "Sudden and accidental discharge of water from a plumbing system is covered.",
    "HO3-S1-EXCL-SEEPAGE": "Continuous or repeated seepage or leakage over 14 days or more is excluded.",
    "HO3-S1-WIND-HAIL": "Windstorm and hail are covered perils.",
    "HO3-S1-FIRE": "Fire and smoke are covered perils.",
    "HO3-S1-THEFT": "Theft, including attempted theft, is a covered peril.",
    "HO3-S1-VANDALISM": "Vandalism and malicious mischief are covered perils.",
    "HO3-S1-EXCL-FLOOD": "Flood and surface water are excluded unless endorsement HO-FL-01 applies.",
    "HO3-S1-EXCL-EARTHQUAKE": "Earth movement is excluded unless endorsement HO-EQ-01 applies.",
    "HO3-S1-EXCL-SEWER": "Sewer or drain backup is excluded unless endorsement HO-SB-01 applies.",
    "HO3-S1-POLICY-PERIOD": "Only losses that happen during the policy period are covered.",
    "HO3-S1-DEDUCTIBLE": "The policy deductible is subtracted from every covered loss.",
    "HO3-S1-DEPRECIATION": "Contents are settled at actual cash value (depreciated) unless HO-RC-01 applies.",
    "HO3-S1-LIMIT-A": "Dwelling losses are limited to the Coverage A limit.",
    "HO3-S1-LIMIT-C": "Contents losses are limited to the Coverage C limit.",
    "HO3-S1-SUBLIMIT-JEWELRY": "Theft of jewelry is limited to $1,500 unless scheduled under HO-JW-01.",
    "HO-FL-01": "Flood Coverage Endorsement: adds flood coverage up to $50,000 per loss.",
    "HO-EQ-01": "Earthquake Coverage Endorsement: adds earth movement coverage up to $100,000.",
    "HO-SB-01": "Sewer Backup Endorsement: covers sewer or drain backup up to $10,000.",
    "HO-RC-01": "Replacement Cost Contents Endorsement: contents settled without depreciation.",
    "HO-JW-01": "Scheduled Jewelry Endorsement: jewelry theft limit raised to $10,000.",
}
ENDORSEMENT_LIMITS = {"HO-FL-01": 50_000, "HO-EQ-01": 100_000, "HO-SB-01": 10_000}
JEWELRY_SUBLIMIT = 1_500
JEWELRY_SCHEDULED_LIMIT = 10_000
HUMAN_REVIEW_PAYOUT = 5_000
FRAUD_ESCALATION = 0.7
