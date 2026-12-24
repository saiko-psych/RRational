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

    ds = Dataset.from_path(path)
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
    save_marks(Dataset.from_path(path), None, detected=[7], method="lipponen2019")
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


def test_sync_keeps_marks_of_the_app(tmp_path):
    def mark(i, **kwargs):
        return {"original_idx": i, "plot_idx": i, **kwargs}

    persistence.save_artifact_corrections(
        "P",
        [mark(10), mark(20, source="inspector")],
        {30, 40},
        project_path=tmp_path,
        algorithm_artifacts=[30, 40],
        scope={"type": "section", "name": "a", "offset": 0, "length": 100},
        section_key="a",
    )

    def sync(beats):
        persistence.sync_external_marks(
            "P",
            [mark(i, source="inspector") for i in beats],
            source="inspector",
            sections={"a": (0, 100), "b": (200, 300)},
            project_path=tmp_path,
        )
        saved = persistence.load_artifact_corrections("P", project_path=tmp_path)
        return saved["sections"]

    records = sync([10, 30, 250])
    assert [m["original_idx"] for m in records["a"]["manual_artifacts"]] == [10, 30]
    assert records["a"]["excluded_artifact_indices"] == [40]
    assert records["b"]["scope"]["offset"] == 200
    # Nothing new: the file is not touched, so the NN data stays valid
    assert sync([10, 30, 250]) == records
