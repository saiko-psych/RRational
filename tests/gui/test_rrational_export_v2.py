"""Tests for build_rrational_v2 (v2.0 .rrational export consolidation)."""

from __future__ import annotations

from importlib.metadata import version

import pytest

from rrational.gui.persistence import (
    save_artifact_corrections,
    save_nn_intervals,
    save_section_validations,
)
from rrational.gui.rrational_export import build_rrational_v2

PID = "P01"


def _validation(start_beat: int, end_beat: int, start_ts: str, end_ts: str) -> dict:
    return {
        "is_valid": True,
        "start_event": {
            "canonical": "s",
            "timestamp": start_ts,
            "beat_idx": start_beat,
        },
        "end_event": {"canonical": "e", "timestamp": end_ts, "beat_idx": end_beat},
        "duration_s": 300.0,
        "beat_count": end_beat - start_beat,
    }


def _intervals(n: int, first_value: int = 800) -> list[list]:
    """n NN intervals whose nn_ms encodes the index (first_value + i)."""
    return [[i * 800, first_value + i, False] for i in range(n)]


@pytest.fixture
def project(tmp_path):
    return tmp_path


def test_software_version_comes_from_package_metadata(project):
    save_section_validations(
        PID,
        "g",
        {"rest": _validation(0, 10, "2024-01-01T10:00:00", "2024-01-01T10:05:00")},
        project_path=project,
    )
    export, _ = build_rrational_v2(PID, ["rest"], project_path=project)
    assert export.metadata.software_versions["rrational"] == version("rrational")
    assert export.metadata.software_versions["rrational"] != "0.7.7"


# --- scope offset when slicing a section from a broader NN scope -------------


def _save_parent(project, name, n, scope_offset=None, corrections=None):
    nn = {
        "correction_method": "kubios",
        "corrected_at": "2024-01-01T11:00:00",
        "original_beat_count": n,
        "final_nn_count": n,
        "intervals": _intervals(n),
        "corrections": corrections or [],
    }
    if scope_offset is not None:
        nn["scope_offset"] = scope_offset
    save_nn_intervals(PID, name, nn, project_path=project)


def _save_section(project, start_beat, end_beat):
    save_section_validations(
        PID,
        "g",
        {
            "rest": _validation(
                start_beat, end_beat, "2024-01-01T10:00:00", "2024-01-01T10:05:00"
            )
        },
        project_path=project,
    )


def test_scope_offset_is_persisted_and_loaded(project):
    from rrational.gui.persistence import load_nn_intervals

    _save_parent(project, "measurement", 50, scope_offset=100)
    loaded = load_nn_intervals(PID, project_path=project)["sections"]["measurement"]
    assert loaded["scope_offset"] == 100


def test_slice_from_parent_uses_scope_offset(project):
    # measurement scope starts at global beat 100; section is global beats 110-120
    _save_parent(
        project,
        "measurement",
        50,
        scope_offset=100,
        corrections=[
            {"nn_idx": 12, "original_rr_ms": 1500, "corrected_nn_ms": 812},
            {"nn_idx": 40, "original_rr_ms": 1500, "corrected_nn_ms": 840},
        ],
    )
    _save_section(project, 110, 120)

    export, warnings = build_rrational_v2(PID, ["rest"], project_path=project)

    nn = export.sections["rest"].nn_intervals
    # local beats 10..19 of the parent -> nn_ms 810..819
    assert [iv[1] for iv in nn.data] == list(range(810, 820))
    assert nn.data[0][0] == 0  # timestamps re-based to section start
    # only the correction at local idx 12 falls in the slice, re-indexed to 2
    assert [c["nn_idx"] for c in nn.corrections] == [2]
    assert any("sliced from 'measurement'" in w for w in warnings)


def test_section_outside_parent_scope_is_not_sliced(project):
    _save_parent(project, "measurement", 50, scope_offset=100)
    _save_section(project, 10, 20)  # before the scope starts

    export, _ = build_rrational_v2(PID, ["rest"], project_path=project)
    assert export.sections["rest"].nn_intervals.data == []


def test_legacy_parent_without_offset_is_skipped_not_misaligned(project):
    # Old files have no scope_offset: the old code would silently slice
    # beats 10..19 here even though the scope may not start at beat 0.
    _save_parent(project, "measurement", 50)
    _save_section(project, 10, 20)

    export, warnings = build_rrational_v2(PID, ["rest"], project_path=project)
    assert export.sections["rest"].nn_intervals.data == []
    assert any("no scope offset" in w for w in warnings)


def test_full_scope_without_offset_defaults_to_zero(project):
    _save_parent(project, "_full", 50)
    _save_section(project, 10, 20)

    export, _ = build_rrational_v2(PID, ["rest"], project_path=project)
    assert [iv[1] for iv in export.sections["rest"].nn_intervals.data] == list(
        range(810, 820)
    )


# --- VNS multi-file recording gaps ------------------------------------------


def test_vns_gaps_are_exported_and_split_segments(project):
    from datetime import datetime

    # section 10:00:00-10:05:00 (300 s); file gap 10:02:00-10:02:30 inside it,
    # second gap outside the section
    _save_parent(project, "rest", 100)
    _save_section(project, 0, 100)
    gaps = [
        {
            "after_file": "P01_a.txt",
            "before_file": "P01_b.txt",
            "gap_start": datetime(2024, 1, 1, 10, 2, 0),
            "gap_end": datetime(2024, 1, 1, 10, 2, 30),
            "gap_duration_s": 30.0,
        },
        {
            "after_file": "P01_b.txt",
            "before_file": "P01_c.txt",
            "gap_start": datetime(2024, 1, 1, 11, 0, 0),
            "gap_end": datetime(2024, 1, 1, 11, 1, 0),
            "gap_duration_s": 60.0,
        },
    ]

    export, _ = build_rrational_v2(
        PID, ["rest"], project_path=project, recording_gaps=gaps
    )

    assert [g.gap_id for g in export.recording_gaps] == ["gap_1", "gap_2"]
    assert export.recording_gaps[0].gap_start == "2024-01-01T10:02:00"
    assert export.recording_gaps[0].after_file == "P01_a.txt"

    section = export.sections["rest"]
    assert [g.gap_id for g in section.gaps] == ["gap_1"]
    assert section.quality.usable_duration_s == pytest.approx(270.0)
    types = [seg.type for seg in section.analysis_segments]
    assert types.count("data") == 2  # split at the gap
    assert "gap" in types


def test_gap_partially_overlapping_section_is_clipped(project):
    from datetime import datetime

    _save_parent(project, "rest", 100)
    _save_section(project, 0, 100)
    gaps = [
        {
            "after_file": "a",
            "before_file": "b",
            "gap_start": datetime(2024, 1, 1, 9, 59, 0),
            "gap_end": datetime(2024, 1, 1, 10, 0, 20),
            "gap_duration_s": 80.0,
        }
    ]
    export, _ = build_rrational_v2(
        PID, ["rest"], project_path=project, recording_gaps=gaps
    )
    assert export.sections["rest"].quality.usable_duration_s == pytest.approx(280.0)


def test_no_gaps_by_default(project):
    _save_parent(project, "rest", 100)
    _save_section(project, 0, 100)
    export, _ = build_rrational_v2(PID, ["rest"], project_path=project)
    assert export.recording_gaps == []
    assert export.sections["rest"].gaps == []


def test_gaps_survive_save_load_roundtrip(project):
    from datetime import datetime

    from rrational.gui.rrational_export import load_rrational_v2, save_rrational_v2

    _save_parent(project, "rest", 100)
    _save_section(project, 0, 100)
    gaps = [
        {
            "after_file": "a",
            "before_file": "b",
            "gap_start": datetime(2024, 1, 1, 10, 2, 0),
            "gap_end": datetime(2024, 1, 1, 10, 2, 30),
            "gap_duration_s": 30.0,
        }
    ]
    export, _ = build_rrational_v2(
        PID, ["rest"], project_path=project, recording_gaps=gaps
    )
    out = project / "out.rrational"
    save_rrational_v2(export, out)
    loaded = load_rrational_v2(out)
    assert [g.gap_id for g in loaded.recording_gaps] == ["gap_1"]
    assert [g.gap_id for g in loaded.sections["rest"].gaps] == ["gap_1"]


# --- which saved files describe a section ------------------------------------


def _save_nn(project, name, value, at, offset=None, flagged=()):
    rows = [[i * 800, value, i in flagged] for i in range(200)]
    nn = {"correction_method": "kubios", "corrected_at": at, "intervals": rows}
    nn["corrections"] = [{"nn_idx": i} for i in flagged]
    if offset is not None:
        nn["scope_offset"] = offset
    save_nn_intervals(PID, name, nn, project_path=project)


def _build(project, **kwargs):
    export, warnings = build_rrational_v2(PID, ["rest"], project_path=project, **kwargs)
    return export.sections["rest"], warnings


def test_newer_full_detection_replaces_an_old_section_file(project):
    _save_section(project, 20, 120)
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00")
    _save_nn(project, "_full", 900, "2024-01-01T09:00:00")
    assert _build(project)[0].nn_intervals.data[0][1] == 700
    _save_nn(project, "_full", 900, "2024-01-01T11:00:00")
    assert _build(project)[0].nn_intervals.data[0][1] == 900
    # Other scopes are saved next to the section and never replace it
    _save_nn(project, "measurement", 500, "2024-01-01T12:00:00", offset=0)
    _save_nn(project, "_full", 900, "2024-01-01T09:00:00")
    assert _build(project)[0].nn_intervals.data[0][1] == 700


def test_artifacts_outside_the_section_are_not_counted(project):
    _save_section(project, 20, 120)
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00", offset=20)
    save_artifact_corrections(
        PID,
        [{"original_idx": i} for i in (5, 50, 150)],
        {30, 160},
        project_path=project,
        algorithm_artifacts=[30, 40],
        algorithm_method="lipponen2019",
        scope={"type": "section", "name": "rest", "offset": 20, "length": 100},
        section_key="rest",
    )
    section, _ = _build(project)
    assert section.final_artifacts.indices == [40, 50]
    assert section.manual_artifacts.added_indices == [50]


def test_missing_artifact_record_is_not_reported_as_clean(project):
    _save_section(project, 20, 120)
    section, _ = _build(project)
    assert section.quality.grade == "unknown"
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00", flagged=range(30))
    section, warnings = _build(project)
    assert section.final_artifacts.count == 30
    assert section.quality.grade == "poor"
    assert any("record is missing" in w for w in warnings)


def test_zones_without_a_recording_and_in_old_files(project):
    """Saved zones are applied by time; files that still need it are recognised."""
    from datetime import datetime
    from types import SimpleNamespace

    from rrational.gui.persistence import save_participant_events
    from rrational.gui.rrational_export import has_unapplied_exclusions
    from rrational.gui.tabs.analysis import _without_excluded

    _save_section(project, 0, 200)
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00")
    section, _ = _build(project)
    start = section.validation.start_event.timestamp
    t0 = datetime.fromisoformat(start)
    zone = {"start": start, "end": start[:-2] + "08", "reason": "x"}
    save_participant_events(PID, {"exclusion_zones": [zone]}, project_path=project)

    section, warnings = _build(project)
    assert len(section.nn_intervals.data) == 189  # 0.8 s per beat, 0 to 8 s
    assert any("11 beats in exclusion zones" in w for w in warnings)
    assert not has_unapplied_exclusions(section)
    # The raw data fallback of the analysis leaves the same time out
    beats = [
        SimpleNamespace(timestamp=t0.replace(second=s), rr_ms=800) for s in (0, 8, 9)
    ]
    assert _without_excluded(beats, section) == beats[2:]

    zone = section.exclusion_zones[0]
    zone.start_beat_idx = zone.end_beat_idx = 0
    assert has_unapplied_exclusions(section)


def _save_record(project, name, indices, **scope):
    save_artifact_corrections(
        PID,
        [],
        set(),
        project_path=project,
        algorithm_artifacts=indices,
        algorithm_method="lipponen2019",
        scope={"type": "section", "name": name, **scope},
        section_key=name,
    )


def test_intervals_and_artifacts_come_from_the_same_detection(project):
    """\"Apply to All Sections" saves intervals for a section, but no artifacts."""
    _save_section(project, 20, 120)
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00", offset=20)
    _save_nn(project, "measurement", 900, "2024-01-02T10:00:00", offset=0, flagged=[50])
    _save_record(project, "measurement", [50], offset=0, length=200)
    section, _ = _build(project)
    assert section.final_artifacts.indices == [50]
    assert section.nn_intervals.data[30][1:] == [900, True]
    assert section.nn_correction.intervals_corrected == 1

    # With a detection of its own, the section keeps both and the user is told
    _save_record(project, "rest", [], offset=20, length=100)
    section, warnings = _build(project)
    assert section.nn_intervals.data[30][1:] == [700, False]
    assert section.final_artifacts.count == 0
    assert any("'measurement' is newer" in w for w in warnings)


def test_segments_with_mixed_time_zones(project):
    from datetime import datetime

    _save_parent(project, "rest", 100)
    save_section_validations(
        PID,
        "g",
        {
            "rest": _validation(
                0, 100, "2024-01-01T10:00:00+00:00", "2024-01-01T10:05:00+00:00"
            )
        },
        project_path=project,
    )
    gap = {
        "gap_start": datetime(2024, 1, 1, 10, 2, 0),
        "gap_end": datetime(2024, 1, 1, 10, 2, 30),
        "gap_duration_s": 30.0,
    }
    section, _ = _build(project, recording_gaps=[gap])
    assert [s.type for s in section.analysis_segments] == ["data", "gap", "data"]


def test_intervals_that_do_not_fit_the_recording_are_not_used(project):
    from datetime import datetime, timedelta

    start = datetime(2024, 1, 1, 10)
    times = [start + timedelta(milliseconds=800 * i) for i in range(400)]
    known = {
        "recording_timestamps": times,
        "section_beats": {"rest": (20, 120)},
        "raw_rr_fallback": {"rest": [[i * 800, 801] for i in range(100)]},
    }
    _save_section(project, 20, 120)

    def value(**kwargs):
        section, warnings = _build(project, **{**known, **kwargs})
        rejected = any("do not fit the recording" in w for w in warnings)
        assert len(section.nn_intervals.data) == 100
        return section.nn_intervals.data[0][1], rejected

    # Section file with the intervals of a wider scope (up to v0.9.3)
    _save_nn(project, "rest", 700, "2024-01-01T10:00:00")
    assert value() == (801, True)

    # Every 2nd beat of the recording: right length for the section, wrong beats
    rows = [[i * 1600, 700, False] for i in range(100)]
    nn = {"corrected_at": "2024-01-01T10:00:00", "intervals": rows, "scope_offset": 20}
    save_nn_intervals(PID, "rest", nn, project_path=project)
    assert value() == (801, True)

    nn["intervals"] = [[i * 800, 700, False] for i in range(100)]
    save_nn_intervals(PID, "rest", nn, project_path=project)
    assert value() == (700, False)


def test_saved_intervals_with_other_times_still_match(monkeypatch):
    """The place and number of the intervals count more than their times."""
    import time
    from datetime import datetime, timedelta

    from rrational.gui.rrational_export import nn_matches_recording

    monkeypatch.setenv("TZ", "Europe/Berlin")
    time.tzset()
    try:
        start = datetime(2025, 3, 29, 23)  # summer time starts at 2:00
        ts = [start + timedelta(seconds=i) for i in range(20000)]

        def nn(offset, n, step=1000):
            rows = [[i * step, 1000.0, False] for i in range(n)]
            return {"scope_offset": offset, "intervals": rows}

        night = {"night": (100, 19100)}
        # Added-up intervals of a recording with a gap (Signal Inspection)
        assert nn_matches_recording("night", nn(100, 19000, 990), night, ts)
        assert nn_matches_recording("_full", nn(0, 20000, 990), {}, ts)
        # Thinned data: every 2nd beat
        assert not nn_matches_recording("night", nn(50, 9500, 2000), night, ts)
        assert not nn_matches_recording("_full", nn(0, 10000, 2000), {}, ts)
        # Position of the scope unknown: up to v0.9.3 an hour off
        old = nn(100, 19000)
        for i, row in enumerate(old["intervals"]):
            row[0] = int((ts[100 + i].timestamp() - ts[100].timestamp()) * 1000)
        assert nn_matches_recording("measurement", old, {}, ts)
    finally:
        monkeypatch.undo()
        time.tzset()
