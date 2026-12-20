"""KB search for the Coverage agent: hybrid retrieval filtered to the policy's form and state (plus
state-independent documents marked ALL). If the metadata filter itself is rejected the search is
retried unfiltered rather than failing the claim; resume-from-auto-pause retries live in retriever."""

from collections.abc import Callable
from typing import Any

from agents.shared.retriever import retrieve


def metadata_filter(state: str) -> dict[str, Any]:
    return {
        "andAll": [
            {"equals": {"key": "form", "value": "HO-3"}},
            {"in": {"key": "state", "value": [state, "ALL"]}},
        ]
    }


def make_search(client: Any, kb_id: str, k: int = 5) -> Callable[[str, str], list[dict[str, Any]]]:
    def search(query: str, state: str) -> list[dict[str, Any]]:
        try:
            return retrieve(client, kb_id, query, k=k, metadata_filter=metadata_filter(state))
        except Exception as exc:
            if "filter" not in str(exc).lower():
                raise
            return retrieve(client, kb_id, query, k=k)

    return search
