"""valuation service behind a Lambda function URL (AWS_IAM auth), exposed to the gateway as an
OpenAPI target. Pure functions, no AWS calls. These rules are written independently of the eval
oracle in data/ground_truth.py (which must never be imported at runtime).
"""

import json
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mcp_servers.common.models import LossType, PropertyType

DEPRECIATION_PER_YEAR = 0.05
DEPRECIATION_CAP = 0.50
# Typical repair-cost bands (USD) per loss type, used to flag implausible claimed amounts.
TYPICAL_RANGE = {
    "water_sudden": (500, 25_000),
    "water_gradual": (500, 25_000),
    "flood": (2_000, 80_000),
    "wind_hail": (1_000, 40_000),
    "fire": (2_000, 250_000),
    "theft": (200, 20_000),
    "vandalism": (200, 15_000),
    "earthquake": (2_000, 150_000),
    "sewer_backup": (1_000, 20_000),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EstimateRepairIn(Strict):
    loss_type: LossType
    property_type: PropertyType
    claimed_amount: int = Field(gt=0, le=10_000_000)


class DepreciateIn(Strict):
    property_type: PropertyType
    amount: int = Field(gt=0, le=10_000_000)
    item_age_years: int = Field(ge=0, le=100)
    replacement_cost_endorsement: bool = False


def estimate_repair(req: EstimateRepairIn) -> dict[str, Any]:
    low, high = TYPICAL_RANGE[req.loss_type]
    return {
        "estimated_cost": req.claimed_amount,  # no invoices in the POC: the claim is the estimate
        "typical_low": low,
        "typical_high": high,
        "within_typical_range": low <= req.claimed_amount <= high,
    }


def depreciate(req: DepreciateIn) -> dict[str, Any]:
    applies = req.property_type == "contents" and not req.replacement_cost_endorsement
    pct = min(DEPRECIATION_PER_YEAR * req.item_age_years, DEPRECIATION_CAP) if applies else 0.0
    return {
        "depreciation_pct": round(pct, 4),
        "depreciation_amount": round(req.amount * pct),
        "depreciated_value": round(req.amount * (1 - pct)),
    }


ROUTES: dict[tuple[str, str], tuple[type[BaseModel], Callable[[Any], dict[str, Any]]]] = {
    ("POST", "/estimate_repair"): (EstimateRepairIn, estimate_repair),
    ("POST", "/depreciate"): (DepreciateIn, depreciate),
}


def _response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(body),
    }


def handler(event: dict[str, Any], context: Any = None) -> dict[str, Any]:
    http = event.get("requestContext", {}).get("http", {})
    route = ROUTES.get((http.get("method", ""), event.get("rawPath", "")))
    if route is None:
        return _response(404, {"error": "not_found"})
    model, fn = route
    try:
        req = model.model_validate(json.loads(event.get("body") or "{}"))
    except (ValidationError, json.JSONDecodeError) as exc:
        return _response(400, {"error": "invalid_input", "message": str(exc)[:300]})
    return _response(200, fn(req))
