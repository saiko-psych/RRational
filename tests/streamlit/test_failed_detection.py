"""A detection that fails must not look like a recording without artifacts."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.cleaning import quality  # noqa: E402
from rrational.gui import persistence  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
PID = "0001CTRL"
T = 180.0


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


def _broken(*args, **kwargs):
    raise ValueError("simulated failure")


def test_failure_keeps_the_previous_artifacts(tmp_path, monkeypatch):
    import streamlit as st

    st.cache_data.clear()
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    at.run(timeout=T)
    _by_key(at.radio, "frag_artifact_scope_").set_value("full").run(timeout=T)

    def detect(method):
        _by_key(at.selectbox, "frag_artifact_method_").select(method).run(timeout=T)
        _by_key(at.button, "run_artifact_detection_").click().run(timeout=T)
        assert not at.exception, [e.message for e in at.exception]
        return at.session_state[f"artifacts_{PID}"]

    before = detect("lipponen2019")
    assert before["artifact_indices"]
    assert not [e for e in at.error if "failed" in e.value]

    monkeypatch.setattr(quality, "interpolate_artifacts", _broken)
    after = detect("lipponen2019_segmented")
    assert after["artifact_indices"] == before["artifact_indices"]
    assert after["method"] == "lipponen2019"
    assert any("simulated failure" in e.value for e in at.error)

    # The message disappears with the next successful detection
    monkeypatch.undo()
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    st.cache_data.clear()
    assert detect("lipponen2019_segmented")["method"] == "lipponen2019_segmented"
    assert not [e for e in at.error if "failed" in e.value]


def test_failed_windows_are_reported(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["app.py"])
    import numpy as np

    import rrational.gui.app as gui

    real = gui.get_neurokit()
    calls = []

    class Flaky:
        @staticmethod
        def signal_fixpeaks(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1 or always:
                raise ValueError("bad window")
            return real.signal_fixpeaks(*args, **kwargs)

    monkeypatch.setattr(gui, "get_neurokit", lambda: Flaky)
    rr = tuple(800 + 20 * np.random.default_rng(0).standard_normal(1200))
    detect = gui.cached_artifact_detection.__wrapped__
    always = False
    result = detect(rr, rr, method="lipponen2019_segmented", window_s=300)
    assert "error" not in result
    assert result["warning"].startswith("1 of ")
    always = True
    result = detect(rr, rr, method="lipponen2019_segmented", window_s=300)
    assert "bad window" in result["error"]


def test_fixpeaks_reports_the_reason(monkeypatch):
    rr = [800, 810, 790] * 20
    assert quality.detect_artifacts_fixpeaks(rr)["error"] is None
    monkeypatch.setattr(quality, "interpolate_artifacts", _broken)
    assert "simulated failure" in quality.detect_artifacts_fixpeaks(rr)["error"]
