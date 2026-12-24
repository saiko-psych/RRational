"""Exclusion zones and inspector marks reach the exported NN data.

Zones were listed in the export while their beats stayed in the data. Marks set
in the inspector were ignored, and since the inspector counts the beats of an
exported file differently, its positions also replaced the app's detection.
"""

from __future__ import annotations

import shutil
import sys
from datetime import timedelta
from pathlib import Path

import pytest
import yaml

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from rrational.gui import persistence  # noqa: E402
from rrational.gui.rrational_export import load_rrational_v2  # noqa: E402
from rrational.inspector.artifact_store import load_marks, save_marks  # noqa: E402
from rrational.inspector.data_loader import Dataset  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
APP_PATH = REPO / "src" / "rrational" / "gui" / "app.py"
DEMO = REPO / "data" / "demo" / "hrv_logger"
PID = "0001CTRL"
T = 180.0
A, B = 3000, 5000


def _by_key(widgets, prefix):
    return next(w for w in widgets if (w.key or "").startswith(prefix))


def _open(tmp_path):
    at = AppTest.from_file(str(APP_PATH), default_timeout=T)
    at.session_state["data_dir"] = str(tmp_path / "raw")
    at.session_state["app_settings"] = {"plot_options": {"show_artifacts": True}}
    at.run(timeout=T)
    at.session_state["active_page"] = "Participants"
    return at.run(timeout=T)


def _inspect(path):
    """Open an export like the preprocessing panel of the inspector does."""
    ds = Dataset.from_path(path)
    entry = load_marks(ds, None) or {}
    ds.shared_marks = set(entry.get("shared") or ())
    return ds, {m["original_idx"] for m in entry.get("manual_artifacts") or []}


def _click(at, prefix):
    _by_key(at.button, prefix).click().run(timeout=T)
    assert not at.exception, [e.message for e in at.exception]


def _export(at, tmp_path):
    _click(at, "frag_save_btn_")
    return load_rrational_v2(tmp_path / "processed" / f"{PID}.rrational").sections[
        "late"
    ]


@pytest.fixture
def app(tmp_path, monkeypatch):
    """Participant with one saved section and a detection on it."""
    shutil.copytree(DEMO, tmp_path / "raw")
    monkeypatch.setattr(persistence, "PARTICIPANT_EVENTS_FILE", tmp_path / "pe.yml")
    monkeypatch.setattr(persistence, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(sys, "argv", ["app.py", "--test-mode"])
    at = _open(tmp_path)
    ts = at.session_state[f"plot_data_{PID}"]["timestamps"]
    persistence.save_section_validations(
        PID,
        "Default",
        {
            "late": {
                "is_valid": True,
                "start_event": {"canonical": "s", "timestamp": ts[A].isoformat()},
                "end_event": {"canonical": "e", "timestamp": ts[B].isoformat()},
                "beat_count": B - A,
                "duration_s": (ts[B] - ts[A]).total_seconds(),
            }
        },
        data_dir=str(tmp_path / "raw"),
    )
    _by_key(at.selectbox, "frag_artifact_method_").select("lipponen2019").run(timeout=T)
    _by_key(at.radio, "frag_artifact_scope_").set_value("all_validated").run(timeout=T)
    _click(at, "run_artifact_detection_")
    return at


def test_excluded_beats_are_not_exported(app, tmp_path):
    full = _export(app, tmp_path)
    ts = app.session_state[f"plot_data_{PID}"]["timestamps"]
    # Not saved to disk: the export uses the zones on screen
    app.session_state["participant_events"][PID]["exclusion_zones"] = [
        {"start": ts[3400], "end": ts[3600], "reason": "movement"},
        # Overlaps the first zone and the end of the section
        {"start": ts[4900], "end": ts[5000] + timedelta(minutes=10), "reason": ""},
    ]
    section = _export(app, tmp_path)

    inside = [
        i for i in range(A, B + 1) if ts[3400] <= ts[i] <= ts[3600] or ts[i] >= ts[4900]
    ]
    kept = [i for i in range(A, B + 1) if i not in set(inside)]
    rows = section.nn_intervals.data
    assert len(rows) == len(kept) < len(full.nn_intervals.data)
    assert rows == [full.nn_intervals.data[i - A] for i in kept]
    assert section.quality.usable_beats == len(kept)
    artifacts = [i for i in full.final_artifacts.indices if i in set(kept)]
    assert section.final_artifacts.indices == artifacts
    assert section.nn_correction.intervals_corrected == sum(r[2] for r in rows)
    for c in section.nn_intervals.corrections:
        assert rows[c["nn_idx"]][1:] == [c["corrected_nn_ms"], True]

    # Only the part of a zone inside the section is subtracted
    lost = (ts[3600] - ts[3400]) + (ts[5000] - ts[4900])
    assert section.quality.usable_duration_s == pytest.approx(
        (ts[B] - ts[A] - lost).total_seconds()
    )
    segments = [s for s in section.analysis_segments if s.type == "data"]
    assert [s.nn_count for s in segments] == [
        sum(i < inside[0] for i in kept),
        sum(i > inside[0] for i in kept),
    ]
    zone = section.exclusion_zones[0]
    assert (zone.start_beat_idx, zone.end_beat_idx) == (
        inside[0],
        3600 + inside.count(3601),
    )

    # The inspector still knows which beat of the recording each row is
    data = Dataset.from_path(tmp_path / "processed" / f"{PID}.rrational").data
    assert data.beat_index.tolist() == kept


def test_inspector_marks_on_an_export_reach_the_app(app, tmp_path):
    before = _export(app, tmp_path)
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    path = tmp_path / "processed" / f"{PID}.rrational"
    shared = tmp_path / "processed" / f"{PID}_artifacts.yml"
    record = yaml.safe_load(shared.read_text())["sections"]["late"]
    detected = set(record["algorithm_artifact_indices"])
    beat = next(
        i
        for i in range(A + 500, B)
        if not detected & {i - 1, i, i + 1}
        and abs(rr[i] - (rr[i - 1] + rr[i + 1]) / 2) > 20
    )

    ds, _ = _inspect(path)
    position = beat - A
    save_marks(ds, None, detected=[7], method="lipponen2019", added=[position])

    # The app's detection is untouched, the mark sits at the right beat
    after = yaml.safe_load(shared.read_text())["sections"]
    assert after.keys() == {"late"}
    assert after["late"]["algorithm_artifact_indices"] == sorted(detected)
    assert [m["plot_idx"] for m in after["late"]["manual_artifacts"]] == [beat]
    # ... and the inspector restores its own state
    restored = load_marks(Dataset.from_path(path), None)
    assert restored["algorithm_artifact_indices"] == [7]
    assert [m["original_idx"] for m in restored["manual_artifacts"]] == [position]

    # Next session of the app: the export applies the mark without further steps
    section = _export(_open(tmp_path), tmp_path)
    assert section.nn_intervals.data[position][1:] == [
        pytest.approx((rr[beat - 1] + rr[beat + 1]) / 2, abs=0.06),
        True,
    ]
    assert section.final_artifacts.count == before.final_artifacts.count + 1

    # Unmarked in the inspector: gone in the app as well
    ds, marked = _inspect(path)
    assert marked == {position}
    save_marks(ds, None, detected=[7], method="lipponen2019", added=[])
    section = _export(_open(tmp_path), tmp_path)
    assert section.nn_intervals.data == before.nn_intervals.data


def test_old_inspector_marks_are_checked_against_the_beat(app, tmp_path):
    """Without a position in the recording only marks that fit are used."""
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    persistence.save_artifact_corrections(
        PID,
        [
            {"original_idx": 1000, "rr_value": float(rr[1000]), "timestamp": 1.0},
            {"original_idx": 2000, "rr_value": rr[2000] + 50.0, "timestamp": 2.0},
        ],
        set(),
        data_dir=str(tmp_path / "raw"),
        section_key="_full",
    )
    at = _open(tmp_path)
    marks = at.session_state[f"manual_artifacts_{PID}"]
    assert [m.get("plot_idx") for m in marks] == [1000, None]
    assert any("1 mark(s) from the inspector" in w.value for w in at.warning)


def _shared(tmp_path):
    file = tmp_path / "processed" / f"{PID}_artifacts.yml"
    return yaml.safe_load(file.read_text())["sections"]


def _beats(record):
    return sorted(m["original_idx"] for m in record["manual_artifacts"])


def test_the_inspector_only_changes_marks_the_user_touched(app, tmp_path):
    rr = app.session_state[f"plot_data_{PID}"]["rr_values"]
    ts = app.session_state[f"plot_data_{PID}"]["timestamps"]
    app.session_state[f"manual_artifacts_{PID}"] = [
        {"original_idx": i, "plot_idx": i, "rr_value": rr[i], "source": "manual"}
        for i in (3500, 3700)
    ]
    _export(app, tmp_path)
    path = tmp_path / "processed" / f"{PID}.rrational"

    # Detect in the inspector, without a mark there
    ds, marked = _inspect(path)
    assert marked == {3500 - A, 3700 - A}
    save_marks(ds, None, detected=[7], added=marked, removed=[])
    save_marks(ds, None, detected=[8])  # batch run
    assert _beats(_shared(tmp_path)["late"]) == [3500, 3700]

    # A mark in an exclusion zone is not visible, but stays
    app.session_state["participant_events"][PID]["exclusion_zones"] = [
        {"start": ts[3690], "end": ts[3710], "reason": ""}
    ]
    _export(app, tmp_path)
    ds, marked = _inspect(path)
    assert marked == {3500 - A}
    save_marks(ds, None, added=marked | {600}, removed=[])
    assert _beats(_shared(tmp_path)["late"]) == [3500, 3600, 3700]

    # This session does not know the new mark, so it must not overwrite it
    _click(app, "frag_save_btn_")
    assert any("changed in the inspector" in e.value for e in app.error)
    assert _beats(_shared(tmp_path)["late"]) == [3500, 3600, 3700]

    # Removed in the app: does not come back from the inspector
    at = _open(tmp_path)
    marks = at.session_state[f"manual_artifacts_{PID}"]
    at.session_state[f"manual_artifacts_{PID}"] = [
        m for m in marks if m["original_idx"] != 3600
    ]
    _export(at, tmp_path)  # the zone was not saved, so beat 3700 is back
    ds, marked = _inspect(path)
    assert marked == {3500 - A, 3700 - A}
    save_marks(ds, None, added=marked, removed=[])
    assert _beats(_shared(tmp_path)["late"]) == [3500, 3700]


def test_mark_and_zone_at_the_edge_keep_the_section(tmp_path, app):
    """The record of a mark must not take the shortened section as its range."""
    (tmp_path / "processed" / f"{PID}_artifacts.yml").unlink(missing_ok=True)
    app.session_state[f"artifacts_{PID}"] = {}
    ts = app.session_state[f"plot_data_{PID}"]["timestamps"]
    events = app.session_state["participant_events"][PID]
    events["exclusion_zones"] = [{"start": ts[A], "end": ts[3300], "reason": ""}]
    shortened = _export(app, tmp_path)
    ds, _ = _inspect(tmp_path / "processed" / f"{PID}.rrational")
    save_marks(ds, None, added=[500], removed=[])
    beat = int(ds.data.beat_index[500])
    assert _beats(_shared(tmp_path)["late"]) == [beat]

    at = _open(tmp_path)
    at.session_state["participant_events"][PID]["exclusion_zones"] = []
    section = _export(at, tmp_path)
    assert len(shortened.nn_intervals.data) < B + 1 - A
    assert len(section.nn_intervals.data) == B + 1 - A
    assert section.nn_intervals.data[beat - A][2]


def test_marks_that_the_app_cannot_take_stay_in_the_inspector(app, tmp_path):
    """A mark without its detection would remove all other corrections."""
    before = _export(app, tmp_path)
    path = tmp_path / "processed" / f"{PID}.rrational"
    shared = tmp_path / "processed" / f"{PID}_artifacts.yml"
    record = yaml.safe_load(shared.read_text())

    def mark_and_reopen():
        ds, marked = _inspect(path)
        note = save_marks(ds, None, added={700}, removed=[])
        assert "stay in the inspector" in note
        assert _inspect(path)[1] == {700}
        (tmp_path / "processed" / f"{PID}.inspector.yml").unlink()
        return _export(_open(tmp_path), tmp_path)

    shared.unlink()
    assert mark_and_reopen().nn_intervals.data == before.nn_intervals.data
    assert not shared.exists()

    # Record from v0.9.3: indices relative to the section
    late = record["sections"]["late"]
    late["algorithm_artifact_indices"] = [
        i - A for i in late["algorithm_artifact_indices"]
    ]
    late["indices_by_type"] = {}
    late["scope"] = {"type": "section", "name": "late", "offset": A}
    shared.write_text(yaml.safe_dump(record))
    assert mark_and_reopen().nn_intervals.data == before.nn_intervals.data
    assert _shared(tmp_path) == record["sections"]


def test_update_marks(tmp_path):
    def mark(i, **kwargs):
        return {"original_idx": i, "plot_idx": i, **kwargs}

    persistence.save_artifact_corrections(
        "P",
        [mark(10), mark(20), {"original_idx": 25}],
        {30, 40},
        project_path=tmp_path,
        algorithm_artifacts=[30, 40],
        scope={"type": "section", "name": "a", "offset": 0, "length": 100},
        section_key="a",
    )
    folder = tmp_path / "data" / "processed"
    sections = {"a": (0, 100), "b": (200, 300)}

    def records():
        return persistence.load_artifact_corrections("P", project_path=tmp_path)[
            "sections"
        ]

    add = [mark(i, source="inspector") for i in (30, 250)]
    assert persistence.update_marks(folder, "P", add, {20, 25}, sections) == set()
    a, b = records()["a"], records()["b"]
    # 25 has no plot_idx: a position in an old file, not a beat
    assert _beats(a) == [10, 25, 30]
    assert a["excluded_artifact_indices"] == [40]
    assert a["algorithm_artifact_indices"] == [30, 40]
    assert _beats(b) == [250]
    assert a["marks_changed"] and b["marks_changed"]
    # Outside of everything
    assert persistence.update_marks(folder, "P", [mark(500)], set(), sections) == {500}


def test_marks_reach_sections_that_are_not_detected_again(app, tmp_path):
    _export(app, tmp_path)
    ds, marked = _inspect(tmp_path / "processed" / f"{PID}.rrational")
    save_marks(ds, None, added=marked | {500}, removed=[])

    at = _open(tmp_path)
    _by_key(at.selectbox, "frag_artifact_method_").select("lipponen2019").run(timeout=T)
    _by_key(at.radio, "frag_artifact_scope_").set_value("custom").run(timeout=T)
    _by_key(at.button, "confirm_detection_").click().run(timeout=T)
    assert at.session_state[f"artifacts_{PID}"]["scope"]["type"] == "custom"
    at.run(timeout=T)  # the detection ended in a rerun with other widgets
    raw = at.session_state[f"plot_data_{PID}"]["rr_values"]
    section = _export(at, tmp_path)
    neighbours = (raw[A + 499] + raw[A + 501]) / 2
    assert section.nn_intervals.data[500][1] == pytest.approx(neighbours, abs=0.1)
    assert "marks_changed" not in _shared(tmp_path)["late"]


def test_a_mark_only_replaces_an_exclusion(tmp_path):
    persistence.save_artifact_corrections(
        "P",
        [],
        {30, 40},
        project_path=tmp_path,
        algorithm_artifacts=[30, 40],
        scope={"type": "section", "name": "a", "offset": 0, "length": 100},
        section_key="a",
    )
    folder = tmp_path / "data" / "processed"
    persistence.update_marks(
        folder, "P", [{"original_idx": 30, "plot_idx": 30}], set(), {}
    )
    persistence.update_marks(folder, "P", [], {30}, {})
    record = persistence.load_artifact_corrections("P", project_path=tmp_path)
    record = record["sections"]["a"]
    assert set(record["excluded_artifact_indices"]) == {30, 40}
    assert record["manual_artifacts"] == []
