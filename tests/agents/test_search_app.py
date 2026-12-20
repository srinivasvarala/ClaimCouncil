import importlib

from agents.shared.search import make_search, metadata_filter


class KB:
    def __init__(self, fail_on_filter=False):
        self.calls, self.fail = [], fail_on_filter

    def retrieve(self, **kw):
        cfg = kw["retrievalConfiguration"]["vectorSearchConfiguration"]
        self.calls.append(cfg)
        if self.fail and "filter" in cfg:
            raise ValueError("The metadata filter is not supported")
        return {"retrievalResults": [{"content": {"text": "[HO3-S1-FIRE] x"}, "score": 1.0}]}


def test_search_filters_by_form_and_state_and_uses_hybrid():
    kb = KB()
    out = make_search(kb, "KB1")("fire", "FL")
    cfg = kb.calls[0]
    assert cfg["overrideSearchType"] == "HYBRID" and cfg["filter"] == metadata_filter("FL")
    assert {"in": {"key": "state", "value": ["FL", "ALL"]}} in cfg["filter"]["andAll"]
    assert out[0]["text"].startswith("[HO3-S1-FIRE]")


def test_a_rejected_filter_falls_back_to_unfiltered_search():
    kb = KB(fail_on_filter=True)
    assert make_search(kb, "KB1")("fire", "FL")
    assert "filter" in kb.calls[0] and "filter" not in kb.calls[1]


def test_unrelated_errors_are_not_swallowed():
    class Broken(KB):
        def retrieve(self, **kw):
            raise RuntimeError("throttled")

    try:
        make_search(Broken(), "KB1")("q", "FL")
    except RuntimeError:
        return
    raise AssertionError("should have raised")


def test_apps_import_without_aws_and_unauthenticated_calls_never_touch_config(monkeypatch):
    for var in ("MEMORY_ID", "GATEWAY_URL", "KNOWLEDGE_BASE_ID", "AWS_REGION"):
        monkeypatch.delenv(var, raising=False)
    app = importlib.import_module("agents.orchestrator.app")
    out = app.invoke(
        {"action": "adjudicate", "claim_id": "C-1"}, type("C", (), {"request_headers": {}})()
    )
    assert out == {"status": "error", "error": "unauthenticated"}
    assert (
        importlib.import_module("agents.fraud.app").FraudExecutor().agent.name
        == "claimcouncil-fraud"
    )
