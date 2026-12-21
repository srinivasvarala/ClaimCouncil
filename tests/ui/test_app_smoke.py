"""The Streamlit app renders and drives the offline backend (no AWS, no models)."""

from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[2] / "ui" / "app.py")


@pytest.fixture
def app(monkeypatch, world):
    import streamlit as st

    from ui import backends

    st.cache_resource.clear()
    monkeypatch.setenv("CLAIMCOUNCIL_UI_OFFLINE", "1")
    monkeypatch.setattr(
        backends, "open_offline", lambda: backends.OfflineBackend()
    )  # world: fixture
    return AppTest.from_file(APP, default_timeout=60)


def test_the_app_files_a_scenario_and_shows_the_decision(app):
    at = app.run()
    assert not at.exception
    assert any("File a claim" in str(t.label) for t in at.tabs)
    next(b for b in at.button if "Burst pipe" in b.label).click()
    at.run()
    assert not at.exception
    assert any("PAID" in str(m.value) for m in at.metric)


def test_a_claimant_is_refused_in_the_reviews_tab_and_a_senior_adjuster_succeeds(app):
    at = app.run()
    next(b for b in at.button if "Suspicious theft" in b.label).click()
    at.run()
    assert any("pending review" in str(m.value) for m in at.metric)

    next(b for b in at.button if b.label == "Approve").click()  # still acting as the claimant
    at.run()
    assert any("not allowed" in str(e.value) for e in at.error)

    at.sidebar.radio[0].set_value("senior").run()
    next(b for b in at.button if b.label == "Approve").click()
    at.run()
    assert not at.exception
    assert any("outcome PAID" in str(s.value) for s in at.success)


def test_feedback_is_sent_from_the_feedback_tab(app):
    at = app.run()
    next(b for b in at.button if "Burst pipe" in b.label).click()
    at.run()
    next(b for b in at.button if b.label == "Send feedback").click()
    at.run()
    assert any("Feedback recorded" in str(s.value) for s in at.success)
