"""One person's working session: the active role, the threads they have touched and every action.
Shared by the CLI and the Streamlit app, so both behave the same and the logic is tested once.

Nothing here writes to disk or logs claim text. Responses are kept in memory only.
"""

from typing import Any

from ui.backends import Backend
from ui.client import ROLES, FnolError, Role, build_fnol, error_message, summarize


class Session:
    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.role: Role = "claimant"
        self.threads: dict[str, dict[str, Any]] = {}  # thread id -> latest response
        self.history: list[tuple[str, Role, str]] = []  # (action, role, result code)

    def set_role(self, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        self.role = role  # type: ignore[assignment]

    def _send(
        self, action: str, payload: dict[str, Any], role: Role | None = None
    ) -> dict[str, Any]:
        who = role or self.role
        out = self.backend.call(who, payload)
        self.history.append((action, who, str(out.get("error") or out.get("status"))))
        tid = out.get("thread_id")
        if tid and out.get("status") in ("completed", "halted", "pending_review"):
            self.threads[tid] = out
        return out

    def file_claim(self, claim_id: str) -> dict[str, Any]:
        return self._send("adjudicate", {"action": "adjudicate", "claim_id": claim_id})

    def file_fnol(self, form: dict[str, Any]) -> dict[str, Any]:
        """Raises FnolError (field names only) before anything is sent."""
        return self._send("adjudicate", {"action": "adjudicate", "fnol": build_fnol(form)})

    def resume(
        self, thread_id: str, approve: bool, note: str | None = None, role: Role | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": "resume", "thread_id": thread_id, "approve": approve}
        if note:
            payload["note"] = note[:500]
        return self._send("resume", payload, role)

    def feedback(
        self, thread_id: str, value: str, reason: str | None = None, role: Role | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"action": "feedback", "thread_id": thread_id, "value": value}
        if reason:
            payload["reason"] = reason
        return self._send("feedback", payload, role)

    def pending(self) -> list[str]:
        return [t for t, r in self.threads.items() if summarize(r).pending]


__all__ = ["FnolError", "Session", "error_message"]
