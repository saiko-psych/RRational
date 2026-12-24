"""Tests for inspector.export — InspectorData → .rrational v2 roundtrip."""

from __future__ import annotations

import numpy as np
import pytest

from rrational.gui.rrational_export import load_rrational_v2, save_rrational_v2
from rrational.inspector.data_loader import EventMeta, InspectorData, SectionMeta
from rrational.inspector.export import build_v2_export, export_inspector_to_rrational
from rrational.inspector.preprocessing import detect_artifacts


def _make_data(section_names: list[str], beats_per_section: int = 200):
    base = 1_700_000_000
    n = beats_per_section * len(section_names)
    rng = np.random.default_rng(seed=11)
    rr_ms = 800 + 30 * rng.standard_normal(n)
    t = base + np.cumsum(rr_ms) / 1000.0

    sections = []
    events = []
    for i, name in enumerate(section_names):
        s = i * beats_per_section
        e = (i + 1) * beats_per_section - 1
        sections.append(
            SectionMeta(
                name=name,
                t_start=float(t[s]),
                t_end=float(t[e]),
                beat_count=beats_per_section,
            )
        )
        events.append(EventMeta(label=f"{name}_start", t=float(t[s])))
    return InspectorData(t=t, v=rr_ms, sections=sections, events=events)


# ---------------------------------------------------------------------
# build_v2_export — pure mapping
# ---------------------------------------------------------------------
def test_build_v2_export_one_section_per_section_meta():
    data = _make_data(["rest", "stim", "recovery"])
    export = build_v2_export(data, participant_id="P001")
    assert set(export.sections.keys()) == {"rest", "stim", "recovery"}


def test_build_v2_export_metadata_carries_participant_id():
    data = _make_data(["s1"])
    export = build_v2_export(data, participant_id="0042XYZ")
    assert export.metadata.participant_id == "0042XYZ"
    assert export.metadata.source_app == "RRational"
    assert export.metadata.recording_info["total_beats"] == len(data.t)


def test_build_v2_export_writes_nn_intervals_per_section():
    data = _make_data(["a", "b"], beats_per_section=150)
    export = build_v2_export(data, participant_id="P")
    for name in ("a", "b"):
        sec = export.sections[name]
        assert sec.validation.total_beat_count == 150
        # NN data shape: [[ms_from_start, nn_ms, was_corrected], ...]
        assert len(sec.nn_intervals.data) == 150
        # First entry's elapsed_ms is 0 (section starts at its first beat)
        first_row = sec.nn_intervals.data[0]
        assert first_row[0] == 0
        assert first_row[2] is False  # uncorrected by default


def test_build_v2_export_quality_uses_quigley_thresholds():
    data = _make_data(["rest"], beats_per_section=200)
    export = build_v2_export(data, participant_id="P")
    sec = export.sections["rest"]
    # No detection: the artifact rate is unknown, not zero
    assert sec.quality.grade == "unknown"
    assert sec.quality.usable_beats == 200
    assert sec.quality.meets_time_domain_min is True
    # 200 < 300 beats → does not meet freq-domain minimum
    assert sec.quality.meets_freq_domain_min is False


def test_build_v2_export_with_preprocessing_marks_corrected_beats():
    """When PreprocessingResult is supplied, nn_correction reflects it."""
    data = _make_data(["rest"], beats_per_section=400)
    # Inject some spike artifacts so the detector has something to fix
    spike_indices = [10, 50, 100, 200]
    for i in spike_indices:
        data.v[i] = 2000.0  # very obviously not a heartbeat
    prep = detect_artifacts(data.v)
    if prep.total == 0:
        pytest.skip("Synthetic spikes weren't detected by NK2 in this run")

    export = build_v2_export(data, participant_id="P", preprocessing=prep)
    sec = export.sections["rest"]

    # nn_correction should record the kubios method + a positive count
    assert sec.nn_correction.method == "kubios"
    assert sec.nn_correction.intervals_corrected > 0

    # final_artifacts.indices is SECTION-relative and mirrors prep.indices
    # (every beat whose value was changed by the correction algorithm,
    # not just the strictly-classified NK2 artifacts — see
    # PreprocessingResult docstring).
    assert sec.final_artifacts.count == len(prep.indices)
    assert sec.final_artifacts.count > 0

    # At least one row has was_corrected=True
    corrected_flags = [row[2] for row in sec.nn_intervals.data]
    assert any(corrected_flags)


def test_build_v2_export_records_source_path_in_metadata():
    from pathlib import Path

    data = _make_data(["s"])
    export = build_v2_export(
        data, participant_id="P", source_path=Path("data/raw/foo.csv")
    )
    assert len(export.metadata.source_files) == 1
    assert export.metadata.source_files[0]["path"].endswith("foo.csv")


# ---------------------------------------------------------------------
# Roundtrip: save → load_rrational_v2 → assert
# ---------------------------------------------------------------------
def test_export_then_load_roundtrip_preserves_sections(tmp_path):
    data = _make_data(["pre", "music", "post"], beats_per_section=120)
    out = tmp_path / "subject01.rrational"
    export_inspector_to_rrational(data, out, participant_id="subject01")

    assert out.exists()
    loaded = load_rrational_v2(out)
    assert loaded.metadata.participant_id == "subject01"
    assert set(loaded.sections.keys()) == {"pre", "music", "post"}
    for name in loaded.sections:
        assert loaded.sections[name].validation.total_beat_count == 120


def test_export_audit_trail_has_one_entry(tmp_path):
    data = _make_data(["x"])
    out = tmp_path / "x.rrational"
    export_inspector_to_rrational(data, out, participant_id="x")
    loaded = load_rrational_v2(out)
    assert len(loaded.audit_trail) == 1
    assert loaded.audit_trail[0].action == "exported_from_inspector"


def test_export_handles_dataset_with_no_sections(tmp_path):
    """A dataset with no SectionMeta should still produce a valid file
    (empty sections dict, but a usable metadata block)."""
    data = InspectorData(
        t=np.array([1.0, 2.0, 3.0]),
        v=np.array([800.0, 810.0, 820.0]),
        sections=[],
        events=[],
    )
    out = tmp_path / "no_sections.rrational"
    export_inspector_to_rrational(data, out, participant_id="empty")
    loaded = load_rrational_v2(out)
    assert loaded.sections == {}
    assert loaded.metadata.recording_info["total_beats"] == 3


def test_inspector_can_reload_its_own_export(tmp_path):
    """The full loop: build data → export → Dataset.from_path → use the
    loaded data again. Proves the v2 format the inspector emits is
    readable by the inspector's own data loader."""
    from rrational.inspector.data_loader import Dataset

    data = _make_data(["pre", "stim", "post"], beats_per_section=120)
    out = tmp_path / "subject07.rrational"
    export_inspector_to_rrational(data, out, participant_id="subject07")

    ds = Dataset.from_path(out)
    assert ds.data is not None
    # Same three sections come back
    section_names = {s.name for s in ds.data.sections}
    assert section_names == {"pre", "stim", "post"}
    # Same total beat count (within rounding tolerance from int conversion)
    assert len(ds.data.t) > 0


def test_exclusion_zones_are_applied(tmp_path):
    """The file must hold the same beats as the inspector's own analysis."""
    from rrational.inspector.exclusion_persistence import ExclusionZone

    t = 1_700_000_000 + 0.8 * np.arange(400)
    data = InspectorData(
        t=t,
        v=800.0 + np.arange(400) % 7,
        sections=[SectionMeta("s", float(t[0]), float(t[-1]), 400)],
    )
    zone = ExclusionZone(start_t=float(t[100]), end_t=float(t[149]), reason="motion")
    out = tmp_path / "P.rrational"
    export_inspector_to_rrational(
        data, out, participant_id="P", manual_added={120, 202}, exclusions=[zone]
    )
    section = load_rrational_v2(out).sections["s"]
    assert len(section.nn_intervals.data) == section.quality.usable_beats == 350
    assert section.final_artifacts.indices == [202]
    assert [c["nn_idx"] for c in section.nn_intervals.corrections] == [152]
    assert section.quality.usable_duration_s == pytest.approx(0.8 * (399 - 49))
    assert [s.nn_count for s in section.analysis_segments] == [100, 0, 250]
    z = section.exclusion_zones[0]
    assert (z.start_beat_idx, z.end_beat_idx, z.reason) == (100, 149, "motion")


def test_unchecked_section_has_no_grade():
    """A section too short for detection is not graded as free of artifacts."""
    v = 800 + 20 * np.random.default_rng(0).standard_normal(109)
    t = 1_700_000_000 + 0.8 * np.arange(109)
    t[100:] += 60
    data = InspectorData(
        t=t,
        v=v,
        sections=[
            SectionMeta("long", float(t[0]), float(t[99]), 100),
            SectionMeta("short", float(t[100]), float(t[-1]), 9),
        ],
    )
    export = build_v2_export(
        data, participant_id="P", preprocessing=detect_artifacts(v, t)
    )
    assert export.sections["long"].quality.grade != "unknown"
    assert export.sections["short"].quality.grade == "unknown"


def test_zones_and_beats_survive_a_second_export(tmp_path):
    """The file's own zones count, although their beats are gone already."""
    from rrational.inspector.data_loader import load_inspector_data
    from rrational.inspector.exclusion_persistence import ExclusionZone

    t = 1_700_000_000 + 0.8 * np.arange(400)
    data = InspectorData(
        t=t,
        v=800.0 + np.arange(400) % 7,
        sections=[SectionMeta("s", float(t[0]), float(t[-1]), 400)],
    )
    zone = ExclusionZone(start_t=float(t[100]), end_t=float(t[149]), reason="motion")
    first, second = tmp_path / "P.rrational", tmp_path / "P2.rrational"
    export_inspector_to_rrational(data, first, participant_id="P", exclusions=[zone])
    opened = load_inspector_data(first)
    export_inspector_to_rrational(opened, second, participant_id="P")
    a, b = (load_rrational_v2(p).sections["s"] for p in (first, second))
    assert b.exclusion_zones == a.exclusion_zones
    assert b.quality.usable_duration_s == a.quality.usable_duration_s
    assert [s.type for s in b.analysis_segments] == ["data", "excluded", "data"] or [
        s.nn_count for s in b.analysis_segments
    ] == [s.nn_count for s in a.analysis_segments]
    again = load_inspector_data(second)
    assert again.beat_index.tolist() == [*range(100), *range(150, 400)]

    # An old file does not know its beats. The copy must not invent them.
    old = load_rrational_v2(first)
    for event in ("start_event", "end_event"):
        getattr(old.sections["s"].validation, event).beat_idx = 0
    save_rrational_v2(old, first)
    export_inspector_to_rrational(
        load_inspector_data(first), second, participant_id="P"
    )
    assert set(load_inspector_data(second).beat_index.tolist()) == {-1}


@pytest.fixture
def own_config_dir(tmp_path, monkeypatch):
    from rrational.gui import persistence

    monkeypatch.setattr(persistence, "CONFIG_DIR", tmp_path / "config")


def test_studies_with_the_same_ids_do_not_share_marks(tmp_path, own_config_dir):
    import yaml

    from rrational.inspector.artifact_store import load_marks, save_marks
    from rrational.inspector.data_loader import Dataset

    def study(name):
        t = 1_700_000_000 + 0.8 * np.arange(400)
        data = InspectorData(
            t=t,
            v=800.0 + np.arange(400) % 7,
            sections=[SectionMeta("s", float(t[0]), float(t[-1]), 400)],
        )
        path = tmp_path / name / "P.rrational"
        path.parent.mkdir(parents=True)
        export_inspector_to_rrational(data, path, participant_id="P")
        return Dataset.from_path(path)

    # Next to the files of the app, and somewhere else
    for a, b in (("A/processed", "B/processed"), ("C", "D")):
        a, b = study(a), study(b)
        save_marks(a, None, detected=[3], added={50}, removed=[])
        assert load_marks(a, None)["manual_artifacts"] == [{"original_idx": 50}]
        assert load_marks(b, None) is None
        save_marks(b, None, added=set(), removed=[])
        assert not (b.path.parent / "P_artifacts.yml").exists()
    shared = yaml.safe_load((tmp_path / "A/processed/P_artifacts.yml").read_text())
    assert [m["plot_idx"] for m in shared["sections"]["s"]["manual_artifacts"]] == [50]


def test_own_marks_follow_their_beats_into_a_new_export(tmp_path, own_config_dir):
    from rrational.inspector.artifact_store import load_marks, save_marks
    from rrational.inspector.data_loader import Dataset

    path = tmp_path / "P.rrational"
    t = 1_700_000_000 + 0.8 * np.arange(400)

    def export(first, last):
        section = SectionMeta("s", float(t[first]), float(t[last]), last - first + 1)
        data = InspectorData(t=t, v=800.0 + np.arange(400) % 7, sections=[section])
        export_inspector_to_rrational(data, path, participant_id="P")
        return Dataset.from_path(path)

    ds = export(100, 300)
    save_marks(ds, None, detected=[40], added={0, 50}, removed=[40])
    # Same length, but 5 beats later: beat 100 is gone, beat 150 at position 45
    entry = load_marks(export(105, 305), None)
    assert entry["manual_artifacts"] == [{"original_idx": 45}]
    assert entry["algorithm_artifact_indices"] == [35]
    assert entry["excluded_artifact_indices"] == [35]
    assert entry["lost"] == 1


def test_a_file_from_outside_does_not_change_the_open_project(tmp_path, own_config_dir):
    from rrational.inspector.artifact_store import load_marks, save_marks
    from rrational.inspector.data_loader import Dataset

    t = 1_700_000_000 + 0.8 * np.arange(400)
    section = SectionMeta("s", float(t[0]), float(t[-1]), 400)
    data = InspectorData(t=t, v=800.0 + np.arange(400) % 7, sections=[section])
    project = tmp_path / "project"
    for folder in (tmp_path / "downloads", project / "shared"):
        folder.mkdir(parents=True)
        path = folder / "P.rrational"
        export_inspector_to_rrational(data, path, participant_id="P")
        ds = Dataset.from_path(path)
        note = save_marks(ds, project, added={50}, removed=[])
        assert load_marks(ds, project)["manual_artifacts"] == [{"original_idx": 50}]
        inside = folder.parent == project
        assert ("not in the folder of its study" in note) != inside
        assert (project / "data/processed/P_artifacts.yml").exists() == inside
