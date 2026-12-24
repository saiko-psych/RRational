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


_settings = {"plot_options": {"show_artifacts": True}}


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


def _open(tmp_path):
    """A new session on the participant."""
    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = dict(_settings)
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


def test_new_detection_without_findings_is_saved(app, tmp_path):
    """Otherwise the export keeps the artifacts of the previous detection."""
    _detect(app, "full")
    before = _export(app, tmp_path)
    assert before["late"].final_artifacts.count
    _by_key(app.selectbox, "frag_artifact_method_").select("threshold").run(timeout=T)
    _by_key(app.slider, "frag_artifact_thresh_").set_value(50).run(timeout=T)
    _click(app, "run_artifact_detection_")
    detection = app.session_state[f"artifacts_{PID}"]
    assert detection["method"] == "threshold"
    # Unmark what is left, so that this detection found nothing
    app.session_state[f"artifacts_{PID}"] = {**detection, "artifact_indices": []}
    section = _export(app, tmp_path)["late"]
    assert section.final_artifacts.count == 0
    assert section.artifact_detection.method == "threshold"
    assert not any(row[2] for row in section.nn_intervals.data)


def test_marks_outside_the_sections_survive(app, tmp_path):
    _detect(app, "all_validated")
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    mark = {"original_idx": 50, "plot_idx": 50, "rr_value": rr[50], "source": "manual"}
    app.session_state[f"manual_artifacts_{PID}"] = [mark]
    app.session_state[f"artifact_exclusions_{PID}"] = {6000}
    _export(app, tmp_path)

    at = _open(tmp_path)
    assert at.session_state[f"manual_artifacts_{PID}"] == [mark]
    assert at.session_state[f"artifact_exclusions_{PID}"] == {6000}
    files = _records(tmp_path)
    assert _export(at, tmp_path)["early"].final_artifacts.indices
    assert _records(tmp_path) == files  # no edit, nothing saved again
    at.session_state[f"manual_artifacts_{PID}"] = [
        mark,
        {**mark, "original_idx": 600, "plot_idx": 600, "rr_value": rr[600]},
    ]
    _export(at, tmp_path)
    at = _open(tmp_path)
    assert len(at.session_state[f"manual_artifacts_{PID}"]) == 2


@pytest.fixture
def thinned_plot(monkeypatch):
    """The demo recording is short, so thin its plot earlier than the default."""
    monkeypatch.setitem(_settings, "plot_resolution", 2000)


def test_thinned_plot_does_not_change_the_export(thinned_plot, app, tmp_path):
    """From 10,000 beats the plot shows every Nth beat. Detection used those."""
    plot = app.session_state[f"plot_data_{PID}"]
    full = app.session_state[f"full_rr_data_{PID}"]
    assert plot["display_step"] == 3
    assert plot["n_displayed"] < len(plot["rr_values"]) / 2
    assert list(plot["rr_values"]) == full["rr_values"]
    found = _detect(app, "full")
    sections = _export(app, tmp_path)
    for name, (a, b) in BOUNDS.items():
        rows = sections[name].nn_intervals.data
        assert len(rows) == b + 1 - a
        raw = full["rr_values"][a : b + 1]
        assert [r[1] for r in rows if not r[2]] == [
            x for x, r in zip(raw, rows) if not r[2]
        ]
        span = (full["timestamps"][b] - full["timestamps"][a]).total_seconds()
        assert rows[-1][0] / 1000 == pytest.approx(span, abs=1)
    at = _open(tmp_path)
    assert (
        at.session_state[f"artifacts_{PID}"]["artifact_indices"]
        == found["artifact_indices"]
    )


def test_detection_saved_on_thinned_data_is_not_used(app, tmp_path):
    """Files from v0.9.3: positions count every 2nd beat."""
    full = app.session_state[f"full_rr_data_{PID}"]
    rr, ts = full["rr_values"][::2], full["timestamps"][::2]
    where = {"data_dir": str(tmp_path / "raw")}
    beat = 1000  # of the recording, position 500 in the thinned data
    mark = {"original_idx": beat, "plot_idx": beat // 2, "rr_value": rr[beat // 2]}
    persistence.save_artifact_corrections(
        PID, [mark], {7}, algorithm_artifacts=[7, 300], algorithm_method="x", **where
    )
    rows = [[int((t - ts[0]).total_seconds() * 1000), r, False] for t, r in zip(ts, rr)]
    persistence.save_nn_intervals(
        PID, "_full", {"corrected_at": "2025-01-01", "intervals": rows}, **where
    )
    at = _open(tmp_path)
    assert any("does not fit this recording" in w.value for w in at.warning)
    assert not at.session_state[f"artifacts_{PID}"].get("artifact_indices")
    assert not at.session_state[f"artifact_exclusions_{PID}"]
    # Marks also hold the beat of the recording
    assert at.session_state[f"manual_artifacts_{PID}"][0]["plot_idx"] == beat
    rows = _export(at, tmp_path)["early"].nn_intervals.data
    a, b = BOUNDS["early"]
    assert len(rows) == b + 1 - a
    assert rows[beat - a][2]


@pytest.fixture
def gap_in_recording(tmp_path_factory, monkeypatch):
    """The demo recording with a pause of 60 s in the section "early"."""
    demo = tmp_path_factory.mktemp("demo") / "hrv_logger"
    shutil.copytree(DEMO, demo)
    path = next(demo.glob(f"*_RR_{PID}.csv"))
    header, *lines = path.read_text().splitlines()
    column = [c.strip() for c in header.split(",")].index("since start")
    for n, line in enumerate(lines[1500:], 1500):
        cells = line.split(",")
        cells[0] = _later(cells[0])
        cells[column] = str(int(cells[column]) + 60000)
        lines[n] = ",".join(cells)
    path.write_text("\n".join([header, *lines]) + "\n")
    monkeypatch.setattr(sys.modules[__name__], "DEMO", demo)


def _later(text):
    from datetime import datetime, timedelta

    for pattern in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            time = datetime.strptime(text, pattern)
        except ValueError:
            continue
        return (time + timedelta(seconds=60)).strftime(pattern)
    raise AssertionError(text)


def test_detection_in_signal_inspection_with_a_gap(gap_in_recording, app, tmp_path):
    """This mode shows added-up RR intervals, but the files need real times."""
    app.session_state[f"unusable_records_{PID}"] = ["old"]
    _by_key(app.radio, "plot_mode_").set_value("Signal Inspection").run(timeout=T)
    found = _detect(app, "full")["artifact_indices"]
    assert f"unusable_records_{PID}" not in app.session_state
    app.run(timeout=T)  # the detection ended in a rerun with other widgets
    section = _export(app, tmp_path)["early"]
    a, b = BOUNDS["early"]
    assert section.final_artifacts.indices == [i for i in found if a <= i <= b]
    assert any(r[2] for r in section.nn_intervals.data)
    ts = app.session_state[f"full_rr_data_{PID}"]["timestamps"]
    rows = _nn(tmp_path)["_full"]
    assert rows[-1][0] / 1000 == pytest.approx((ts[-1] - ts[0]).total_seconds(), abs=1)
    at = _open(tmp_path)
    assert at.session_state[f"artifacts_{PID}"]["artifact_indices"] == found


def test_a_removed_mark_does_not_come_back(app, tmp_path):
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    app.session_state[f"manual_artifacts_{PID}"] = [
        {"original_idx": i, "plot_idx": i, "rr_value": rr[i], "source": "manual"}
        for i in (50, 600)
    ]
    _detect(app, "all_validated")
    _click(app, "sidebar_save_artifacts_")
    assert 50 in {
        m["original_idx"] for m in _records(tmp_path)["early"]["manual_artifacts"]
    }
    # Beat 50 is outside the sections, and kept in the record of "early"
    persistence.drop_removed_marks(PID, [], data_dir=str(tmp_path / "raw"))
    marks = {
        name: {m["original_idx"] for m in r["manual_artifacts"]}
        for name, r in _records(tmp_path).items()
    }
    assert marks == {"early": {600}, "late": set()}


def test_segments_too_short_to_check_are_not_clean(monkeypatch):
    from datetime import datetime, timedelta

    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    from rrational.gui import app as gui

    ts = [datetime(2025, 1, 1) + timedelta(seconds=i) for i in range(48)]
    result = gui.run_segmented_artifact_detection_at_gaps(
        [800] * 48, ts, set(range(8, 48, 8)), method="lipponen2019"
    )
    assert not gui.found_nothing(result)


@pytest.mark.parametrize("button", ["sidebar_save_artifacts_", "frag_save_btn_"])
def test_changes_in_a_section_that_is_not_detected_again(app, tmp_path, button):
    """A deleted mark came back, and a new one was not corrected."""
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]

    def mark(i):
        return {"original_idx": i, "plot_idx": i, "rr_value": rr[i]}

    a, _ = BOUNDS["late"]
    old, new = a + 500, a + 700
    found = _detect(app, "all_validated")["sections_results"]["late"]
    excluded = found["artifact_indices"][0] + a
    app.session_state[f"manual_artifacts_{PID}"] = [mark(old)]
    _click(app, button)
    before = persistence.load_nn_intervals(PID, data_dir=str(tmp_path / "raw"))

    # Delete, set and exclude in "late", but detect another part only
    app.session_state[f"manual_artifacts_{PID}"] = [mark(new)]
    app.session_state[f"artifact_exclusions_{PID}"] = {excluded}
    assert _detect(app, "custom")["scope"]["type"] == "custom"
    app.run(timeout=T)
    _click(app, button)

    record = _records(tmp_path)["late"]
    assert [m["original_idx"] for m in record["manual_artifacts"]] == [new]
    assert record["excluded_artifact_indices"] == [excluded]
    rows = _nn(tmp_path)["late"]
    assert rows[old - a][1] == rr[old] and rows[excluded - a][1] == rr[excluded]
    neighbours = (rr[new - 1] + rr[new + 1]) / 2
    assert rows[new - a][1] == pytest.approx(neighbours, abs=0.1) != rr[new]
    # Still the old detection: a newer one on a wider scope must win over it
    after = persistence.load_nn_intervals(PID, data_dir=str(tmp_path / "raw"))
    for name in BOUNDS:
        times = [x["sections"][name]["corrected_at"] for x in (before, after)]
        assert times[0] == times[1]

    at = _open(tmp_path)
    assert [m["original_idx"] for m in at.session_state[f"manual_artifacts_{PID}"]] == [
        new
    ]


def test_a_click_marks_a_beat_only_once(app, monkeypatch):
    """The plot reports the last click in every rerun, not only when it is new."""
    import json

    import streamlit_plotly_events

    clicked = []

    def plot(**kwargs):
        figures.append(json.loads(kwargs["plot_obj"]))
        return json.dumps(clicked)

    figures = []
    monkeypatch.setattr(streamlit_plotly_events, "_component_func", plot)
    _by_key(app.radio, "plot_mode_").set_value("Signal Inspection").run(timeout=T)
    beat = 3500

    def click():
        """Report the beat like the plot does, with the index of its curve."""
        data = figures[-1]["data"]
        curve = next(i for i, t in enumerate(data) if t.get("name") == "RR Intervals")
        time = app.session_state[f"plot_data_{PID}"]["sequential_timestamps"][beat]
        clicked[:] = [{"x": str(time), "curveNumber": curve, "pointNumber": beat}]
        app.run(timeout=T)
        assert not app.exception

    def marks():
        return [m["original_idx"] for m in app.session_state[f"manual_artifacts_{PID}"]]

    for expected in ([beat], [], [beat]):
        click()
        assert marks() == expected
        point = list(clicked)
        # Other widgets; nothing is reported while the plot is built again
        for reported in (point, point, [], point):
            clicked[:] = reported
            app.run(timeout=T)
            assert marks() == expected
