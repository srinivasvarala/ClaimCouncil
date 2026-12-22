"""One person's working session: the active role, the threads they have touched and every action.
Shared by the CLI and the Streamlit app, so both behave the same and the logic is tested once.

Nothing here writes to disk or logs claim text. Responses are kept in memory only.
"""

from typing import Any

from ui.backends import Backend
from ui.client import ROLES, FnolError, Role, build_fnol, error_message


class Session:
    """Views are kept per audience: `threads` holds what the CLAIMANT is shown (no review card, no
    fraud numbers) and `_staff` what an adjuster or senior adjuster is shown. They are never mixed,
    so switching roles in the UI cannot show a claimant data the server withholds from them."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.role: Role = "claimant"
        self.threads: dict[str, dict[str, Any]] = {}  # thread id -> the claimant's view
        self._staff: dict[str, dict[str, Any]] = {}  # thread id -> the staff view
        self._state: dict[str, str] = {}  # thread id -> latest status seen from any role
        self._stale: set[str] = set()  # claimant view is older than a reviewer's decision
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
            self._state[tid] = out["status"]
            (self.threads if who == "claimant" else self._staff)[tid] = out
            if action == "resume":
                self._stale.add(tid)  # what the claimant sees must be re-read
        return out

    def view(self, thread_id: str, *, refresh: bool = False) -> dict[str, Any]:
        """The thread as the CURRENT role may see it (read-only `status` call when needed)."""
        claimant = self.role == "claimant"
        cache = self.threads if claimant else self._staff
        if thread_id in cache and not refresh and not (claimant and thread_id in self._stale):
            return cache[thread_id]
        if thread_id in self.threads or thread_id in self._staff:
            out = self._send("status", {"action": "status", "thread_id": thread_id})
            if claimant and out.get("status") != "error":
                self._stale.discard(thread_id)
        return cache.get(thread_id, {})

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
        return [t for t, st in self._state.items() if st == "pending_review"]


__all__ = ["FnolError", "Session", "error_message"]
