"""Saved artifact marks of the inspector, shared with the Streamlit app.

A raw recording has the same beats in both apps, and both use
``{pid}_artifacts.yml``. A ``.rrational`` file holds only sections, so position
1000 in the inspector is another beat, and its values are corrected already.
For these files

- marks are read from and written to the app's file at their beat of the
  recording. Only marks that the user sets or removes are changed there. They
  reach the NN data with the next export of the Streamlit app;
- everything else (artifacts detected in the corrected data, marks that the
  app's file cannot take) stays in ``{pid}.inspector.yml``.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

# Lists of positions in the state file. The recording beats are stored as well.
_POSITIONS = ("detected", "removed", "marks")


def _is_export(ds) -> bool:
    return ds.path is not None and Path(ds.path).suffix.lower() == ".rrational"


def _app_folder(ds, project_path) -> Path | None:
    """Folder with the app's files for this recording, None if not known.

    The files next to the export come first: another project, or another study
    with the same participant IDs, can be open.
    """
    from rrational.gui.persistence import get_processed_dir

    folder = Path(ds.path).parent
    pid = Path(ds.name).stem
    if folder.name == "processed" or (folder / f"{pid}_artifacts.yml").exists():
        return folder
    if project_path and folder.resolve().is_relative_to(Path(project_path).resolve()):
        return get_processed_dir(project_path=project_path)
    return None


def _state_file(ds, project_path) -> tuple[Path, str]:
    """File with the inspector's own state, and how it names the export."""
    from rrational.gui.persistence import get_processed_dir

    folder = _app_folder(ds, project_path)
    name = f"{Path(ds.name).stem}.inspector.yml"
    if folder is None:
        # Shared by all studies, so the ID alone does not identify the export
        return get_processed_dir() / name, str(Path(ds.path).resolve())
    return folder / name, Path(ds.path).name


def _fingerprint(data) -> str:
    return hashlib.sha1(data.t.tobytes() + data.v.tobytes()).hexdigest()


def _load_state(ds, project_path) -> dict:
    """The inspector's own state, with positions in ``ds.data``.

    If the file was exported again with other data, the beats are looked up by
    their number in the recording. ``lost`` counts marks that are not found.
    """
    path, export = _state_file(ds, project_path)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        state = yaml.safe_load(f) or {}
    if state.get("export") != export:
        return {}
    if state.get("data") != _fingerprint(ds.data):
        index = ds.data.beat_index
        for key in _POSITIONS:
            beats = [b for b in state.get(f"{key}_beats") or [] if b >= 0]
            found = np.flatnonzero(np.isin(index, beats)).tolist()
            if key == "marks":
                kept = len(set(index[found].tolist()))
                state["lost"] = len(state.get(key) or []) - kept
            state[key] = found
    return state


def _shared_positions(ds, project_path) -> set[int]:
    """Positions of the marks in the app's file (several if sections overlap)."""

    folder, index = _app_folder(ds, project_path), ds.data.beat_index
    if folder is None or index is None:
        return set()
    file = folder / f"{Path(ds.name).stem}_artifacts.yml"
    if not file.exists():
        return set()
    with open(file, "r", encoding="utf-8") as f:
        records = (yaml.safe_load(f) or {}).get("sections") or {}
    beats = {
        m["original_idx"]
        for record in records.values()
        for m in record.get("manual_artifacts") or []
        if "plot_idx" in m and m.get("original_idx", -1) >= 0
    }
    return {int(i) for i in np.flatnonzero(np.isin(index, list(beats)))}


def _marks(data, positions, beats) -> list[dict]:
    return [
        {
            "original_idx": int(beat),
            "plot_idx": int(beat),
            "rr_value": float(data.v[i]) if np.isfinite(data.v[i]) else None,
            "timestamp": float(data.t[i]) if np.isfinite(data.t[i]) else None,
            "source": "inspector",
        }
        for i, beat in zip(positions, beats)
    ]


def save_marks(
    ds,
    project_path,
    *,
    detected=(),
    method=None,
    by_type=None,
    added=None,
    removed=None,
) -> str:
    """Save detected, marked and unmarked beats (positions in ``ds.data``).

    ``added`` and ``removed`` keep their saved values if they are None. Returns
    a message if marks cannot be passed on to the Streamlit app, else "".
    """
    from rrational.gui.persistence import save_artifact_corrections, update_marks

    data, pid = ds.data, Path(ds.name).stem

    def valid(positions):
        return sorted(int(i) for i in positions if 0 <= i < len(data.v))

    if not _is_export(ds):
        if added is None or removed is None:
            saved = load_marks(ds, project_path) or {}
            if added is None:
                added = [m["original_idx"] for m in saved.get("manual_artifacts") or []]
            if removed is None:
                removed = saved.get("excluded_artifact_indices") or []
        save_artifact_corrections(
            participant_id=pid,
            manual_artifacts=_marks(data, valid(added), valid(added)),
            artifact_exclusions=valid(removed),
            algorithm_artifacts=valid(detected),
            algorithm_method=method,
            indices_by_type={k: [] for k in by_type or {}},
            scope=None,
            section_key="_full",
            project_path=project_path,
            marks_changed=True,
        )
        return ""

    state = _load_state(ds, project_path)
    if removed is not None:
        state["removed"] = valid(removed)
    message = ""
    if added is not None:
        added = set(valid(added))
        index, folder = data.beat_index, _app_folder(ds, project_path)
        own = added - ds.shared_marks
        if folder is not None and index is not None:
            new = sorted(i for i in own if index[i] >= 0)
            gone = {int(index[i]) for i in ds.shared_marks - added}
            if new or gone:
                sections = {}
                # The app knows the sections of the file, not the edited ones.
                for section in ds.file_sections or data.sections:
                    beats = index[
                        (data.t >= section.t_start)
                        & (data.t <= section.t_end)
                        & (index >= 0)
                    ]
                    if len(beats):
                        sections[section.name] = (
                            int(beats.min()),
                            int(beats.max()) + 1,
                        )
                missing = update_marks(
                    folder, pid, _marks(data, new, index[new]), gone, sections
                )
                own -= {i for i in new if index[i] not in missing}
        ds.shared_marks = added - own
        state["marks"] = sorted(own)
        if own:
            message = f"{len(own)} mark(s) stay in the inspector. " + (
                "This file is not in the folder of its study"
                if folder is None
                else "For the Streamlit app, run the detection there again, save, "
                "and export this file anew"
            )

    path, export = _state_file(ds, project_path)
    state.update(
        export=export,
        data=_fingerprint(data),
        detected=valid(detected),
        method=method,
        saved_at=datetime.now().isoformat(),
    )
    state.pop("lost", None)
    for key in _POSITIONS:
        state[f"{key}_beats"] = data.beat_index[state.get(key) or []].tolist()
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(state, f, sort_keys=False)
    return message


def load_marks(ds, project_path) -> dict | None:
    """Saved state for ``ds`` with indices as positions in ``ds.data``.

    The marks under ``shared`` are stored in the app's file. ``lost`` is the
    number of marks whose beats are not in the file any more.
    """
    from rrational.gui.persistence import load_artifact_corrections

    pid = Path(ds.name).stem
    if not _is_export(ds):
        return load_artifact_corrections(
            pid, project_path=project_path, section_key="_full"
        )
    state = _load_state(ds, project_path)
    shared = _shared_positions(ds, project_path)
    if state or shared:
        marks = shared | set(state.get("marks") or [])
        return {
            "algorithm_artifact_indices": state.get("detected") or [],
            "algorithm_method": state.get("method"),
            "excluded_artifact_indices": state.get("removed") or [],
            "manual_artifacts": [{"original_idx": i} for i in sorted(marks)],
            "shared": shared,
            "lost": state.get("lost", 0),
        }
    if ds.data.beat_index is not None and (ds.data.beat_index >= 0).any():
        return None
    # Up to v0.9.3 the inspector wrote positions into the app's file. Such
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
