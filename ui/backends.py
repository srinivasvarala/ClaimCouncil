"""Where a UI request goes: the real deployed Runtime (`LiveBackend`) or the in-process service
over moto and scripted models (`OfflineBackend`, free, used by tests and `--offline`).

Both answer the same question: "send this payload as this role". Roles map to temporary Cognito
users (live) or to fixed test identities (offline); passwords are random, held in memory and never
printed. A backend is a context manager: leaving it restores the seeded claims it touched, deletes
the claims it created and deletes its users.
"""

import secrets
import time
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, Protocol, Self

from ui.client import MISMATCH_DEMO, ROLES, Role


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    claim_id: str


def scenarios() -> list[Scenario]:
    from evals.agents_eval import load_cases

    return [
        Scenario(c["id"].split(":", 1)[1], c["title"], c["claim_id"])
        for c in load_cases()
        if c["kind"] == "scenario"
    ]


class Backend(Protocol):
    live: bool
    label: str

    def policies(self) -> list[str]:
        """Policy ids the claimant role may file against."""

    def call(self, role: Role, payload: dict[str, Any]) -> dict[str, Any]: ...

    def close(self) -> None: ...


class OfflineBackend:
    """The real request path (`handle`, Cedar, the tool Lambdas on moto) with scripted models.
    The scripted models answer for a fixed claim and ignore claim text, so an offline FNOL runs as
    the seeded claim that shares its policy. The one exception is the mislabelled-flood demo, whose
    Intake reading is scripted to 'flood' (live, the real model has to work that out). Needs the moto tables (harness `local_world()` or the
    pytest `db` fixture) to exist while it is used."""

    live = False
    label = "offline (scripted models, moto)"

    def __init__(self, world: ExitStack | None = None) -> None:
        from evals.harness import DATA

        self._world = world  # the moto tables' lifetime, when this backend created them
        self._claims = {c.claim_id: c for c in DATA["claims"]}
        self._by_policy = {s.claim.policy_id: s.claim for s in DATA["scenarios"]}
        self._svc: dict[str, Any] = {}
        self._thread: dict[str, Any] = {}

    def policies(self) -> list[str]:
        return list(self._by_policy)

    def _service(self, payload: dict[str, Any]) -> Any:
        from agents.shared.guardrail import FakeGuardrail
        from evals.harness import Service

        claim = None
        fnol = payload.get("fnol")
        if isinstance(fnol, dict) and fnol.get("description") == MISMATCH_DEMO["description"]:
            return self._mismatch_service()
        if payload.get("claim_id") in self._claims:
            claim = self._claims[payload["claim_id"]]
        elif isinstance(payload.get("fnol"), dict):
            claim = self._by_policy.get(payload["fnol"].get("policy_id"))
        elif payload.get("thread_id") in self._thread:
            return self._thread[payload["thread_id"]]
        if claim is None:
            return None
        if claim.claim_id not in self._svc:
            # The scripted guardrail catches the demo prompt attack, like the offline eval does.
            guard = FakeGuardrail(block_input={"ignore all previous instructions": "prompt_attack"})
            self._svc[claim.claim_id] = Service(claim, guard=guard)
        return self._svc[claim.claim_id]

    def _mismatch_service(self) -> Any:
        from agents.shared.llm import FakeLLM
        from agents.shared.schemas import IntakeResult
        from evals.harness import Service

        if "mismatch" not in self._svc:
            svc = Service(self._by_policy[MISMATCH_DEMO["policy_id"]])
            read = IntakeResult(
                loss_type="flood", summary="Creek overflow.", injection_suspected=False
            )
            svc.agents.llms["intake"] = FakeLLM({IntakeResult: read})
            self._svc["mismatch"] = svc
        return self._svc["mismatch"]

    def call(self, role: Role, payload: dict[str, Any]) -> dict[str, Any]:
        from evals.harness import ADJUSTER, SENIOR, claimant

        svc = self._service(payload)
        if svc is None:
            return {"status": "error", "error": "not_found"}
        user = {"claimant": claimant(svc.claim), "adjuster": ADJUSTER, "senior": SENIOR}[role]
        out = svc.call(payload, user)
        if out.get("thread_id"):
            self._thread[out["thread_id"]] = svc
        return out

    def close(self) -> None:
        if self._world:
            self._world.close()
            self._world = None


def open_offline() -> OfflineBackend:
    """An offline backend that owns its own seeded moto world (the CLI and the app use this)."""
    from evals.harness import local_world

    stack = ExitStack()
    stack.enter_context(local_world())
    return OfflineBackend(stack)


class LiveBackend:
    """The deployed stack. Creates one temporary user per role, points the five seeded scenario
    claims (and their policies) at the temporary claimant, and puts everything back on close.
    Costs real (small) model money per claim: the caller must have the owner's go-ahead."""

    live = True
    label = "live (deployed Runtime, real models)"
    TOKEN_TTL = 50 * 60  # access tokens last 1 hour; sign in again before that

    def __init__(self) -> None:
        self._users: dict[str, dict[str, Any]] = {}
        self._issued: dict[str, float] = {}
        self._saved: list[tuple[str, str, str]] = []
        self._created: set[str] = set()
        self._closed = False
        self._seeded = {s.claim_id for s in scenarios()}
        self._pool = self._client = self._arn = ""
        self._tables: tuple[Any, Any, Any] | None = None

    def open(self) -> Self:
        from scripts.live import assign_claim, ddb, make_user, outputs
        from scripts.seed import TABLES

        sec, agents = outputs("ClaimCouncil-Security"), outputs("ClaimCouncil-Agents")
        self._pool, self._client = sec["UserPoolId"], sec["UiClientId"]
        self._arn = agents["OrchestratorRuntimeArn"]
        self._tables = (
            ddb.Table(TABLES["claims"]),
            ddb.Table(TABLES["policies"]),
            ddb.Table("claimcouncil-payments"),
        )
        try:
            groups = {"claimant": "claimant", "adjuster": "adjuster", "senior": "senior_adjuster"}
            for role in ROLES:
                self._users[role] = make_user(self._pool, self._client, f"ui-{role}", groups[role])
                self._issued[role] = time.time()
            for s in scenarios():
                self._saved.append(
                    assign_claim(*self._tables, s.claim_id, self._users["claimant"]["sub"])
                )
        except BaseException:
            self.close()
            raise
        return self

    def __enter__(self) -> Self:
        return self.open()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def policies(self) -> list[str]:
        return [policy for _claim, policy, _orig in self._saved]

    def call(self, role: Role, payload: dict[str, Any]) -> dict[str, Any]:
        from scripts.live import invoke, sign_in

        user = self._users[role]
        if time.time() - self._issued[role] > self.TOKEN_TTL:
            user["token"] = sign_in(self._pool, self._client, user["name"], user["pw"])
            self._issued[role] = time.time()
        session = f"ui-{role}-{secrets.token_hex(14)}"  # >= 33 chars; a session belongs to one user
        out = invoke(self._arn, user["token"], payload, session)
        cid = out.get("claim_id")
        if cid and cid not in self._seeded:
            self._created.add(str(cid))
        return out

    def close(self) -> None:
        """Undo everything, step by step: one failing step must not leave the others undone."""
        if self._closed:
            return
        self._closed = True
        from scripts.live import cog, restore_claim

        failed = 0
        if self._tables:
            claims_t, pol_t, pay_t = self._tables
            steps = [lambda s=s: restore_claim(claims_t, pol_t, pay_t, s) for s in self._saved]
            for cid in self._created:
                steps.append(lambda c=cid: claims_t.delete_item(Key={"claim_id": c}))
                steps.append(lambda c=cid: pay_t.delete_item(Key={"claim_id": c}))
            for u in self._users.values():
                steps.append(
                    lambda n=u["name"]: cog.admin_delete_user(UserPoolId=self._pool, Username=n)
                )
        else:
            steps = [
                lambda n=u["name"]: cog.admin_delete_user(UserPoolId=self._pool, Username=n)
                for u in self._users.values()
            ]
        for step in steps:
            try:
                step()
            except Exception:  # noqa: BLE001 - keep going; report once below
                failed += 1
        if failed:
            print(
                f"WARNING: {failed} cleanup step(s) failed. Run `make seed APPLY=1` to reset the "
                "seeded claims and delete leftover users named demo-ui-*@example.invalid."
            )
