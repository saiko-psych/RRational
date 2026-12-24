"""Repeating Section Analysis: same correction and exclusion as the other modes.

It used NeuroKit2's own correction, which can insert or remove beats, went on
without a message if that failed, and ignored exclusion zones.
"""

from __future__ import annotations

import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("streamlit")
pytest.importorskip("neurokit2")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.cleaning import quality  # noqa: E402
from rrational.gui import persistence  # noqa: E402
from rrational.gui.tabs.analysis import _repeating_section_rr  # noqa: E402
from rrational.io.hrv_logger import RRInterval  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
PID = "0001CTRL"
T = 180.0


def _beats(rr):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    return [
        RRInterval(
            timestamp=start + timedelta(milliseconds=int(t)), rr_ms=r, elapsed_ms=None
        )
        for r, t in zip(rr, np.cumsum(rr))
    ]


def _zone(beats, first, last):
    return {"start": beats[first].timestamp, "end": beats[last].timestamp}


def test_correction_keeps_the_beats_and_reaches_the_end():
    rr = [800 + (i % 5) * 8 for i in range(200)]
    rr[50], rr[120], rr[199] = 1600, 400, 1400  # missed, extra, last beat
    values, error = _repeating_section_rr(_beats(rr), [], True)
    assert error is None
    assert len(values) == 200
    assert max(values) < 900 and min(values) > 750
    assert _repeating_section_rr(_beats(rr), [], False) == (rr, None)


def test_zones_are_left_out_after_the_correction():
    rr = [800 + (i % 5) * 8 for i in range(200)]
    rr[100] = 1600
    beats = _beats(rr)
    values, _ = _repeating_section_rr(beats, [_zone(beats, 101, 120)], True)
    assert len(values) == 180
    assert values[100] == (rr[99] + rr[101]) / 2


def test_failure_is_reported(monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("simulated failure")

    rr = [800 + (i % 5) * 8 for i in range(200)]
    monkeypatch.setattr(quality, "interpolate_artifacts", broken)
    values, error = _repeating_section_rr(_beats(rr), [], True)
    assert values == rr
    assert "simulated failure" in error


def test_analysis_in_the_app(tmp_path, monkeypatch):
    shutil.copytree(REPO / "data" / "demo" / "hrv_logger", tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(persistence, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    app = REPO / "src" / "rrational" / "gui" / "app.py"
    at = AppTest.from_file(str(app), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    at.run(timeout=T)
    at.session_state["active_page"] = "Analysis"
    at.run(timeout=T)
    mode = next(r for r in at.radio if r.label == "Analysis Mode")
    mode.set_value("Repeating Section Analysis").run(timeout=T)
    at.selectbox(key="repeating_analysis_participant").select(PID).run(timeout=T)

    def analyze():
        at.button(key="analyze_repeating_btn").click().run(timeout=T)
        assert not at.exception, [e.message for e in at.exception]
        assert not at.error, [e.value for e in at.error]
        return next(d.value for d in at.dataframe if "RMSSD" in d.value.columns)

    raw = analyze()
    at.checkbox(key="repeating_analysis_correction").check()
    corrected = analyze()
    assert corrected["Beats"].tolist() == raw["Beats"].tolist()
    assert corrected["RMSSD"].tolist() != raw["RMSSD"].tolist()

    # Leave out the second minute of the first section
    ts = at.session_state[f"plot_data_{PID}"]["timestamps"]
    events = at.session_state["participant_events"][PID]
    start = next(
        e.first_timestamp
        for e in events["events"]
        if e.canonical == "measurement_start"
    )
    zone = {"start": start + timedelta(minutes=1), "end": start + timedelta(minutes=2)}
    events["exclusion_zones"] = [zone]
    inside = sum(zone["start"] <= t <= zone["end"] for t in ts)
    assert inside > 50
    excluded = analyze()
    assert excluded["Beats"].tolist() == [
        corrected["Beats"].iloc[0] - inside,
        *corrected["Beats"].iloc[1:],
    ]
