"""Section exports with the files the app itself writes.

Validation files hold event times but no beat positions, and artifact files
hold indices but no intervals. Exports read positions that were never saved
(empty sections), and exporting after reopening a participant erased the
artifact records of the sections and ignored edited marks.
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
from rrational.gui.rrational_export import load_rrational_v2  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
PID = "0001CTRL"
T = 180.0
BOUNDS = {"early": (500, 2500), "late": (3000, 5000)}


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


def _open(tmp_path):
    """A new session on the participant."""
    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    return at.run(timeout=T)


@pytest.fixture
def app(tmp_path, monkeypatch):
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    at = _open(tmp_path)
    ts = at.session_state[f"plot_data_{PID}"]["timestamps"]
    # Same fields as save_full_section_validations, so without beat positions
    persistence.save_section_validations(
        PID,
        "Default",
        {
            name: {
                "is_valid": True,
                "start_event": {
                    "canonical": f"{name}_start",
                    "raw_label": "a",
                    "timestamp": ts[a].isoformat(),
                    "index": 0,
                },
                "end_event": {
                    "canonical": f"{name}_end",
                    "raw_label": "b",
                    "timestamp": ts[b].isoformat(),
                    "index": 0,
                },
                "beat_count": b - a,
                "duration_s": (ts[b] - ts[a]).total_seconds(),
            }
            for name, (a, b) in BOUNDS.items()
        },
        data_dir=str(tmp_path / "raw"),
    )
    return at


def _detect(at, scope):
    _by_key(at.selectbox, "frag_artifact_method_").select("lipponen2019").run(timeout=T)
    _by_key(at.radio, "frag_artifact_scope_").set_value(scope).run(timeout=T)
    _by_key(at.button, "run_artifact_detection_").click().run(timeout=T)
    return at.session_state[f"artifacts_{PID}"]


def _click(at, prefix):
    _by_key(at.button, prefix).click().run(timeout=T)
    assert not at.exception, [e.message for e in at.exception]


def _export(at, tmp_path):
    _click(at, "frag_save_btn_")
    return load_rrational_v2(tmp_path / "processed" / f"{PID}.rrational").sections


def _records(tmp_path):
    path = tmp_path / "processed" / f"{PID}_artifacts.yml"
    return yaml.safe_load(path.read_text())["sections"]


def _nn(tmp_path):
    data = persistence.load_nn_intervals(PID, data_dir=str(tmp_path / "raw"))
    return {k: v["intervals"] for k, v in data["sections"].items()}


def test_sections_are_cut_from_a_full_detection(app, tmp_path):
    detected = _detect(app, "full")
    sections = _export(app, tmp_path)
    for name, (a, b) in BOUNDS.items():
        section = sections[name]
        assert [r[1] for r in section.nn_intervals.data] == pytest.approx(
            [round(v, 1) for v in detected["corrected_rr"][a : b + 1]]
        )
        found = [i for i in detected["artifact_indices"] if a <= i <= b]
        assert found and section.final_artifacts.indices == found
        assert section.artifact_detection.detected_count == len(found)
        rate = len(found) / (b + 1 - a)
        assert section.final_artifacts.rate == pytest.approx(rate)
        assert section.artifact_detection.artifact_rate_detected == pytest.approx(rate)
        assert section.validation.start_event.beat_idx == a
        assert section.validation.end_event.beat_idx == b


def test_apply_to_all_sections_keeps_the_intervals(app, tmp_path):
    _detect(app, "all_validated")
    _click(app, "sidebar_save_artifacts_")
    before = _nn(tmp_path)
    assert {k: len(v) for k, v in before.items()} == {"early": 2001, "late": 2001}
    app.run(timeout=T)
    _click(app, "apply_all_sections_")
    assert _nn(tmp_path) == before


def test_export_after_reopening(app, tmp_path):
    detected = _detect(app, "all_validated")
    _click(app, "sidebar_save_artifacts_")
    records, intervals = _records(tmp_path), _nn(tmp_path)

    # Nothing edited: files stay as they are, the export describes them
    app = _open(tmp_path)
    late = _export(app, tmp_path)["late"]
    assert _records(tmp_path) == records
    assert _nn(tmp_path) == intervals
    n_late = len(records["late"]["algorithm_artifact_indices"])
    assert late.final_artifacts.count == n_late > 0
    assert late.artifact_detection.method == "lipponen2019"

    # Edited marks reach the NN values, the sections stay separate
    rr, nn = detected["original_rr"], detected["corrected_rr"]
    a, b = BOUNDS["late"]
    inside = [i for i in detected["artifact_indices"] if a + 5 < i < b - 5]
    unmark = max(inside, key=lambda i: abs(rr[i] - nn[i]))
    app.session_state[f"artifact_exclusions_{PID}"] = {unmark}
    app.run(timeout=T)
    late = _export(app, tmp_path)["late"]
    assert late.nn_intervals.data[unmark - a][1:] == [rr[unmark], False]
    assert late.final_artifacts.count == n_late - 1
    after = _records(tmp_path)
    assert after.keys() == records.keys()
    for name in records:
        assert (
            after[name]["algorithm_artifact_indices"]
            == records[name]["algorithm_artifact_indices"]
        )
        assert after[name]["algorithm_method"] == "lipponen2019"


def test_marks_only_do_not_erase_section_records(app, tmp_path):
    """Sections saved without any detected artifact are restored as well."""
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    persistence.save_artifact_corrections(
        PID,
        [{"original_idx": 3500, "plot_idx": 3500, "timestamp": "", "rr_value": 1}],
        set(),
        data_dir=str(tmp_path / "raw"),
        algorithm_method="lipponen2019",
        scope={"type": "section", "name": "late", "offset": 3000, "length": 2001},
        section_key="late",
    )
    app = _open(tmp_path)
    late = _export(app, tmp_path)["late"]
    assert _records(tmp_path).keys() == {"late"}
    assert late.nn_intervals.data[500][1] == pytest.approx(
        (rr[3499] + rr[3501]) / 2, abs=0.06
    )
    assert late.final_artifacts.indices == [3500]


def test_restored_detection_respects_gaps_and_methods(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["app.py"])
    from datetime import datetime, timedelta

    import rrational.gui.app as gui

    t0 = datetime(2024, 1, 1, 10)
    ts = [t0 + timedelta(seconds=i) for i in range(40)]
    rr = [800] * 10 + [1500] + [600] * 29
    records = {
        "a": {
            "algorithm_artifact_indices": [10],
            "algorithm_method": "threshold",
            "algorithm_threshold": 0.2,
            "scope": {"type": "section", "offset": 5, "length": 10},
            "segment_boundaries": [11],
        },
        # Up to v0.9.3: relative indices, no length
        "b": {
            "algorithm_artifact_indices": [2],
            "algorithm_method": "lipponen2019",
            "scope": {"type": "section", "offset": 20},
        },
        "too_long": {"scope": {"type": "section", "offset": 30, "length": 50}},
    }
    restored = gui.restore_detection(records, {"b": (20, 30)}, ts, rr)
    assert restored["artifact_indices"] == [10, 22]
    assert restored["corrected_rr"][10] == 800  # not averaged across the gap
    assert set(restored["sections_results"]) == {"a", "b"}
    assert restored["sections_results"]["b"]["saved_method"] == "lipponen2019"
    assert gui.restore_detection({"x": {}}, {}, ts, rr) is None
    section = {"start_event": {"timestamp": ts[3].isoformat()}, "end_event": {}}
    assert gui.section_beat_range(section, ts) is None
    section["end_event"]["timestamp"] = ts[6].isoformat() + "+02:00"
    assert gui.section_beat_range(section, ts) == (3, 7)
