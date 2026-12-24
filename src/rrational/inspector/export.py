"""Inspector → .rrational v2 export.

Builds a :class:`RRationalExportV2` from the inspector's in-memory
state and hands it to :func:`save_rrational_v2` from
``gui.rrational_export``. Keeps the inspector free of YAML-writing
details — the format already has a single source of truth in the GUI
backend.

What gets mapped:

- Each :class:`SectionMeta` becomes one entry in
  ``RRationalExportV2.sections`` with definition + validation built
  from start/end timestamps.
- NN intervals per section are pulled from the slice of ``data.t``
  inside the section's time range. If a :class:`PreprocessingResult`
  is provided, corrected values + per-beat ``was_corrected`` flags
  come from there; otherwise the raw RR values are used as-is and
  every flag is ``False``.
- Artifact detection metadata (method, count, by_type, rate) is
  mapped section-by-section by intersecting the global artifact
  indices with the section's beat range.
- Quality is computed from the per-section artifact rate using the
  same Quigley 2024 thresholds as the GUI export path.
- Audit trail: a single entry stamped with the export timestamp.

What stays empty (the inspector doesn't surface these yet):

- recording gaps, manual artifacts.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np

from rrational.gui.rrational_export import (
    AnalysisSegmentV2,
    ArtifactDetectionV2,
    AuditEntryV2,
    EventChoiceV2,
    ExclusionZoneV2,
    FinalArtifactsV2,
    ManualArtifactsV2,
    MetadataV2,
    NNCorrectionV2,
    NNIntervalsDataV2,
    QualityV2,
    RRationalExportV2,
    SectionDefinitionV2,
    SectionExportV2,
    SectionValidationV2,
    _covered_seconds,
    calculate_analysis_segments,
    drop_excluded_rows,
    get_quality_grade,
    get_quigley_recommendation,
    save_rrational_v2,
)

if TYPE_CHECKING:
    from pathlib import Path

    from rrational.inspector.data_loader import InspectorData
    from rrational.inspector.preprocessing import PreprocessingResult


def _epoch_to_iso(t: float) -> str:
    # Round 32 — tz-aware UTC so the exported ISO string is unambiguous and
    # DST-stable. A naive datetime.fromtimestamp(t) uses local wall-clock and
    # writes no tzinfo, so an export crossing a DST boundary from the
    # recording is off by an hour with no marker to detect or recover it.
    from datetime import timezone

    return datetime.fromtimestamp(t, tz=timezone.utc).isoformat()


def _slice_section_indices(
    data: "InspectorData", t_start: float, t_end: float
) -> tuple[int, int]:
    """Return (start_idx, end_idx_exclusive) for beats inside [t_start, t_end]."""
    in_section = (data.t >= t_start) & (data.t <= t_end)
    if not in_section.any():
        return 0, 0
    idxs = np.where(in_section)[0]
    return int(idxs[0]), int(idxs[-1]) + 1


def _recording_beat(data: "InspectorData", i: int) -> int:
    """Beat of the original recording at position ``i``, -1 if unknown."""
    return i if data.beat_index is None else int(data.beat_index[i])


def _zone_beats(data: "InspectorData", zone) -> tuple[int, int]:
    """First and last recording beat inside a zone, (-1, -1) if unknown."""
    inside = np.flatnonzero(
        np.isfinite(data.v) & (data.t >= zone.start_t) & (data.t <= zone.end_t)
    )
    beats = [_recording_beat(data, int(i)) for i in inside]
    # Beats that were left out before this file was opened
    for z in data.applied_zones:
        if z.start_t >= zone.start_t and z.end_t <= zone.end_t and z.end_beat_idx:
            beats += [z.start_beat_idx, z.end_beat_idx]
    beats = [b for b in beats if b >= 0]
    return (min(beats), max(beats)) if beats else (-1, -1)


def _build_section_export(
    data: "InspectorData",
    section,
    *,
    preprocessing: "PreprocessingResult | None",
    timestamp: str,
    manual_added: set | None = None,
    manual_removed: set | None = None,
    exclusions=(),
) -> SectionExportV2:
    """Build one SectionExportV2 from a SectionMeta + the dataset.

    Round 32 (PP2) — ``manual_added`` / ``manual_removed`` are the user's
    per-beat artifact edits (full-recording indices). The exported artifact
    set is ``(algorithm ∪ manual_added) − manual_removed`` so manual marks
    are no longer silently dropped from the .rrational file.

    Beats inside ``exclusions`` (``ExclusionZone`` objects) are left out, like
    in the Analysis tab and in exports of the Streamlit app.
    """
    manual_added = manual_added or set()
    manual_removed = manual_removed or set()
    start_idx, end_idx = _slice_section_indices(data, section.t_start, section.t_end)
    beat_count = end_idx - start_idx

    # Build raw NN data: [[ms_from_section_start, nn_ms, was_corrected], ...]
    rr_slice = data.v[start_idx:end_idx]
    t_slice = data.t[start_idx:end_idx]
    if beat_count > 0:
        t0 = t_slice[0]
        ts_from_start_ms = ((t_slice - t0) * 1000).astype(int).tolist()
        # If preprocessing is present, swap in corrected values where available
        # and mark them.
        if preprocessing is not None or manual_added:
            from rrational.inspector.preprocessing import correct_beats

            # Correct the final artifact set, so the user's marks count too.
            # ``corrected_v`` holds the detection's own correction only.
            detected = preprocessing.indices if preprocessing is not None else ()
            final_idxs = (
                {int(i) for i in detected} | {int(i) for i in manual_added}
            ) - {int(i) for i in manual_removed}
            corrected_slice = correct_beats(data.v, final_idxs, data.t)[
                start_idx:end_idx
            ]
            # was_corrected per beat: True where the corrected value differs
            # from the raw value
            was_corrected_arr = ~np.isclose(rr_slice, corrected_slice, equal_nan=True)
            nn_data = [
                [
                    int(ts),
                    float(corrected_slice[i]),
                    bool(was_corrected_arr[i]),
                ]
                for i, ts in enumerate(ts_from_start_ms)
            ]
            corrections_list = [
                {
                    "nn_idx": int(i),
                    "original_rr_ms": float(rr_slice[i]),
                    "corrected_nn_ms": float(corrected_slice[i]),
                }
                for i in range(len(rr_slice))
                if was_corrected_arr[i]
            ]
        else:
            nn_data = [
                [int(ts), float(rr_slice[i]), False]
                for i, ts in enumerate(ts_from_start_ms)
            ]
            corrections_list = []
    else:
        nn_data = []
        corrections_list = []

    # Leave out excluded beats (after the correction, so that their neighbours
    # were corrected with the real values)
    # The zones of the opened file still count, its beats are gone already.
    known = {(round(z.start_t, 3), round(z.end_t, 3)) for z in exclusions}
    earlier = [
        z
        for z in data.applied_zones
        if (round(z.start_t, 3), round(z.end_t, 3)) not in known
    ]
    zones = [
        z
        for z in [*exclusions, *earlier]
        if z.start_t < section.t_end and z.end_t > section.t_start
    ]
    excluded = np.zeros(beat_count, dtype=bool)
    for z in zones:
        excluded |= (t_slice >= z.start_t) & (t_slice <= z.end_t)
    if excluded.any():
        nn_data, corrections_list = drop_excluded_rows(
            nn_data, corrections_list, excluded.tolist()
        )
    usable_beats = len(nn_data)

    # Artifact detection — restrict to this section's beat range
    artifact_detection = None
    final_artifacts = FinalArtifactsV2()
    nn_correction = NNCorrectionV2()

    if preprocessing is not None or manual_added:
        # Cast each index to plain Python int — preprocessing.indices is
        # a numpy.int64 array and yaml.dump emits Python-object tags for
        # numpy scalars that yaml.safe_load then refuses on read-back.
        # Round 32 (PP2) — fold in the user's manual edits: add manually
        # marked beats, drop manually un-marked algorithm beats.
        detected = preprocessing.indices if preprocessing is not None else ()
        effective_idxs = (
            {int(i) for i in detected} | {int(i) for i in manual_added}
        ) - {int(i) for i in manual_removed}
        section_artifact_idxs = sorted(
            int(i - start_idx)
            for i in effective_idxs
            if start_idx <= i < end_idx and not excluded[i - start_idx]
        )
        section_rate = float(
            len(section_artifact_idxs) / usable_beats if usable_beats > 0 else 0.0
        )
        # PreprocessingResult.by_type is aggregate (str → total count),
        # not per-index. We can't truthfully attribute counts to a
        # specific section, so we leave the per-section breakdown
        # empty; the global count is preserved via detected_count.
        section_by_type: dict[str, int] = {}
        if preprocessing is not None:
            artifact_detection = ArtifactDetectionV2(
                method="lipponen2019",  # NK2 Kubios = Lipponen & Tarvainen 2019
                threshold_pct=None,
                run_at=timestamp,
                detected_count=len(section_artifact_idxs),
                by_type=section_by_type,
                artifact_rate_detected=section_rate,
            )
        final_artifacts = FinalArtifactsV2(
            indices=section_artifact_idxs,
            count=len(section_artifact_idxs),
            rate=section_rate,
        )
        if corrections_list:
            nn_correction = NNCorrectionV2(
                method="kubios" if preprocessing is not None else "manual",
                corrected_at=timestamp,
                intervals_corrected=len(corrections_list),
            )

    # Quality
    artifact_rate = final_artifacts.rate
    duration_s = float(section.t_end - section.t_start)
    start_iso, end_iso = _epoch_to_iso(section.t_start), _epoch_to_iso(section.t_end)
    zone_exports = [
        ExclusionZoneV2(
            id=f"excl_{n + 1}",
            start_timestamp=_epoch_to_iso(z.start_t),
            end_timestamp=_epoch_to_iso(z.end_t),
            start_beat_idx=first,
            end_beat_idx=last,
            reason=z.reason,
        )
        for n, z in enumerate(zones)
        for first, last in [_zone_beats(data, z)]
    ]
    usable_s = duration_s - _covered_seconds(
        [(z.start_timestamp, z.end_timestamp) for z in zone_exports], start_iso, end_iso
    )
    # Detection leaves out short pieces between two gaps
    from rrational.inspector.preprocessing import unchecked_beats

    unchecked = np.isin(np.arange(start_idx, end_idx), unchecked_beats(data.v, data.t))
    detected_here = preprocessing is not None and bool((~unchecked & ~excluded).any())
    quality = QualityV2(
        # Without any detection the artifact rate is unknown, not zero
        grade=get_quality_grade(artifact_rate)
        if detected_here or manual_added
        else "unknown",
        recommendation=get_quigley_recommendation(artifact_rate, usable_beats),
        usable_beats=usable_beats,
        usable_duration_s=usable_s,
        meets_time_domain_min=usable_beats >= 100,
        meets_freq_domain_min=usable_beats >= 300 and usable_s >= 120,
    )

    analysis_segments: list[AnalysisSegmentV2] = []
    if beat_count > 0:
        analysis_segments = calculate_analysis_segments(
            datetime.fromisoformat(start_iso),
            datetime.fromisoformat(end_iso),
            zone_exports,
            [],
            section.name,
        )
        kept_t = t_slice[~excluded]
        position = 0
        data_segments = [g for g in analysis_segments if g.type == "data"]
        for seg in data_segments:
            seg.nn_start_idx = position
            seg_end = datetime.fromisoformat(seg.end_timestamp).timestamp()
            if seg is data_segments[-1]:
                position = usable_beats
            else:
                position = int(np.searchsorted(kept_t, seg_end, side="right"))
            seg.nn_count = position - seg.nn_start_idx
            seg.nn_end_idx = position - 1

    return SectionExportV2(
        definition=SectionDefinitionV2(
            start_event=f"{section.name}_start",
            end_event=f"{section.name}_end",
            label=section.name,
        ),
        validation=SectionValidationV2(
            validated_at=timestamp,
            start_event=EventChoiceV2(
                label=f"{section.name}_start",
                timestamp=_epoch_to_iso(section.t_start),
                beat_idx=_recording_beat(data, start_idx),
            ),
            end_event=EventChoiceV2(
                label=f"{section.name}_end",
                timestamp=_epoch_to_iso(section.t_end),
                beat_idx=_recording_beat(data, max(0, end_idx - 1)),
            ),
            total_duration_s=duration_s,
            total_beat_count=beat_count,
        ),
        exclusion_zones=zone_exports,
        gaps=[],
        artifact_detection=artifact_detection,
        manual_artifacts=ManualArtifactsV2(),
        final_artifacts=final_artifacts,
        quality=quality,
        nn_correction=nn_correction,
        analysis_segments=analysis_segments,
        nn_intervals=NNIntervalsDataV2(data=nn_data, corrections=corrections_list),
    )


def build_v2_export(
    data: "InspectorData",
    *,
    participant_id: str,
    preprocessing: "PreprocessingResult | None" = None,
    source_path: "Path | None" = None,
    source_app: str = "RRational",
    manual_added: set | None = None,
    manual_removed: set | None = None,
    exclusions=(),
) -> RRationalExportV2:
    """Build a complete :class:`RRationalExportV2` from inspector state.

    Pure function — does not touch disk. The caller hands the result
    to :func:`save_rrational_v2` (or persists differently if desired).

    Round 32 (PP2) — ``manual_added`` / ``manual_removed`` carry the user's
    per-beat artifact edits so the exported artifact set reflects them.
    """
    timestamp = datetime.now().isoformat()

    sections: dict[str, SectionExportV2] = {}
    for section in data.sections:
        sections[section.name] = _build_section_export(
            data,
            section,
            preprocessing=preprocessing,
            timestamp=timestamp,
            manual_added=manual_added,
            manual_removed=manual_removed,
            exclusions=exclusions,
        )

    source_files: list[dict] = []
    if source_path is not None:
        source_files.append({"path": str(source_path), "type": "raw"})

    metadata = MetadataV2(
        participant_id=participant_id,
        created_at=timestamp,
        last_modified=timestamp,
        source_app=source_app,
        source_files=source_files,
        recording_info={
            "start": _epoch_to_iso(float(data.t[0])) if len(data.t) else "",
            "end": _epoch_to_iso(float(data.t[-1])) if len(data.t) else "",
            "total_beats": int(len(data.t)),
            "total_duration_s": float(data.t[-1] - data.t[0])
            if len(data.t) >= 2
            else 0.0,
        },
        software_versions={"rrational_inspector": "phase-6"},
    )

    audit_trail = [
        AuditEntryV2(
            step=1,
            action="exported_from_inspector",
            timestamp=timestamp,
            details=(
                f"Exported {len(sections)} section(s) from the PyQt inspector"
                + (
                    " with artifact-correction applied"
                    if preprocessing is not None
                    else " with manually marked artifacts corrected"
                    if manual_added
                    else " (raw RR, no artifact detection)"
                )
            ),
        )
    ]

    return RRationalExportV2(
        metadata=metadata,
        sections=sections,
        exclusion_zones_summary=[],
        recording_gaps=[],
        audit_trail=audit_trail,
    )


def export_inspector_to_rrational(
    data: "InspectorData",
    out_path: "Path",
    *,
    participant_id: str,
    preprocessing: "PreprocessingResult | None" = None,
    source_path: "Path | None" = None,
    manual_added: set | None = None,
    manual_removed: set | None = None,
    exclusions=(),
) -> RRationalExportV2:
    """Build + save in one call. Returns the export object for inspection.

    Round 32 (PP2) — pass ``manual_added`` / ``manual_removed`` (the plot's
    manual artifact edits) so they land in the exported artifact set.
    """
    export = build_v2_export(
        data,
        participant_id=participant_id,
        preprocessing=preprocessing,
        source_path=source_path,
        manual_added=manual_added,
        manual_removed=manual_removed,
        exclusions=exclusions,
    )
    save_rrational_v2(export, out_path)
    return export
