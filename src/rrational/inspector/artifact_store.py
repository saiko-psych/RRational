"""Saved artifact marks of the inspector, shared with the Streamlit app.

Both apps use ``{pid}_artifacts.yml``, whose indices count the beats of the
whole recording. That is also how the inspector counts a raw recording. A
``.rrational`` file, however, holds only sections, so position 1000 in the
inspector is another beat, and its values are corrected already. For these
files

- the inspector's own state (detected, marked, unmarked) goes to
  ``{pid}.inspector_artifacts.yml`` and never replaces the detection that the
  Streamlit app made on the raw data;
- marked beats are passed on to ``{pid}_artifacts.yml`` with their position in
  the recording, if the export says where its sections start (older exports do
  not). They reach the NN data with the next export of the Streamlit app.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np


def _is_export(ds) -> bool:
    return ds.path is not None and Path(ds.path).suffix.lower() == ".rrational"


def _to_view(beats, beat_index: np.ndarray) -> set[int]:
    """Recording beats to positions (several if sections overlap)."""
    return {int(i) for i in np.flatnonzero(np.isin(beat_index, list(beats)))}


def _marks(data, positions, beats) -> list[dict]:
    marks = []
    for i, beat in zip(positions, beats):
        rr = float(data.v[i]) if np.isfinite(data.v[i]) else None
        t = float(data.t[i]) if np.isfinite(data.t[i]) else None
        marks.append(
            {
                "original_idx": int(beat),
                "plot_idx": int(beat),
                "rr_value": rr,
                "timestamp": t,
                "source": "inspector",
            }
        )
    return marks


def save_marks(
    ds, project_path, *, detected=(), method=None, by_type=None, added=(), removed=()
) -> None:
    """Save detected, marked and unmarked beats (positions in ``ds.data``)."""
    from rrational.gui.persistence import (
        save_artifact_corrections,
        sync_external_marks,
    )

    data, pid = ds.data, Path(ds.name).stem
    export = _is_export(ds)
    index = data.beat_index if export else None

    def beats(positions):
        positions = sorted(int(i) for i in positions if 0 <= i < len(data.v))
        return positions if index is None else [int(index[i]) for i in positions]

    added = sorted(int(i) for i in added if 0 <= i < len(data.v))
    marks = _marks(data, added, beats(added))
    save_artifact_corrections(
        participant_id=f"{pid}.inspector" if export else pid,
        manual_artifacts=marks,
        artifact_exclusions=beats(removed),
        algorithm_artifacts=beats(detected),
        algorithm_method=method,
        indices_by_type={k: [] for k in by_type or {}},
        scope={"type": "positions", "length": len(data.v)}
        if export and index is None
        else None,
        section_key="_full",
        project_path=project_path,
    )
    if index is None:
        return
    sections = {}
    for section in data.sections:
        inside = index[
            (data.t >= section.t_start) & (data.t <= section.t_end) & (index >= 0)
        ]
        if len(inside):
            sections[section.name] = (int(inside.min()), int(inside.max()) + 1)
    # Without a project, the files of the Streamlit app lie next to the export
    folder = Path(ds.path).parent
    if project_path is not None or not (
        folder.name == "processed" or (folder / f"{pid}_artifacts.yml").exists()
    ):
        folder = None
    sync_external_marks(
        pid,
        marks,
        source="inspector",
        sections=sections,
        project_path=project_path,
        folder=folder,
    )


def load_marks(ds, project_path) -> dict | None:
    """Saved state for ``ds`` with indices as positions in ``ds.data``."""
    from rrational.gui.persistence import load_artifact_corrections

    data, pid = ds.data, Path(ds.name).stem
    if not _is_export(ds):
        return load_artifact_corrections(
            pid, project_path=project_path, section_key="_full"
        )
    entry = load_artifact_corrections(
        f"{pid}.inspector", project_path=project_path, section_key="_full"
    )
    if entry is None:
        # Up to v0.9.3 the inspector wrote positions into the shared file. Such
        # entries have no scope, no plot_idx and no indices by type.
        entry = load_artifact_corrections(
            pid, project_path=project_path, section_key="_full"
        )
        if (
            entry is None
            or entry.get("scope")
            or any("plot_idx" in m for m in entry.get("manual_artifacts") or [])
            or any((entry.get("indices_by_type") or {}).values())
        ):
            return None
        return entry
    scope = entry.get("scope") or {}
    if scope.get("type") == "positions":
        # Exported again since then: the positions mean other beats now
        return entry if scope.get("length") == len(data.v) else None
    if data.beat_index is None:
        return None
    marked = {m["original_idx"] for m in entry.get("manual_artifacts") or []}
    return {
        **entry,
        "algorithm_artifact_indices": sorted(
            _to_view(entry.get("algorithm_artifact_indices") or [], data.beat_index)
        ),
        "excluded_artifact_indices": sorted(
            _to_view(entry.get("excluded_artifact_indices") or [], data.beat_index)
        ),
        "manual_artifacts": [
            {"original_idx": i} for i in sorted(_to_view(marked, data.beat_index))
        ],
    }
