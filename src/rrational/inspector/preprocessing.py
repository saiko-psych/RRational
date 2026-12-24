"""Artifact detection + R-peak correction wrapper for the inspector.

Thin facade over ``rrational.cleaning.quality.detect_artifacts_fixpeaks``
(NeuroKit2's Kubios algorithm). The cleaning module already does the
science; this layer just packages the result into something the
inspector's UI can consume — most importantly, the **time-domain
indices** of each artifact (so the plot can drop an ``ArtifactMarker``
at the right X position) and a per-grade quality summary.

The 2024 Quigley HRV-analysis guidelines dictate which metrics stay
valid at which artifact rates:
- < 2%   : excellent — all metrics
- 2–5%   : good — time + frequency domain
- 5–10%  : moderate — time domain only
- > 10%  : poor — recommend exclusion
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass
class PreprocessingResult:
    """Output of ``detect_artifacts``: indices, rate, corrected values, grade."""

    indices: np.ndarray  # int64, positions in the original t/v arrays
    by_type: dict[str, int] = field(default_factory=dict)  # "ectopic", "missed", ...
    total: int = 0
    rate: float = 0.0  # 0.0–1.0, fraction of beats that are artifacts
    corrected_v: np.ndarray | None = None  # ms, same length as input
    grade: str = "unknown"  # excellent / good / moderate / poor
    recommendation: str = ""
    error: str | None = (
        None  # why the detection failed; the other fields are empty then
    )


# Quality grade boundaries — Quigley 2024 + NeuroKit2 conventions.
_GRADE_THRESHOLDS = [
    (0.02, "excellent", "All HRV metrics are valid."),
    (0.05, "good", "Time- and frequency-domain metrics valid."),
    (0.10, "moderate", "Time-domain only; frequency-domain metrics are unreliable."),
    (float("inf"), "poor", "Consider excluding this recording from analysis."),
]


def _grade_for_rate(rate: float) -> tuple[str, str]:
    for threshold, grade, msg in _GRADE_THRESHOLDS:
        if rate < threshold:
            return grade, msg
    return "poor", "Consider excluding this recording from analysis."


# A/B/C/D letter grade — same Quigley 2024 thresholds, just renamed for
# the cross-recording triage dashboard where the long-form names are too
# wide to fit alongside numeric columns.
_LETTER_GRADE_MAP = {
    "excellent": "A",
    "good": "B",
    "moderate": "C",
    "poor": "D",
    "unknown": "?",
}


def _grade_letter_for_rate(rate: float) -> str:
    """Return the A/B/C/D letter for ``rate`` (or '?' if non-finite)."""
    import math

    if not math.isfinite(rate):
        return "?"
    grade, _msg = _grade_for_rate(rate)
    return _LETTER_GRADE_MAP.get(grade, "?")


# A jump in the timestamps longer than this is a recording gap (same default
# as the gap threshold of the Streamlit app).
_GAP_S = 15.0

# Shorter segments are not checked, as in the Streamlit app.
_MIN_SEGMENT_BEATS = 10


def _segment_starts(v: np.ndarray, t: np.ndarray | None) -> list[int]:
    """Positions among the finite beats where a new segment starts.

    Segments are separated by NaN gap markers and by jumps in the timestamps
    (also backwards, where overlapping sections follow each other).
    """
    beats = np.flatnonzero(np.isfinite(v))
    if len(beats) < 2:
        return []
    is_start = np.diff(beats) > 1
    if t is not None:
        is_start |= np.abs(np.diff(np.asarray(t)[beats])) > _GAP_S
    return (np.flatnonzero(is_start) + 1).tolist()


def _segments(v: np.ndarray, t: np.ndarray | None) -> list[np.ndarray]:
    """Positions in ``v`` of the finite beats of each segment between gaps."""
    return np.split(np.flatnonzero(np.isfinite(v)), _segment_starts(v, t))


def unchecked_beats(v: np.ndarray, t: np.ndarray | None = None) -> np.ndarray:
    """Positions of the beats in segments too short for artifact detection."""
    short = [s for s in _segments(v, t) if len(s) < _MIN_SEGMENT_BEATS]
    return np.concatenate(short) if short else np.array([], dtype=np.int64)


def unchecked_note(v: np.ndarray, t: np.ndarray | None = None) -> str:
    """Sentence about beats that detection left out, empty if there are none."""
    n = len(unchecked_beats(v, t))
    if n == 0:
        return ""
    return (
        f" {n} beat(s) not checked: fewer than {_MIN_SEGMENT_BEATS} beats "
        "between two gaps."
    )


def correct_beats(v: np.ndarray, indices, t: np.ndarray | None = None) -> np.ndarray:
    """Interpolate exactly the beats in ``indices`` (positions in ``v``).

    NaN gap markers stay in place, and nothing is interpolated across a gap.
    Pass the timestamps ``t`` to recognise gaps without a marker.
    """
    from rrational.cleaning.quality import interpolate_artifacts

    finite = np.isfinite(v)
    position = np.cumsum(finite) - 1
    local = [int(position[i]) for i in indices if 0 <= i < len(v) and finite[i]]
    corrected = v.astype(np.float64).copy()
    corrected[finite] = interpolate_artifacts(v[finite], local, _segment_starts(v, t))
    return corrected


def detect_artifacts(v: np.ndarray, t: np.ndarray | None = None) -> PreprocessingResult:
    """Run NK2's Kubios fixpeaks on the RR-ms array ``v``.

    Each segment between two gaps is checked on its own, so the jump from one
    side of a gap to the other is no artifact and does not change the adaptive
    thresholds. NaN samples (inter-section gaps) stay in the corrected output,
    and nothing is corrected with values from the other side of a gap.
    Pass the timestamps ``t`` to recognise gaps without a NaN marker.

    Segments with fewer than 10 beats are not checked. They do not count for
    the rate, and the recommendation mentions them.

    Returns a ``PreprocessingResult`` even on failure: if no segment has
    10 beats, the result has zero artifacts and quality grade "unknown"; if
    the detection fails in a segment, ``error`` holds the reason.
    """
    from rrational.cleaning.quality import detect_artifacts_fixpeaks

    segments = [s for s in _segments(v, t) if len(s) >= _MIN_SEGMENT_BEATS]
    if not segments:
        return PreprocessingResult(
            indices=np.array([], dtype=np.int64),
            total=0,
            rate=0.0,
            corrected_v=v.copy(),
            grade="unknown",
            recommendation="Recording too short for artifact detection "
            "(<10 beats without a gap).",
        )

    found: list[np.ndarray] = []
    by_type: dict[str, int] = {}
    total = 0
    for segment in segments:
        result = detect_artifacts_fixpeaks(
            rr_values=[int(round(x)) for x in v[segment].tolist()],
            check_end=True,  # beats before a gap are often artifacts
        )
        if result.get("error"):
            return PreprocessingResult(
                indices=np.array([], dtype=np.int64),
                total=0,
                rate=float("nan"),
                corrected_v=None,
                grade="unknown",
                recommendation=f"Artifact detection failed: {result['error']}",
                error=result["error"],
            )
        # Positions in the segment -> positions in ``v``
        found.append(segment[np.asarray(result["artifact_indices"], dtype=np.int64)])
        total += int(result["total_artifacts"])
        for name, count in result["artifacts"].items():
            by_type[name] = by_type.get(name, 0) + count

    indices = np.concatenate(found).astype(np.int64)
    rate = total / sum(len(s) for s in segments)
    grade, msg = _grade_for_rate(rate)

    return PreprocessingResult(
        indices=indices,
        by_type=by_type,
        total=total,
        rate=rate,
        corrected_v=correct_beats(v, indices, t),
        grade=grade,
        recommendation=msg + unchecked_note(v, t),
    )
