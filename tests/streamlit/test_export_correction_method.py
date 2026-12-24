"""Exports name the correction that was really applied.

Every detection, including the Malik threshold, used to be exported as
"kubios", also when no interval was changed, and the chosen threshold was lost.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.gui import persistence  # noqa: E402
from rrational.gui.rrational_export import load_rrational_v2  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
T = 180.0


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


@pytest.mark.parametrize(
    ("method", "correction", "threshold_pct"),
    [("threshold", "threshold", 30.0), ("lipponen2019", "kubios", None)],
)
def test_exported_file_names_the_method(
    tmp_path, monkeypatch, method, correction, threshold_pct
):
    shutil.copytree(DEMO, tmp_path / "raw")
    # The demo recording has no change above 9 %, so add two clear outliers.
    rr_file = tmp_path / "raw" / "2025-03-15_RR_0001CTRL.csv"
    lines = rr_file.read_text().splitlines()
    for row in (1500, 3000):
        date, _, since_start = lines[row].split(",")
        lines[row] = f"{date}, 400,{since_start}"
    rr_file.write_text("\n".join(lines) + "\n")
    data_dir = str(tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])

    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = data_dir
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    at.run(timeout=T)
    _by_key(at.selectbox, "frag_artifact_method_").select(method).run(timeout=T)
    if method == "threshold":
        _by_key(at.slider, "frag_artifact_thresh_").set_value(30).run(timeout=T)
    _by_key(at.selectbox, "frag_artifact_section_").select("measurement").run(timeout=T)
    run_button = _by_key(at.button, "run_artifact_detection_")
    pid = run_button.key.removeprefix("run_artifact_detection_")
    persistence.save_section_validations(
        pid,
        "Default",
        {"measurement": {"is_valid": True, "start_event": {}, "end_event": {}}},
        data_dir=data_dir,
    )
    run_button.click().run(timeout=T)
    assert at.session_state[f"artifacts_{pid}"]["artifact_indices"]

    _by_key(at.button, "frag_save_btn_").click().run(timeout=T)
    assert not at.exception, [e.message for e in at.exception]

    export = load_rrational_v2(tmp_path / "processed" / f"{pid}.rrational")
    section = export.sections["measurement"]
    assert section.nn_correction.intervals_corrected > 0
    assert section.nn_correction.method == correction
    assert section.artifact_detection.method == method
    assert section.artifact_detection.threshold_pct == threshold_pct


@pytest.mark.parametrize(
    ("detection", "original", "corrected", "expected"),
    [
        ("lipponen2019_segmented", [800, 900], [800, 820.0], "kubios"),
        ("kubios", [800, 900], [800, 820.0], "kubios"),
        ("threshold", [800, 900], [800, 820.0], "threshold"),
        ("lipponen2019", [800, 900], [800.0, 900.0], "none"),
        ("loaded", [800, 900], [800, 820.0], "unknown"),
        (None, [800, 900], [800, 820.0], "unknown"),
        # Without the uncorrected intervals "none" cannot be claimed
        ("threshold", None, [800, 900], "threshold"),
    ],
)
def test_method_name(monkeypatch, detection, original, corrected, expected):
    monkeypatch.setattr(sys, "argv", ["app.py"])
    import rrational.gui.app as app

    assert app.nn_correction_method(detection, original, corrected) == expected
