"""Section edits of one recording: moved edges, renamed, split and deleted.

They are kept next to the exclusion zones, one file per recording::

    {project}/data/processed/{file name}_sections.yml   # when a project is open
    ~/.rrational/inspector/{file name}_sections.yml     # otherwise

``sections.yml`` holds the section *definitions* of the whole study and is not
touched: an edit in the plot is about one recording only.

Times are seconds after the first beat, because recordings without a device
clock are placed at the file's modification time, which changes with a copy.
The file also holds the sections the edits were made on. If the recording has
other sections now, for example after a new export, the edits do not apply.
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

from rrational.gui.persistence import _atomic_yaml_dump
from rrational.inspector import exclusion_persistence as zones
from rrational.inspector.data_loader import InspectorData, SectionMeta

FORMAT_VERSION = "1.0"

# Same sections, apart from rounding.
_TOLERANCE_S = 0.01
# An edge this close to a beat was placed on it.
_SNAP_S = 0.001

_log = logging.getLogger(__name__)


def count_beats(data: InspectorData, t_start: float, t_end: float) -> int:
    """Number of beats between two times, both included."""
    inside = (data.t >= t_start) & (data.t <= t_end) & np.isfinite(data.v)
    return int(np.count_nonzero(inside))


def _path(name: str, project_path: Path | None) -> Path:
    # The full file name: ``a.csv`` and its export ``a.rrational`` differ.
    safe = zones._safe_participant_id(name)
    return zones._resolve_dir(project_path) / f"{safe}_sections.yml"


def _to_dicts(sections: list[SectionMeta], t0: float) -> list[dict]:
    return [
        {
            "name": str(s.name),
            "start_s": round(float(s.t_start) - t0, 6),
            "end_s": round(float(s.t_end) - t0, 6),
        }
        for s in sections
    ]


def _same(a: list[dict], b: list[dict]) -> bool:
    return len(a) == len(b) and all(
        x["name"] == y["name"]
        and abs(x["start_s"] - y["start_s"]) <= _TOLERANCE_S
        and abs(x["end_s"] - y["end_s"]) <= _TOLERANCE_S
        for x, y in zip(a, b)
    )


def save_section_edits(
    name: str,
    data: InspectorData,
    file_sections: list[SectionMeta],
    project_path: Path | None = None,
) -> bool:
    """Store ``data.sections``. Returns False if nothing differs from the file."""
    path = _path(name, project_path)
    t0 = data.t_start
    original = _to_dicts(file_sections, t0)
    current = _to_dicts(data.sections, t0)
    if original == current:
        path.unlink(missing_ok=True)
        return False
    payload = {
        "format_version": FORMAT_VERSION,
        "recording": str(name),
        "file_sections": original,
        "sections": current,
        "last_modified": datetime.now().isoformat(),
    }
    _atomic_yaml_dump(path, payload)
    return True


def load_section_edits(
    name: str, data: InspectorData, project_path: Path | None = None
) -> tuple[list[SectionMeta] | None, str]:
    """Return the edited sections (None if there are none) and a message.

    The message is empty unless saved edits exist that cannot be used.
    """
    path = _path(name, project_path)
    if not path.exists() or not np.isfinite(data.t).any():
        return None, ""
    t0 = data.t_start
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not _same(raw["file_sections"], _to_dicts(data.sections, t0)):
            return None, (
                f"Section edits for {name} not used: the file has other sections now"
            )
        edited = [
            SectionMeta(
                name=str(entry["name"]),
                t_start=_on_beat(data, t0 + float(entry["start_s"])),
                t_end=_on_beat(data, t0 + float(entry["end_s"])),
                beat_count=0,
            )
            for entry in raw["sections"]
        ]
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as exc:
        _log.warning("Cannot read section edits %s: %s", path, exc)
        return None, f"Section edits for {name} could not be read ({path.name})"
    for section in edited:
        section.beat_count = count_beats(data, section.t_start, section.t_end)
    return edited, ""


def _on_beat(data: InspectorData, t: float) -> float:
    """Undo rounding, which could leave the beat at the edge outside."""
    beats = data.t[np.isfinite(data.v)]
    if len(beats):
        nearest = float(beats[np.argmin(np.abs(beats - t))])
        if abs(nearest - t) <= _SNAP_S:
            return nearest
    return t
