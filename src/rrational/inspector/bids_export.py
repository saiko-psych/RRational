"""BIDS-Physio export for cardiac RR-interval recordings.

Writes one BIDS Physiological-Recording bundle (TSV.GZ + JSON sidecar)
per ``InspectorData`` so RRational outputs can be deposited directly
on OpenNeuro / DataLad / any BIDS-aware repository without manual
post-processing.

Schema reference: https://bids-specification.readthedocs.io/en/stable/
modality-specific-files/physiological-recordings.html — v1.11.1.

Two output files per export::

    sub-<pid>[_ses-<ses>]_task-<task>_recording-cardiac_physio.tsv.gz
    sub-<pid>[_ses-<ses>]_task-<task>_recording-cardiac_physio.json

The TSV.GZ is a header-less, tab-separated, gzipped matrix with one
sample per row and one column per channel. We export the time of each
beat (``timestamp``, seconds since the first beat) and its RR interval
(``cardiac``, in ms).
The sample interval is variable (RR is event-spaced, not regularly
sampled) so ``SamplingFrequency`` in the JSON sidecar is computed as
``len(rr) / total_duration_s`` — the closest constant-rate
approximation the spec allows. ``StartTime`` is 0, as BIDS counts it from
the start of the recording; the date goes into ``RecordingStart``.

The export is intentionally side-effect free apart from writing the
two files; it does not touch QSettings, the recipe recorder, or the
project YAML.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:  # pragma: no cover - typing only
    from rrational.inspector.data_loader import InspectorData

# Recordings without a device clock count from 0. Times before this (1973)
# are such offsets, not dates.
EARLIEST_DATE = 1e8


# BIDS does not require a hardware sampling frequency for event-spaced
# physio data, but the spec MUST have one — the spec acknowledges this
# limitation explicitly (Section "Physiological recordings"). Using the
# mean beat rate gives a reproducible, non-zero value.
@dataclass
class BIDSExportPaths:
    """Result of :func:`export_bids_physio` — useful for tests + UI."""

    tsv_gz: Path
    json: Path


def _bids_basename(participant_id: str, task: str, session: str | None) -> str:
    """Compose the BIDS file stem (no extension).

    The optional ``ses-`` entity is dropped when ``session`` is empty
    so single-session studies stay flat — matching the BIDS spec's
    "optional entity" rule.
    """
    parts = [f"sub-{participant_id}"]
    if session:
        parts.append(f"ses-{session}")
    parts.extend([f"task-{task}", "recording-cardiac", "physio"])
    return "_".join(parts)


def _recording_start(data: "InspectorData", anonymize: dict | None) -> str | None:
    """Date and time of the first beat (UTC), or None if it is left out."""
    start = float(data.t_start)
    if start < EARLIEST_DATE:  # seconds since the first beat, not a date
        return None
    if anonymize is not None:
        if anonymize.get("daysback") is None:
            return None
        start -= float(anonymize["daysback"]) * 86400.0
    return datetime.fromtimestamp(start, tz=timezone.utc).isoformat()


def _sidecar_for(data: "InspectorData", *, anonymize: dict | None = None) -> dict:
    """Build the BIDS-physio JSON sidecar dict for ``data``.

    Cluster B6 — ``anonymize`` is a dict-shaped option matching
    ``mne_bids.write.write_raw_bids(anonymize={...})``. Recognised key:

    * ``daysback`` (int) — number of days to shift ``RecordingStart`` back.
      Without it the date is left out.

    When ``anonymize`` is set, ``Experimenter`` and ``TaskDescription``
    are dropped so the sidecar contains no free-text PII either.
    Hardware ``Manufacturer`` is kept (not PII per BIDS guidance).
    """
    # Coerce NaN gaps out of the timeline before doing duration math —
    # otherwise t_end - t_start blows up to NaN and SamplingFrequency
    # follows. We use the InspectorData properties which already drop
    # NaN samples.
    duration_s = max(1e-9, float(data.t_end) - float(data.t_start))
    n_samples = int(np.isfinite(data.v).sum())
    mean_rate = n_samples / duration_s

    # ``anonymize is not None`` (not truthiness) — an empty dict is
    # still an explicit "anonymize on, default everything" request and
    # must strip PII even when no daysback override is supplied.
    anonymizing = anonymize is not None

    sidecar = {
        # BIDS REQUIRED fields.
        "SamplingFrequency": round(mean_rate, 6),
        # Relative to the recording this file belongs to, here itself. BIDS does
        # not allow a date here.
        "StartTime": 0.0,
        "Columns": ["timestamp", "cardiac"],
        # BIDS RECOMMENDED + the OPTIONAL but high-utility per-column
        # block. ``LongName`` surfaces in BIDS-aware UI labels; without
        # it, downstream tools fall back to the bare column name.
        "PhysioType": "generic",
        "cardiac": {
            "LongName": "RR interval",
            "Description": (
                "RR interval (ms) stored with this beat, as recorded: without "
                "artifact correction, and including beats in exclusion zones. "
                "One row per beat, so the rows are not evenly spaced; "
                "SamplingFrequency is the mean beat rate."
            ),
            "Units": "ms",
        },
        "timestamp": {
            "LongName": "Beat time",
            "Description": "Time of the beat since the first beat.",
            "Units": "s",
            "Origin": "First beat of the recording",
        },
    }
    start = _recording_start(data, anonymize)
    if start:
        sidecar["RecordingStart"] = start

    if anonymizing:
        # Free-text PII dropped under anonymization. Manufacturer is
        # equipment metadata (not a participant identifier) and stays.
        if data.device:
            sidecar["Manufacturer"] = data.device
        if data.line_freq is not None:
            sidecar["PowerLineFrequency"] = float(data.line_freq)
        return sidecar

    # Optional QW2 metadata. Empty strings / None get dropped so the
    # sidecar stays clean. ``Manufacturer`` is the BIDS-blessed key for
    # hardware provenance; ``Experimenter`` and ``TaskDescription`` are
    # tolerated "additional metadata" — BIDS permits arbitrary extra
    # keys provided the REQUIRED ones above are present.
    if data.experimenter:
        sidecar["Experimenter"] = data.experimenter
    if data.description:
        sidecar["TaskDescription"] = data.description
    if data.device:
        sidecar["Manufacturer"] = data.device
    if data.line_freq is not None:
        sidecar["PowerLineFrequency"] = float(data.line_freq)
    return sidecar


def export_bids_physio(
    data: "InspectorData",
    out_dir: Path,
    *,
    participant_id: str,
    task: str = "rest",
    session: str | None = None,
    anonymize: dict | None = None,
) -> BIDSExportPaths:
    """Write a BIDS-physio TSV.GZ + JSON sidecar for ``data``.

    Parameters
    ----------
    data
        Source recording — typically the active inspector dataset.
    out_dir
        Destination directory. Created (with parents) if missing.
    participant_id
        BIDS ``sub-<pid>`` value. Caller is responsible for stripping
        characters BIDS rejects (only alphanumerics allowed); we do a
        defensive ``isalnum`` check here and raise rather than write
        an invalid bundle.
    task
        BIDS ``task-<task>`` value. Defaults to ``"rest"`` so a quick
        single-condition export Just Works.
    session
        Optional BIDS ``ses-<ses>`` value. Omitted entirely when None
        or empty.
    anonymize
        Optional ``{"daysback": int}`` dict — Cluster B6. When set,
        ``RecordingStart`` in the JSON sidecar is shifted back by the given
        days (left out without ``daysback``) and free-text PII fields (Experimenter / TaskDescription)
        are dropped. Matches the ``mne_bids.write_raw_bids`` shape.

    Returns
    -------
    BIDSExportPaths
        Both paths echoed so the caller can show them in the status bar.
    """
    if not participant_id.isalnum():
        raise ValueError(
            "BIDS participant ids must be alphanumeric (a-z, A-Z, 0-9). "
            f"Got: {participant_id!r}"
        )
    if not task.isalnum():
        raise ValueError(f"BIDS task labels must be alphanumeric. Got: {task!r}")
    # ``session`` flows directly into the file stem — apply the same
    # alphanumeric guard so an attacker-supplied ``"../../../etc/passwd"``
    # cannot escape ``out_dir`` via path traversal.
    if session and not str(session).isalnum():
        raise ValueError(
            "BIDS session labels must be alphanumeric (a-z, A-Z, 0-9). "
            f"Got: {session!r}"
        )

    # Refuse to export a recording with no finite timestamps — _sidecar_for
    # would call ``data.t_start`` (which indexes the first finite element)
    # and raise IndexError on an all-NaN array, leaking a confusing trace
    # to the user. Surface a clear domain error instead.
    if int(np.isfinite(data.t).sum()) == 0:
        raise ValueError(
            "Recording contains no finite timestamps; cannot derive BIDS "
            "StartTime / SamplingFrequency."
        )

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = _bids_basename(participant_id, task, session)
    tsv_path = out_dir / f"{stem}.tsv.gz"
    json_path = out_dir / f"{stem}.json"

    # One row per beat, without a header: the column names are in the sidecar.
    finite = np.isfinite(data.v) & np.isfinite(data.t)
    seconds = data.t[finite] - float(data.t_start)
    rows = "".join(
        f"{t:.3f}\t{rr:.6f}\n" for t, rr in zip(seconds, data.v[finite], strict=True)
    )
    # Neither the file name nor the time of the export belongs in the gzip
    # header (the BIDS validator warns about both).
    with tsv_path.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as f:
            f.write(rows.encode("utf-8"))

    sidecar = {"TaskName": task, **_sidecar_for(data, anonymize=anonymize)}
    json_path.write_text(
        json.dumps(sidecar, indent=2) + "\n",
        encoding="utf-8",
    )
    return BIDSExportPaths(tsv_gz=tsv_path, json=json_path)
