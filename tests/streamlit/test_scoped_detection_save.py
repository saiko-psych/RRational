"""Saving a section-scoped detection writes that section's beats only.

Scoped detection expands ``corrected_rr`` to the whole recording for the plot;
the save step stored it like that under the section's name and shifted the
correction flags by the scope offset.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.gui import persistence  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
T = 180.0


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


def test_section_save_contains_only_the_section(tmp_path, monkeypatch):
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])

    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    at.run(timeout=T)
    _by_key(at.selectbox, "frag_artifact_method_").select("lipponen2019").run(timeout=T)
    section = _by_key(at.selectbox, "frag_artifact_section_")
    section.select("measurement").run(timeout=T)
    _by_key(at.button, "run_artifact_detection_").click().run(timeout=T)
    pid = _by_key(at.button, "run_artifact_detection_").key.removeprefix(
        "run_artifact_detection_"
    )

    detected = at.session_state[f"artifacts_{pid}"]
    scope = detected["scope"]
    assert scope["type"] == "section" and scope["offset"] > 0
    full_corrected = detected["corrected_rr"]
    assert len(full_corrected) > scope["length"]

    _by_key(at.button, "sidebar_save_artifacts_").click().run(timeout=T)
    assert not at.exception, [e.message for e in at.exception]

    nn = persistence.load_nn_intervals(pid, data_dir=str(tmp_path / "raw"))
    saved = nn["sections"]["measurement"]
    start, end = scope["offset"], scope["offset"] + scope["length"]
    assert saved["scope_offset"] == start
    assert [iv[1] for iv in saved["intervals"]] == pytest.approx(
        [round(v, 1) for v in full_corrected[start:end]]
    )

    # Every beat that differs from the raw data is marked as corrected.
    original = detected["original_rr"][start:end]
    changed = {
        i
        for i, (o, c) in enumerate(zip(original, full_corrected[start:end]))
        if abs(o - c) > 1
    }
    assert changed
    assert {i for i, iv in enumerate(saved["intervals"]) if iv[2]} == changed
    files = list((tmp_path / "processed").glob("*_artifacts.yml"))
    assert yaml.safe_load(files[0].read_text())["sections"].keys() == {"measurement"}


def test_nn_arrays_are_cut_to_the_detection_scope(monkeypatch):
    """Scoped detection keeps full-length arrays; NN files hold only the scope."""
    monkeypatch.setattr(sys, "argv", ["app.py"])
    import rrational.gui.app as app

    full = list(range(1000))
    scope = {"type": "section", "offset": 100, "length": 50}
    assert app.slice_nn_to_scope(scope, full, full, None) == (
        full[100:150],
        full[100:150],
        None,
    )
    # Already scope-length, or full-recording scope: unchanged
    assert app.slice_nn_to_scope(scope, full[100:150]) == (full[100:150],)
    assert app.slice_nn_to_scope({"type": "full"}, full) == (full,)
    assert app.slice_nn_to_scope(None, full) == (full,)
