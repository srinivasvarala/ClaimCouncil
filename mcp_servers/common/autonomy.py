"""How much the system may do on its own (ADR 0010), per cause of loss, with a kill switch.

  shadow     decisions are recorded; no payment can be issued, approved or not
  recommend  every payment needs a senior_adjuster approval
  auto       payments under the limits go out without one

The setting is one item in the controls table. Only the claims tool reads it (and an operator
script writes it): no agent role has any access, so a model cannot raise its own autonomy."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import store
from .limits import PAYMENT_LIMIT

Level = Literal["shadow", "recommend", "auto"]
CONTROL_ID = "autonomy"


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    default: Level = "auto"
    by_loss_type: dict[str, Level] = Field(default_factory=dict)
    max_auto_payout: int = Field(default=PAYMENT_LIMIT, ge=0)  # can only lower the payment limit
    kill_switch: bool = False


def effective(loss_type: str) -> tuple[Level, int]:
    """(level, largest automatic payment) for this cause of loss. No setting means the defaults; a
    setting that cannot be read or understood means a human approves everything."""
    try:
        item = store.table("CONTROLS_TABLE").get_item(Key={"control_id": CONTROL_ID}).get("Item")
        settings = Settings.model_validate(store.from_ddb(item or {}))
    except Exception as exc:  # noqa: BLE001 - fail closed
        print(f"AUTONOMY_UNREADABLE error={type(exc).__name__}")
        return "recommend", 0
    level = settings.by_loss_type.get(loss_type, settings.default)
    if settings.kill_switch and level == "auto":
        level = "recommend"
    return level, min(settings.max_auto_payout, PAYMENT_LIMIT)
