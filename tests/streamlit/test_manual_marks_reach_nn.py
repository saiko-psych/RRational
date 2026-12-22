"""Beats marked or unmarked by hand are corrected / left alone in the NN data.

The save steps used the detection's own correction: an unmarked beat stayed
interpolated and a marked beat stayed raw, while the file claimed otherwise.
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
PID = "0001CTRL"
T = 180.0


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


@pytest.fixture
def app(tmp_path, monkeypatch):
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    return at.run(timeout=T)


def _detect(at, scope):
    _by_key(at.selectbox, "frag_artifact_method_").select("lipponen2019").run(timeout=T)
    _by_key(at.radio, "frag_artifact_scope_").set_value(scope).run(timeout=T)
    _by_key(at.button, "run_artifact_detection_").click().run(timeout=T)
    return at.session_state[f"artifacts_{PID}"]


def _edit(at, unmark, mark):
    rr = at.session_state[f"plot_data_{PID}"]["rr_values"]
    at.session_state[f"artifact_exclusions_{PID}"] = {unmark} if unmark else set()
    at.session_state[f"manual_artifacts_{PID}"] = [
        {"original_idx": mark, "plot_idx": mark, "timestamp": "", "rr_value": rr[mark]}
    ]
    at.run(timeout=T)
    return rr


def _clean_beat(detected, low, high):
    """A beat without neighbouring artifacts that interpolation would change."""
    rr, artifacts = detected["original_rr"], set(detected["artifact_indices"])
    return next(
        i
        for i in range(low, high)
        if not artifacts & {i - 1, i, i + 1}
        and abs(rr[i] - (rr[i - 1] + rr[i + 1]) / 2) > 20
    )


def _largest_correction(detected, low, high):
    rr, nn = detected["original_rr"], detected["corrected_rr"]
    inside = [i for i in detected["artifact_indices"] if low < i < high]
    return max(inside, key=lambda i: abs(rr[i] - nn[i]))


def _saved(tmp_path, section):
    data = persistence.load_nn_intervals(PID, data_dir=str(tmp_path / "raw"))
    return data["sections"][section]


def test_single_scope_save(app, tmp_path):
    detected = _detect(app, "full")
    before = detected["corrected_rr"]
    n = len(before)
    unmark = _largest_correction(detected, 10, n - 10)
    mark = _clean_beat(detected, 1000, n)
    rr = _edit(app, unmark, mark)

    _by_key(app.button, "sidebar_save_artifacts_").click().run(timeout=T)
    assert not app.exception, [e.message for e in app.exception]
    rows = _saved(tmp_path, "_full")["intervals"]
    assert rows[unmark][1:] == [rr[unmark], False]
    assert rows[mark][1:] == [
        pytest.approx((rr[mark - 1] + rr[mark + 1]) / 2, abs=0.06),
        True,
    ]
    # No other beat differs from the detection's own correction
    changed = {i for i in range(n) if abs(rows[i][1] - before[i]) > 0.06}
    assert changed <= {unmark - 1, unmark, unmark + 1, mark}

    # The CSV download shows the same values
    _by_key(app.button, "sidebar_export_nn_").click().run(timeout=T)
    csv_rows = app.session_state[f"nn_csv_data_{PID}"].splitlines()[1:]
    columns = [row.split(",") for row in csv_rows]
    assert [float(c[2]) for c in columns] == pytest.approx([r[1] for r in rows])
    assert columns[unmark][3] == "False" and columns[mark][4] == "manual"

    # The unmarked beat is still known as detected, so it can be marked again
    app.session_state[f"artifact_exclusions_{PID}"] = set()
    app.run(timeout=T)
    assert unmark in app.session_state[f"artifacts_{PID}"]["artifact_indices"]


def test_marks_without_a_detection(app, tmp_path):
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    mark = _clean_beat({"original_rr": rr, "artifact_indices": []}, 1000, len(rr))
    _edit(app, None, mark)
    _by_key(app.button, "sidebar_save_artifacts_").click().run(timeout=T)
    assert not app.exception, [e.message for e in app.exception]
    saved = _saved(tmp_path, "_full")
    assert [i for i, row in enumerate(saved["intervals"]) if row[2]] == [mark]
    assert saved["correction_method"] == "manual"


def test_all_validated_sections_export(app, tmp_path):
    """The export itself saves the marks, without "Save" before it."""
    raw = str(tmp_path / "raw")
    ts = app.session_state[f"plot_data_{PID}"]["timestamps"]
    bounds = {"early": (500, 2500), "late": (3000, 5000)}
    persistence.save_section_validations(
        PID,
        "Default",
        {
            name: {
                "is_valid": True,
                "start_event": {"timestamp": ts[a].isoformat(), "beat_idx": a},
                "end_event": {"timestamp": ts[b].isoformat(), "beat_idx": b},
            }
            for name, (a, b) in bounds.items()
        },
        data_dir=raw,
    )
    detected = _detect(app, "all_validated")
    late = detected["sections_results"]["late"]
    offset = late["offset"]
    assert offset > 0
    unmark = _largest_correction(detected, offset + 5, offset + 1900)
    mark = _clean_beat(detected, offset + 100, offset + 1900)
    rr = _edit(app, unmark, mark)

    _by_key(app.button, "frag_save_btn_").click().run(timeout=T)
    assert not app.exception, [e.message for e in app.exception]
    export = load_rrational_v2(tmp_path / "processed" / f"{PID}.rrational")
    rows = export.sections["late"].nn_intervals.data
    assert rows[unmark - offset][1:] == [rr[unmark], False]
    assert rows[mark - offset][2] is True
    assert export.sections["late"].final_artifacts.count == len(
        late["artifact_indices"]
    )

    # Marks and detected beats come back at the right place in the next session
    merged = persistence.get_merged_artifacts_for_display(PID, raw)
    assert set(merged["algorithm_artifact_indices"]) == set(
        detected["artifact_indices"]
    )
    assert merged["excluded_artifact_indices"] == [unmark]
    assert [m["plot_idx"] for m in merged["manual_artifacts"]] == [mark]


def test_old_section_files_are_shifted_to_the_recording(tmp_path):
    """Up to v0.9.3 these files held indices relative to the section."""
    raw = str(tmp_path / "raw")
    (tmp_path / "raw").mkdir()
    for name, scope in {
        "old": {"type": "section", "name": "old", "offset": 1000},
        "new": {"type": "section", "name": "new", "offset": 1000, "length": 500},
    }.items():
        persistence.save_artifact_corrections(
            name,
            [],
            set(),
            data_dir=raw,
            algorithm_artifacts=[5] if name == "old" else [1005],
            scope=scope,
            section_key=name,
        )
        merged = persistence.get_merged_artifacts_for_display(name, raw)
        assert merged["algorithm_artifact_indices"] == [1005]
