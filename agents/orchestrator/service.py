"""Request handling for the orchestrator Runtime, kept free of AWS imports so it is unit-testable.

Two actions:
  adjudicate {claim_id | fnol}  -> run the graph; returns completed, halted or pending_review
  resume {thread_id, approve}   -> a senior_adjuster answers a pending human review
  status {thread_id}            -> read-only view of a claim thread the caller may see
  feedback {thread_id, value}   -> thumbs up/down on a claim the caller may see; recorded as a span

What a caller sees depends on who they are: only staff (adjuster, senior_adjuster, siu) get the
review card and the fraud numbers; a claimant's response has them removed (`redact_for`).

The caller's access token (already verified by the Runtime's JWT authorizer, and verified again by
the gateway interceptor on every tool call) is forwarded to the gateway as X-User-Token; it is
used to build this request's Deps and nowhere else. Checkpoints are keyed by a fixed service actor
because a claim thread is resumed by a different person than the one who filed it; per-user
access control is enforced at the gateway and by the pre-checks below.
"""

import base64
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from agents.orchestrator.graph import build_graph
from agents.orchestrator.nodes.review import ReviewNotRecorded
from agents.orchestrator.rules import ANTI_ABUSE_REASONS
from agents.orchestrator.state import Deps
from agents.shared import gateway as gw
from agents.shared import telemetry
from agents.shared.schemas import FnolInput

ID = r"^[A-Za-z0-9_-]{1,64}$"
CHECKPOINT_ACTOR = "claimcouncil-orchestrator"


class AdjudicateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["adjudicate"]
    claim_id: str | None = Field(default=None, pattern=ID)
    fnol: FnolInput | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "AdjudicateRequest":
        if (self.claim_id is None) == (self.fnol is None):
            raise ValueError("give exactly one of claim_id or fnol")
        return self


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["resume"]
    thread_id: str = Field(pattern=ID)
    approve: bool
    note: str | None = Field(default=None, max_length=500)


FeedbackReason = Literal["wrong_decision", "wrong_amount", "unclear_letter", "slow", "other"]
ROLE_ORDER = ("senior_adjuster", "adjuster", "siu", "claimant")  # highest first


class StatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["status"]
    thread_id: str = Field(pattern=ID)


class FeedbackRequest(BaseModel):
    """A thumbs up/down. Deliberately no free text: the span it becomes carries codes only."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["feedback"]
    thread_id: str = Field(pattern=ID)
    value: Literal["up", "down"]
    reason: FeedbackReason | None = None


REQUEST = TypeAdapter(
    Annotated[
        AdjudicateRequest | ResumeRequest | StatusRequest | FeedbackRequest,
        Field(discriminator="action"),
    ]
)


@dataclass
class Runtime:
    make_deps: Callable[[str], Deps]  # user access token -> this request's dependencies
    get_checkpointer: Callable[[], Any]  # resolved only after the request is authenticated


def jwt_claims(token: str) -> dict[str, Any]:
    """Claims of a token the Runtime has already verified. Used for routing decisions only."""
    try:
        body = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (IndexError, ValueError):
        return {}


def bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


STAFF = frozenset({"adjuster", "senior_adjuster", "siu"})
# Audit details only staff may see: they say what trips detection.
STAFF_DETAIL_KEYS = frozenset({"score", "fraud_score", "signals", "loss_type_matches_form"})


def redact_for(groups: list[str], out: dict[str, Any]) -> dict[str, Any]:
    """Staff see everything. Anyone else (a claimant) gets no review card, no fraud numbers in the
    audit trail and no fraud reason codes: they would help an attacker learn what trips detection."""
    if STAFF & set(groups):
        return out
    red = dict(out)
    red["review"] = None
    audit = []
    for ev in out.get("audit") or []:
        if ev.get("node") == "fraud":
            continue  # even "a guardrail fired here" tells an attacker what was noticed
        detail = {k: v for k, v in (ev.get("detail") or {}).items() if k not in STAFF_DETAIL_KEYS}
        if isinstance(detail.get("reasons"), str):
            detail["reasons"] = ",".join(_public_reasons(detail["reasons"].split(",")))
        audit.append({**ev, "detail": detail})
    red["audit"] = audit
    if out.get("reasons") is not None:
        red["reasons"] = _public_reasons(out["reasons"])
    if out.get("guardrail") is not None:
        red["guardrail"] = [g for g in out["guardrail"] if not str(g).startswith("fraud:")]
    return red


def _public_reasons(reasons: list[Any]) -> list[Any]:
    return [r for r in reasons if not any(word in str(r) for word in ANTI_ABUSE_REASONS)]


def _summary(graph: Any, cfg: Any, thread_id: str, groups: list[str]) -> dict[str, Any]:
    snap = graph.get_state(cfg)
    values = snap.values
    pending = snap.next == ("human_review",)
    review = None
    if pending and snap.tasks and snap.tasks[0].interrupts:
        review = snap.tasks[0].interrupts[0].value
    status = "pending_review" if pending else "halted" if values.get("halt") else "completed"
    decision = values.get("decision") or {}
    return redact_for(
        groups,
        {
            "status": status,
            "thread_id": thread_id,
            "claim_id": values.get("claim_id"),
            "outcome": values.get("outcome"),
            "decision": decision.get("decision"),
            "payout": decision.get("payout"),
            "citations": decision.get("citations"),
            "reasons": decision.get("reasons"),
            "paid_amount": values.get("paid_amount"),
            "halt": values.get("halt"),
            "review": review,
            "letter": values.get("letter"),
            "guardrail": values.get("guardrail", []),
            "audit": values.get("audit", []),
        },
    )


def _pending_state(deps: Deps, claim_id: str) -> str:
    """'pending' while the claim really is ESCALATED, 'stale' if it is not (reset or decided
    elsewhere), 'forbidden' when the caller may not see it, 'unavailable' when it cannot be read.
    Anything but pending or stale must never reveal the paused review."""
    try:
        claim = gw.unwrap(deps.gw.call(gw.GET_CLAIM, {"claim_id": claim_id}))
    except gw.GatewayError as exc:
        return "forbidden" if isinstance(exc.result, gw.ToolDenied) else "unavailable"
    except Exception:  # noqa: BLE001
        return "unavailable"
    return "pending" if claim.get("status") == "ESCALATED" else "stale"


def _readable_thread(
    graph: Any, deps: Deps, thread_id: str
) -> tuple[str | None, dict[str, Any] | None]:
    """(claim id, None) when the caller may read this thread's claim, else (None, error response).
    The gateway decides: a claimant cannot read someone else's claim."""
    cfg: Any = {"configurable": {"thread_id": thread_id, "actor_id": CHECKPOINT_ACTOR}}
    claim_id = graph.get_state(cfg).values.get("claim_id")
    if not claim_id:
        return None, {"status": "error", "error": "not_found"}
    state = _pending_state(deps, str(claim_id))
    if state in ("forbidden", "unavailable"):  # 'pending' and 'stale' mean the caller could read it
        return None, {"status": "error", "error": state}
    return str(claim_id), None


def _status(graph: Any, deps: Deps, req: StatusRequest, groups: list[str]) -> dict[str, Any]:
    _claim_id, err = _readable_thread(graph, deps, req.thread_id)
    if err:
        return err
    cfg: Any = {"configurable": {"thread_id": req.thread_id, "actor_id": CHECKPOINT_ACTOR}}
    return _summary(graph, cfg, req.thread_id, groups)


def _feedback(graph: Any, deps: Deps, req: FeedbackRequest, groups: list[str]) -> dict[str, Any]:
    """Record a vote on the trace. The caller must be allowed to read the claim. No model call,
    no graph run."""
    claim_id, err = _readable_thread(graph, deps, req.thread_id)
    if err:
        return err
    role = next((g for g in ROLE_ORDER if g in groups), "none")
    with telemetry.span(
        "claim.feedback",
        {
            "claim.id": claim_id,
            "session.id": req.thread_id,
            "feedback.value": req.value,
            "feedback.score": 1 if req.value == "up" else -1,
            "feedback.reason": req.reason,
            "feedback.role": role,
        },
    ):
        pass
    return {"status": "recorded", "thread_id": req.thread_id, "claim_id": claim_id}


def handle(payload: Any, authorization: str | None, rt: Runtime) -> dict[str, Any]:
    """One root span per request; every node, model, tool and guardrail span nests under it."""
    action = payload.get("action") if isinstance(payload, dict) else None
    with telemetry.span("claim.request", {"action": str(action)[:20]}):
        out = _handle(payload, authorization, rt)
        telemetry.set_attrs(
            **{
                "claim.id": out.get("claim_id"),
                "session.id": out.get("thread_id"),
                "request.status": out.get("status"),
                "request.error": out.get("error"),
                "decision.value": out.get("decision"),
                "claim.outcome": out.get("outcome"),
                "guardrail.interventions": len(out.get("guardrail") or []),
            }
        )
        return out


def _handle(payload: Any, authorization: str | None, rt: Runtime) -> dict[str, Any]:
    token = bearer(authorization)
    if token is None:
        return {"status": "error", "error": "unauthenticated"}
    try:
        req = REQUEST.validate_python(payload)
    except ValidationError:
        return {"status": "error", "error": "invalid_request"}
    claims = jwt_claims(token)
    sub, groups = str(claims.get("sub", "")), list(claims.get("cognito:groups", []) or [])
    if not sub:
        return {"status": "error", "error": "unauthenticated"}

    deps = rt.make_deps(token)
    graph: Any = build_graph(deps, rt.get_checkpointer())
    cfg: Any

    if isinstance(req, FeedbackRequest):
        return _feedback(graph, deps, req, groups)
    if isinstance(req, StatusRequest):
        return _status(graph, deps, req, groups)

    if isinstance(req, ResumeRequest):
        if "senior_adjuster" not in groups:
            return {"status": "error", "error": "forbidden"}
        cfg = {"configurable": {"thread_id": req.thread_id, "actor_id": CHECKPOINT_ACTOR}}
        if graph.get_state(cfg).next != ("human_review",):
            return {"status": "error", "error": "nothing_to_review"}
        try:
            graph.invoke(Command(resume={"approve": req.approve, "note": req.note}), cfg)
        except ReviewNotRecorded as exc:
            # The review is still pending and can be retried; say why, with a safe reason code.
            return {"status": "error", "error": "review_not_recorded", "reason": str(exc)}
        return _summary(graph, cfg, req.thread_id, groups)

    thread_id = req.claim_id or f"fnol-{uuid.uuid4().hex[:12]}"
    cfg = {"configurable": {"thread_id": thread_id, "actor_id": CHECKPOINT_ACTOR}}
    if req.claim_id:
        snap = graph.get_state(cfg)
        state = _pending_state(deps, req.claim_id) if snap.next else "none"
        if state in ("forbidden", "unavailable"):
            return {"status": "error", "error": state}
        if state == "pending":
            # A review is already pending for this claim: report it; never start a second run, which
            # would discard the pending interrupt.
            return _summary(graph, cfg, thread_id, groups)
        if snap.values:
            # The claim's thread holds a finished run. Start from a clean thread so nothing from
            # that run (a halt flag, an outcome, a decision) can leak into this one.
            thread_id = f"{req.claim_id}-{uuid.uuid4().hex[:8]}"
            cfg = {"configurable": {"thread_id": thread_id, "actor_id": CHECKPOINT_ACTOR}}
    init: dict[str, Any] = {"claimant_sub": sub, "groups": groups}
    if req.claim_id:
        init["claim_id"] = req.claim_id
    else:
        init["fnol"] = req.fnol.model_dump(mode="json") if req.fnol else {}
    graph.invoke(init, cfg)
    return _summary(graph, cfg, thread_id, groups)
