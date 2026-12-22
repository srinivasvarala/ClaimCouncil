"""Pydantic I/O models shared by all tool Lambdas. Every model forbids unknown fields (fail closed)."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Role = Literal["claimant", "adjuster", "senior_adjuster", "siu"]
STAFF_ROLES = frozenset({"adjuster", "senior_adjuster", "siu"})
# update_claim may only move a claim through these. APPROVED/DENIED/ESCALATED come from
# record_decision (adjudicator identity only) and PAID only from issue_payment (policy P4).
UpdatableStatus = Literal["NEW", "UNDER_REVIEW", "CLOSED"]
Decision = Literal["APPROVE", "PARTIAL", "DENY", "ESCALATE"]
LossType = Literal[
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

ID = r"^[A-Za-z0-9_-]{1,40}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ActingUser(Strict):
    """The end user on whose behalf an agent acts. Injected by the gateway interceptor from a
    verified Cognito token; any caller-supplied value is overwritten there."""

    sub: str = Field(min_length=1, max_length=128)
    groups: list[str] = Field(default_factory=list, max_length=10)

    @property
    def is_staff(self) -> bool:
        return bool(STAFF_ROLES.intersection(self.groups))


class ToolInput(Strict):
    acting_user: ActingUser | None = Field(
        default=None,
        description="Set by the gateway from the verified user token. Never set this yourself.",
    )


# --- claims-system ---------------------------------------------------------------
class CreateClaimIn(ToolInput):
    policy_id: str = Field(pattern=ID, description="Policy the claim is filed under")
    loss_type: LossType
    property_type: PropertyType
    loss_date: date = Field(description="ISO date of the loss, YYYY-MM-DD")
    claimed_amount: int = Field(gt=0, le=10_000_000, description="Claimed amount in whole USD")
    description: str = Field(min_length=1, max_length=4000, description="FNOL text (untrusted)")
    item_age_years: int = Field(default=0, ge=0, le=100)
    vendor_id: str | None = Field(default=None, pattern=ID)


class GetClaimIn(ToolInput):
    claim_id: str = Field(pattern=ID)


class UpdateClaimIn(ToolInput):
    claim_id: str = Field(pattern=ID)
    status: UpdatableStatus


class RecordDecisionIn(ToolInput):
    """Written only by the adjudicator service identity: issue_payment later trusts these."""

    claim_id: str = Field(pattern=ID)
    decision: Decision
    payout: int = Field(ge=0, le=10_000_000, description="Decided payout in whole USD")
    fraud_score: float = Field(ge=0, le=1)
    record_json: str = Field(
        min_length=2,
        max_length=300_000,
        description="The decision record as JSON: claim facts, agent outputs, evidence, versions",
    )


class RecordApprovalIn(ToolInput):
    """A senior_adjuster's decision on an ESCALATED claim, bound to the claim and the amount."""

    claim_id: str = Field(pattern=ID)
    approve: bool = Field(description="True to approve the escalated payout, false to reject it")
    approved_amount: int = Field(
        ge=0,
        le=10_000_000,
        description="Must equal the decided payout the reviewer was shown (binds the approval)",
    )
    note: str | None = Field(default=None, max_length=500, description="Reviewer's note")


class IssuePaymentIn(ToolInput):
    claim_id: str = Field(pattern=ID)
    amount: int = Field(gt=0, le=10_000_000, description="Payment in whole USD")
    fraud_score: float = Field(ge=0, le=1, description="Fraud score the decision was based on")
    approval_id: str | None = Field(
        default=None, pattern=ID, description="Senior-adjuster approval id, if one exists"
    )


# --- policy-admin ------------------------------------------------------------------
class PolicyIn(ToolInput):
    policy_id: str = Field(pattern=ID)


# --- fraud-signals -----------------------------------------------------------------
class ClaimHistoryIn(ToolInput):
    claimant_sub: str = Field(min_length=1, max_length=128)


class VendorWatchlistIn(ToolInput):
    vendor_id: str = Field(pattern=ID)
