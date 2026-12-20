import pytest

from agents.shared import retriever


class Boom(Exception):
    pass


def test_retries_only_when_resuming(monkeypatch):
    monkeypatch.setattr(retriever.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise Boom(
                "The Aurora DB instance db-x is resuming after being auto-paused. Please wait"
            )
        return "ok"

    assert retriever.with_resume_retry(flaky) == "ok" and calls["n"] == 3


def test_other_errors_are_not_retried(monkeypatch):
    monkeypatch.setattr(retriever.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        raise Boom("AccessDenied")

    with pytest.raises(Boom):
        retriever.with_resume_retry(bad)
    assert calls["n"] == 1


def test_gives_up_after_attempts(monkeypatch):
    monkeypatch.setattr(retriever.time, "sleep", lambda s: None)
    with pytest.raises(Boom):
        retriever.with_resume_retry(
            lambda: (_ for _ in ()).throw(Boom("resuming after being auto-paused")), attempts=2
        )


class FakeClient:
    def __init__(self):
        self.kwargs = None

    def retrieve(self, **kw):
        self.kwargs = kw
        return {
            "retrievalResults": [
                {
                    "content": {"text": "t"},
                    "location": {"s3Location": {"uri": "s3://b/k"}},
                    "score": 0.9,
                }
            ]
        }


def test_retrieve_builds_hybrid_request_and_rerank():
    c = FakeClient()
    out = retriever.retrieve(c, "kb", "q", k=3, rerank_model_arn="arn:model")
    vec = c.kwargs["retrievalConfiguration"]["vectorSearchConfiguration"]
    assert vec["overrideSearchType"] == "HYBRID" and vec["numberOfResults"] == 20
    assert (
        vec["rerankingConfiguration"]["bedrockRerankingConfiguration"]["numberOfRerankedResults"]
        == 3
    )
    assert out == [{"text": "t", "source": "s3://b/k", "score": 0.9}]
