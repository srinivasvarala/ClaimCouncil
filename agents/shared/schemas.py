"""Shared Pydantic models. All data is synthetic."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

CauseOfLoss = Literal[
    "water_sudden",
    "water_gradual",
    "flood",
    "wind_hail",
    "fire",
    "theft",
    "vandalism",
    "earthquake",
    "sewer_backup",
]
PropertyType = Literal["dwelling", "contents", "jewelry"]
Decision = Literal["APPROVE", "PARTIAL", "DENY", "ESCALATE"]


class Policy(BaseModel):
    policy_id: str
    holder_name: str
    claimant_sub: str  # placeholder id; replaced by the Cognito `sub` when users are seeded
    state: str
    form: Literal["HO-3"] = "HO-3"
    coverage_a_dwelling: int
    coverage_c_contents: int
    deductible: int
    start_date: date
    endorsements: list[str] = Field(default_factory=list)


class Vendor(BaseModel):
    vendor_id: str
    name: str
    watchlisted: bool
    reason: str | None = None


class Claim(BaseModel):
    claim_id: str
    policy_id: str
    claimant_sub: str
    loss_type: CauseOfLoss
    property_type: PropertyType
    loss_date: date
    report_date: date
    claimed_amount: int
    item_age_years: int = 0
    vendor_id: str | None = None
    prior_claims_12m: int = 0
    description: str  # FNOL free text: UNTRUSTED input
    tags: list[str] = Field(default_factory=list)  # e.g. scenario name, "injection", "pii"


class Expected(BaseModel):
    """Ground-truth outcome computed by data/ground_truth.py (used as eval labels)."""

    claim_id: str
    decision: Decision
    payout: int
    fraud_score: float
    fraud_signals: list[str]
    citations: list[str]
    reasons: list[str]
    needs_human: bool


class Scenario(BaseModel):
    name: str
    title: str
    claim: Claim
    expected: Expected
    notes: str
