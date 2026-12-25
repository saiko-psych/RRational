"""Load .rrational v2 files into the inspector's continuous-timeline format.

The inspector renders the WHOLE recording in a single plot with
section bands as overlays, so we need:

- one ``(t, v)`` array spanning every section, with NaN gaps where
  sections don't touch (PyQtGraph's ``connect="finite"`` breaks the
  line at NaN values)
- per-section metadata (name, t_start, t_end, beat count) for sidebar
  and ``SectionRegion`` overlays
- a deduplicated event list (label + timestamp) for ``EventMarker``
  overlays — events come from each section's ``start_event`` /
  ``end_event``, and the same boundary often appears twice (e.g.
  ``end_event`` of "rest_pre" == ``start_event`` of "first_measurement")
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

# Sentinel inserted between sections that aren't contiguous in time —
# tells PyQtGraph's PlotDataItem (with connect="finite") to break the
# line rather than draw a straight segment across the gap.
_GAP_VALUE = np.nan


@dataclass
class SectionMeta:
    """Metadata for one section, used by sidebar and SectionRegion overlay."""

    name: str
    t_start: float  # seconds since epoch
    t_end: float
    beat_count: int


@dataclass
class EventMeta:
    """One named event on the timeline (start or end of a section)."""

    label: str
    t: float  # seconds since epoch


@dataclass
class InspectorData:
    """Everything the inspector needs from one .rrational file.

    ``t`` and ``v`` together form the full concatenated timeline:
    seconds-since-epoch on x, RR-ms on y, with NaN gaps where sections
    don't abut. ``t`` is monotonically non-decreasing (NaN-aware).

    The optional ``experimenter`` / ``description`` / ``line_freq``
    fields mirror the BIDS-physio sidecar so a future BIDS export can
    populate the JSON without re-prompting the user. ``device`` is a
    free-text marker (e.g. "Polar H10", "Empatica E4") that downstream
    reports can surface in a methods section.
    """

    t: np.ndarray  # shape (N,), float64 — seconds since epoch
    v: np.ndarray  # shape (N,), float64 — RR ms, NaN at gaps
    sections: list[SectionMeta] = field(default_factory=list)
    events: list[EventMeta] = field(default_factory=list)

    # For each sample the beat of the original recording, -1 at gap markers and
    # where a .rrational file does not say it. None for raw recordings, whose
    # samples are the beats.
    beat_index: np.ndarray | None = None

    # Exclusion zones that a .rrational file was exported with. Their beats are
    # not in the data any more.
    applied_zones: list = field(default_factory=list)

    # BIDS-prep metadata (all optional — older .rrational v2 files
    # without these fields load fine).
    experimenter: str = ""
    description: str = ""
    device: str = ""
    line_freq: float | None = None  # Hz — None when irrelevant (no AC mains)

    def __post_init__(self) -> None:
        # Round 24 — radical E2E surfaced a class of bugs where a caller
        # built InspectorData with t.shape != v.shape (e.g. one-beat test
        # fixtures). The mismatch slipped through add_dataset() and then
        # crashed pyqtgraph deep inside the render path with the cryptic
        # ``"X and Y arrays must be the same shape--got (2,) and (1,)"``.
        # Fail fast at construction so the wrong layer owns the error.
        t = np.asarray(self.t)
        v = np.asarray(self.v)
        if t.ndim != 1 or v.ndim != 1:
            raise ValueError(
                f"InspectorData.t and v must be 1-D arrays; got shapes "
                f"{t.shape} and {v.shape}."
            )
        if t.shape != v.shape:
            raise ValueError(
                f"InspectorData.t and v must have the same length; got "
                f"len(t)={t.shape[0]} and len(v)={v.shape[0]}."
            )

    @property
    def t_start(self) -> float:
        """Timestamp of first non-gap sample.

        Raises ValueError on an empty / all-gap dataset rather than an
        opaque IndexError (Round 31 — load_inspector_data / load_raw_rr can
        return an empty InspectorData for an empty file, and callers that
        read t_start before checking the beat count would otherwise crash
        inside numpy indexing).
        """
        finite = np.isfinite(self.t)
        if not np.any(finite):
            raise ValueError("InspectorData has no finite samples (empty dataset)")
        return float(self.t[finite][0])

    @property
    def t_end(self) -> float:
        """Timestamp of last non-gap sample. See :meth:`t_start` for the empty-case contract."""
        finite = np.isfinite(self.t)
        if not np.any(finite):
            raise ValueError("InspectorData has no finite samples (empty dataset)")
        return float(self.t[finite][-1])

    # ------------------------------------------------------------------
    # Cluster B10 — MNE-style ``to_data_frame`` + ``describe``.
    #
    # Mirrors ``mne.io.Raw.to_data_frame()`` and the ``RRSeries``
    # describe pattern: surface the timeline as a pandas frame keyed
    # by timestamp so users can pipe into seaborn / statsmodels
    # without re-implementing the NaN-gap handling.
    # ------------------------------------------------------------------
    def to_data_frame(self):
        """Return a ``(time, rr_ms, section)`` DataFrame of the timeline.

        ``time`` carries the wall-clock seconds-since-epoch (matching
        ``self.t``), ``rr_ms`` carries the RR interval, and ``section``
        labels each row with the SectionMeta name covering that
        timestamp (or empty string for inter-section gaps). NaN gaps
        are preserved so groupby aggregates honour MNE-style
        "ignore between-section gaps" semantics.

        Pandas is imported lazily — the inspector's core analysis path
        does not require pandas, and we keep imports symmetric with
        the rest of the data_loader module.
        """
        import pandas as pd

        section_label = np.full(self.t.shape, "", dtype=object)
        for sec in self.sections:
            mask = (self.t >= sec.t_start) & (self.t <= sec.t_end)
            section_label[mask] = sec.name

        return pd.DataFrame(
            {
                "time": self.t,
                "rr_ms": self.v,
                "section": section_label,
            }
        )

    def describe(self):
        """Return a per-section summary DataFrame (count / mean / std / min / max).

        Counts ignore NaN gaps. Sections with zero finite samples drop
        from the result so the table only reports useful rows. When
        ``sections`` is empty, returns a single-row "all" summary so
        callers can rely on a non-empty frame.
        """
        import pandas as pd

        rows = []
        if self.sections:
            for sec in self.sections:
                mask = (
                    (self.t >= sec.t_start)
                    & (self.t <= sec.t_end)
                    & np.isfinite(self.v)
                )
                values = self.v[mask]
                if values.size == 0:
                    continue
                rows.append(
                    {
                        "section": sec.name,
                        "count": int(values.size),
                        "mean": float(values.mean()),
                        "std": float(values.std(ddof=1)) if values.size > 1 else 0.0,
                        "min": float(values.min()),
                        "max": float(values.max()),
                    }
                )
        if not rows:
            # No sections → whole-recording summary so the call still
            # produces a usable frame (mirrors RRSeries.describe()).
            finite = self.v[np.isfinite(self.v)]
            if finite.size > 0:
                rows.append(
                    {
                        "section": "all",
                        "count": int(finite.size),
                        "mean": float(finite.mean()),
                        "std": (float(finite.std(ddof=1)) if finite.size > 1 else 0.0),
                        "min": float(finite.min()),
                        "max": float(finite.max()),
                    }
                )
        return pd.DataFrame(rows)


def is_event_file(path: Path) -> bool:
    """Whether this is the event list that belongs to an RR recording."""
    name = path.name.lower()
    return path.suffix.lower() != ".rrational" and (
        "_events" in name or name.endswith("events.csv")
    )


@dataclass
class Dataset:
    """One loaded .rrational file: its parsed data + the path it came from.

    MainWindow holds a ``list[Dataset]`` so the user can open multiple
    files in parallel (mnelab-style). ``path`` is None for synthetic
    datasets injected by tests; ``name`` is what shows up in the
    sidebar tree.
    """

    name: str
    data: InspectorData
    path: Path | None = None
    # Round 32 (PP1) — artifact-corrected RR series (ms), same length + gap
    # layout as ``data.v`` (NaN in the same positions). Populated by the
    # preprocessing panel when a correction is computed, and by the loader
    # when a persisted correction exists. Analysis reads it instead of the
    # raw ``data.v`` when ``use_corrected`` is True, so Compute matches what
    # the plot shows and what the .rrational export writes.
    corrected_v: "np.ndarray | None" = None
    use_corrected: bool = False
    # Marked positions that are stored in the artifact file of the Streamlit app
    # (see artifact_store); only for .rrational files.
    shared_marks: set = field(default_factory=set)
    # The sections as they are in the file. ``data.sections`` holds the edited
    # ones, see section_persistence.
    file_sections: list[SectionMeta] = field(default_factory=list)
    sections_edited: bool = False
    # Why saved section edits are not in use, shown in the panel.
    section_note: str = ""

    @classmethod
    def from_path(cls, path: Path) -> "Dataset":
        """Auto-detect the file format and wrap it in a Dataset.

        Routes to:
        - ``load_inspector_data`` for ``.rrational`` v2 exports
        - ``load_raw_rr`` for raw RR formats (Polar / Empatica / Kubios /
          Elite HRV / plain text), auto-detected via
          ``io.generic_rr.detect_format``

        Round 22 — HRV Logger ships RR + Events as separate companion
        CSVs (``*_RRIntervals.csv`` plus ``*_Events_*.csv``); the events
        file has a single ``timestamp`` column and the loader was happy
        to interpret those POSIX-ms values as 1.7e12 RR intervals,
        producing a phantom 'dataset' with thousands of junk beats and
        an unreadable plot. Reject companion files early with a hint
        pointing at the RR file.
        """
        if is_event_file(path):
            raise ValueError(
                f"'{path.name}' looks like an event-marker companion file "
                "(timestamps only, no RR column). Open the matching "
                "*_RRIntervals.csv / *_RR_*.csv recording instead - the "
                "events will be picked up automatically as section + event "
                "markers when the recording is loaded."
            )
        if path.suffix.lower() == ".rrational":
            data = load_inspector_data(path)
        else:
            data = load_raw_rr(path)
        return cls(name=path.name, data=data, path=path)


def _recording_beats(section) -> np.ndarray:
    """Recording beat of each NN row of an exported section, -1 if unknown."""
    unknown = np.full(len(section.nn_intervals.data), -1)
    if section.validation.end_event is None:
        return unknown
    first = section.validation.start_event.beat_idx
    last = section.validation.end_event.beat_idx
    if not 0 <= first < last:  # exports up to v0.9.3 hold 0 for both
        return unknown
    beats = np.arange(first, last + 1)
    for z in section.exclusion_zones:
        beats = beats[(beats < z.start_beat_idx) | (beats > z.end_beat_idx)]
    return beats if len(beats) == len(unknown) else unknown


def _applied_zones(sections) -> list:
    """Exclusion zones of an exported file, once each."""
    import calendar

    from rrational.inspector.exclusion_persistence import ExclusionZone

    def epoch(iso):
        t = datetime.fromisoformat(iso)
        # Naive means UTC, as for the section times
        return t.timestamp() if t.tzinfo else float(calendar.timegm(t.timetuple()))

    zones = {}
    for section in sections:
        for z in section.exclusion_zones:
            zones[z.start_timestamp, z.end_timestamp] = ExclusionZone(
                start_t=epoch(z.start_timestamp),
                end_t=epoch(z.end_timestamp),
                reason=z.reason,
                start_beat_idx=z.start_beat_idx,
                end_beat_idx=z.end_beat_idx,
            )
    return list(zones.values())


def load_inspector_data(filepath: Path) -> InspectorData:
    """Read a .rrational v2 file and return a flat ``InspectorData``.

    Imports are deferred so the inspector module stays importable in
    environments that don't have NeuroKit2 installed (e.g. when the GUI
    is built without the inspector extra).
    """
    from rrational.gui.rrational_export import (
        load_rrational_v2,
        get_rrational_version,
        RRATIONAL_VERSION_V2,
    )

    version = get_rrational_version(filepath)
    if version != RRATIONAL_VERSION_V2:
        raise ValueError(
            f"Inspector currently supports v2.0 .rrational files only "
            f"(got v{version} for {filepath.name}). Export a v2.0 file via "
            "the Streamlit app's 'Save All Validated Sections' button."
        )

    data = load_rrational_v2(filepath)

    # ------------------------------------------------------------------
    # Pass 1: build per-section arrays + collect events
    # ------------------------------------------------------------------
    section_chunks: list[tuple[SectionMeta, np.ndarray, np.ndarray, np.ndarray]] = []
    raw_events: list[EventMeta] = []

    for sec_name, sec in data.sections.items():
        if not sec.nn_intervals or not sec.nn_intervals.data:
            continue
        if not sec.validation or not sec.validation.start_event:
            continue

        # Round 29 — datetime.fromisoformat() on an ISO string without
        # offset returns a naive datetime; .timestamp() then uses LOCAL
        # tz, so the epoch values for events recorded across a DST
        # transition drift by 3600 s vs. each other. Convert via
        # calendar.timegm() (treats naive as UTC) so cross-section
        # alignment stays DST-stable.
        import calendar

        start_dt = datetime.fromisoformat(sec.validation.start_event.timestamp)
        if start_dt.tzinfo is not None:
            start_epoch = start_dt.timestamp()
        else:
            start_epoch = float(calendar.timegm(start_dt.timetuple()))

        # Each row: [offset_ms_from_section_start, rr_ms, is_corrected]
        rows = np.asarray(sec.nn_intervals.data, dtype=np.float64)
        offsets_ms = rows[:, 0]
        rr_ms = rows[:, 1]
        t_section = start_epoch + offsets_ms / 1000.0

        meta = SectionMeta(
            name=sec_name,
            t_start=float(t_section[0]),
            t_end=float(t_section[-1]),
            beat_count=len(rr_ms),
        )
        section_chunks.append((meta, t_section, rr_ms, _recording_beats(sec)))

        # Section-boundary events. Same boundary often appears as both
        # an end_event of one section and the start_event of the next;
        # we dedupe in the next pass.
        raw_events.append(
            EventMeta(
                label=sec.validation.start_event.label,
                t=start_epoch,
            )
        )
        if sec.validation.end_event:
            end_dt = datetime.fromisoformat(sec.validation.end_event.timestamp)
            if end_dt.tzinfo is not None:
                end_epoch = end_dt.timestamp()
            else:
                end_epoch = float(calendar.timegm(end_dt.timetuple()))
            raw_events.append(
                EventMeta(
                    label=sec.validation.end_event.label,
                    t=end_epoch,
                )
            )

    if not section_chunks:
        # Empty file (no sections with NN data): return empty timeline,
        # caller decides what to show.
        return InspectorData(
            t=np.array([], dtype=np.float64), v=np.array([], dtype=np.float64)
        )

    # ------------------------------------------------------------------
    # Pass 2: sort sections by start time, concat with NaN gap markers
    # ------------------------------------------------------------------
    section_chunks.sort(key=lambda chunk: chunk[0].t_start)

    t_parts: list[np.ndarray] = []
    v_parts: list[np.ndarray] = []
    beat_parts: list[np.ndarray] = []
    last_end: float | None = None
    GAP_THRESHOLD_S = 1.0  # touching = no gap; 1 s+ gap = insert NaN break

    for _meta, t_sec, v_sec, beats in section_chunks:
        if last_end is not None and (t_sec[0] - last_end) > GAP_THRESHOLD_S:
            # Insert a single NaN sample at the midpoint so the line
            # breaks. Midpoint keeps the x-axis monotonic and gives a
            # visually centred gap.
            gap_t = (last_end + t_sec[0]) / 2.0
            t_parts.append(np.array([gap_t]))
            v_parts.append(np.array([_GAP_VALUE]))
            beat_parts.append(np.array([-1]))
        t_parts.append(t_sec)
        v_parts.append(v_sec)
        beat_parts.append(beats)
        last_end = float(t_sec[-1])

    t_full = np.concatenate(t_parts)
    v_full = np.concatenate(v_parts)

    # ------------------------------------------------------------------
    # Pass 3: dedupe events (same label + timestamp within 1 ms)
    # ------------------------------------------------------------------
    seen: set[tuple[str, int]] = set()
    events: list[EventMeta] = []
    for ev in sorted(raw_events, key=lambda e: e.t):
        key = (ev.label, int(ev.t * 1000))  # ms-rounded
        if key in seen:
            continue
        seen.add(key)
        events.append(ev)

    sections_meta = [chunk[0] for chunk in section_chunks]

    return InspectorData(
        t=t_full,
        v=v_full,
        sections=sections_meta,
        events=events,
        beat_index=np.concatenate(beat_parts),
        applied_zones=_applied_zones(data.sections.values()),
    )


# ----------------------------------------------------------------------
# Raw RR formats (Polar / Empatica / Kubios / Elite HRV / plain text)
# ----------------------------------------------------------------------
def beat_times(intervals, anchor: float = 0.0) -> np.ndarray:
    """Time of each beat in seconds, see ``load_raw_rr`` for the sources.

    ``anchor`` is the start time for recordings without a device clock.
    """
    if any(iv.timestamp is not None for iv in intervals):
        # Use real wall-clock timestamps where available; fill any
        # straggler with the previous timestamp + rr_ms.
        ts: list[float] = []
        last: float | None = None
        for iv in intervals:
            if iv.timestamp is not None:
                last = iv.timestamp.timestamp()
            elif last is not None:
                last = last + iv.rr_ms / 1000.0
            else:
                last = 0.0  # no timestamp yet
            ts.append(last)
        return np.array(ts, dtype=np.float64)
    if intervals and intervals[0].elapsed_ms is not None:
        offsets = np.array([iv.elapsed_ms or 0 for iv in intervals], dtype=np.float64)
        return anchor + offsets / 1000.0
    # Cumulative sum of RR (each beat occurs ``rr_ms`` after the previous
    # one). Offset by zero so t[0] == anchor.
    rr_ms = np.array([iv.rr_ms for iv in intervals], dtype=np.float64)
    return anchor + np.concatenate([[0.0], np.cumsum(rr_ms[:-1])]) / 1000.0


def load_raw_rr(filepath: Path) -> InspectorData:
    """Load a raw RR file into ``InspectorData`` (one synthetic section).

    Auto-detects the format via ``io.generic_rr.detect_format``. Returns
    an InspectorData whose ``sections`` list has exactly one entry named
    ``"recording"`` covering the whole file. The user can split it into
    named sections via event markers afterwards.

    Timestamp source priority (per-beat):
    1. Real wall-clock ``timestamp`` if the format carries it (Polar
       Sensor Logger, Empatica with unix-epoch header, etc.)
    2. ``elapsed_ms`` from recording start (synthesised from file mtime)
    3. Cumulative sum of ``rr_ms`` from t=0 (last-resort)
    """
    from rrational.io.generic_rr import detect_format, load_generic_rr

    fmt = detect_format(filepath)
    if fmt is None:
        raise ValueError(
            f"Could not detect raw RR format for {filepath.name}. "
            "Supported: Polar Sensor Logger, Polar Flow, Empatica E4, "
            "Kubios HRV exports, Elite HRV / plain text."
        )

    recording = load_generic_rr(filepath, source_app=fmt)
    intervals = recording.rr_intervals
    if not intervals:
        return InspectorData(
            t=np.array([], dtype=np.float64), v=np.array([], dtype=np.float64)
        )

    rr_ms = np.array([iv.rr_ms for iv in intervals], dtype=np.float64)
    # Anchor at file mtime so the X-axis shows a plausible date — users don't
    # usually care about absolute time when there's no device clock, but a
    # DateAxis-friendly start beats "1970".
    t = beat_times(intervals, anchor=filepath.stat().st_mtime)

    section = SectionMeta(
        name="recording",
        t_start=float(t[0]),
        t_end=float(t[-1]),
        beat_count=len(rr_ms),
    )

    # Paired-file formats (HRV Logger, VNS Analyse) carry event markers
    # in metadata['events']. Convert them to EventMeta so they show up
    # on the plot + in the Events tab.
    raw_events = recording.metadata.get("events") if recording.metadata else None
    events: list[EventMeta] = [EventMeta(label="recording_start", t=float(t[0]))]
    if raw_events:
        for ev in raw_events:
            ts = ev.get("timestamp")
            label = ev.get("label", "event")
            if ts is None:
                continue
            try:
                t_epoch = ts.timestamp() if hasattr(ts, "timestamp") else float(ts)
            except (TypeError, ValueError):
                continue
            events.append(EventMeta(label=str(label), t=float(t_epoch)))

    return InspectorData(
        t=t,
        v=rr_ms,
        sections=[section],
        events=events,
    )
