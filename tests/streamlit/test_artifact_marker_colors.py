"""Artifact markers in the participant RR plot follow the configured colour (#25).

All artifact types (ectopic / missed / extra / long-short) use the artifact
colour from Settings; the type is encoded by the marker symbol instead.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
spe = pytest.importorskip("streamlit_plotly_events")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.gui import persistence  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
T = 180.0
TYPE_NAMES = ("Ectopic", "Missed", "Extra", "Long/Short")


def test_typed_artifact_markers_use_configured_colour(tmp_path, monkeypatch):
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    captured = []

    def _capture(fig, *args, **kwargs):  # stand-in for the custom component
        captured.append(fig)
        return []

    monkeypatch.setattr(spe, "plotly_events", _capture)

    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {
        "plot_options": {"colors": {"artifact": "#123456"}}
    }
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    at.run(timeout=T)
    method = next(
        s for s in at.selectbox if (s.key or "").startswith("frag_artifact_method_")
    )
    method.select("lipponen2019").run(timeout=T)
    run = next(
        b for b in at.button if (b.key or "").startswith("run_artifact_detection_")
    )
    run.click().run(timeout=T)
    assert not at.exception, [e.message for e in at.exception]

    typed = [
        tr
        for fig in captured[-1:]
        for tr in fig.data
        if any((tr.name or "").startswith(n) for n in TYPE_NAMES)
    ]
    if not typed:
        pytest.skip("demo participant produced no typed artifacts")
    assert {tr.marker.color for tr in typed} == {"#123456"}
    symbols = [tr.marker.symbol for tr in typed]
    assert len(set(symbols)) == len(symbols), "types must differ by symbol"
