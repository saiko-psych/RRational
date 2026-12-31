"""Signal quality analysis: changepoint detection, time gaps, artifact detection.

Pure algorithms — no Streamlit dependency.
"""

from __future__ import annotations

import numpy as np


def _get_neurokit():
    """Lazy import NeuroKit2. Returns (nk_module, available_bool)."""
    try:
        import neurokit2 as nk

        return nk, True
    except ImportError:
        return None, False


def detect_quality_changepoints(rr_values: list[int], change_type: str = "var") -> dict:
    """Detect quality changepoints in RR interval data using NeuroKit2.

    Uses signal_changepoints() to find where signal properties change,
    which can indicate measurement issues, electrode problems, etc.

    Args:
        rr_values: RR interval values in ms.
        change_type: Type of change to detect ("var", "mean", or "meanvar").

    Returns:
        dict with changepoint_indices, n_segments, segment_stats, quality_score.
    """
    nk, available = _get_neurokit()
    empty = {
        "changepoint_indices": [],
        "n_segments": 1,
        "segment_stats": [],
        "quality_score": 100,
    }

    if not available or len(rr_values) < 10:
        return empty

    try:
        rr_array = np.array(rr_values, dtype=float)
        changepoints = nk.signal_changepoints(rr_array, change=change_type, show=False)

        segment_stats = []
        all_indices = [0] + list(changepoints) + [len(rr_array)]
        for i in range(len(all_indices) - 1):
            segment = rr_array[all_indices[i] : all_indices[i + 1]]
            if len(segment) > 0:
                mean = float(np.mean(segment))
                segment_stats.append(
                    {
                        "start_idx": all_indices[i],
                        "end_idx": all_indices[i + 1],
                        "n_beats": len(segment),
                        "mean_rr": mean,
                        "std_rr": float(np.std(segment)),
                        "cv": float(np.std(segment) / mean) if mean > 0 else 0,
                    }
                )

        n = len(changepoints)
        if n == 0:
            quality_score = 100
        elif n <= 2:
            quality_score = 80
        elif n <= 5:
            quality_score = 60
        else:
            quality_score = max(20, 100 - (n * 10))

        return {
            "changepoint_indices": list(changepoints),
            "n_segments": len(segment_stats),
            "segment_stats": segment_stats,
            "quality_score": quality_score,
        }
    except Exception:
        return empty


def get_quality_badge(quality_score: float, artifact_ratio: float) -> str:
    """Return a quality badge based on quality score and artifact ratio.

    Args:
        quality_score: 0-100 from changepoint detection.
        artifact_ratio: 0-1 ratio of removed artifacts.

    Returns:
        Badge string: "[OK]" (good), "[!]" (moderate), "[X]" (poor).
    """
    artifact_score = max(0, min(100, 100 - (artifact_ratio * 200)))
    combined = (quality_score + artifact_score) / 2
    if combined >= 75:
        return "[OK]"
    elif combined >= 50:
        return "[!]"
    return "[X]"


def detect_time_gaps(
    timestamps: list, rr_values: list = None, gap_threshold_s: float = 2.0
) -> dict:
    """Detect time gaps (missing data) between consecutive RR intervals.

    HRV Logger timestamps are per-packet (~1s), not per-beat. A real gap is
    when the timestamp difference significantly exceeds expected RR intervals.

    Args:
        timestamps: Datetime timestamps for each RR interval.
        rr_values: RR interval values in ms (improves detection accuracy).
        gap_threshold_s: Minimum unexplained gap duration to flag.

    Returns:
        dict with gaps, total_gaps, total_gap_duration_s, gap_ratio.
    """
    empty = {"gaps": [], "total_gaps": 0, "total_gap_duration_s": 0.0, "gap_ratio": 0.0}

    if len(timestamps) < 2:
        return empty

    try:
        valid_mask = np.array([t is not None for t in timestamps])
        if not np.any(valid_mask):
            return empty

        # Round 28 — datetime.timestamp() on a naive datetime uses the
        # LOCAL system timezone, so a DST transition can falsely show as
        # a 1-hour gap (or a backward fold producing a negative diff).
        # Use calendar.timegm() for naive datetimes (treats as UTC) and
        # the canonical .timestamp() only for tz-aware inputs.
        import calendar

        def _safe_epoch(t):
            if t is None:
                return np.nan
            if t.tzinfo is not None:
                return t.timestamp()
            # timetuple() has no sub-second field; add the microseconds
            # back or every naive timestamp is truncated to whole seconds.
            return calendar.timegm(t.timetuple()) + t.microsecond / 1e6

        ts_seconds = np.array([_safe_epoch(t) for t in timestamps])
        ts_diff = np.diff(ts_seconds)

        # Decide ONCE whether RR values can explain the timestamp deltas and
        # reuse that decision below. Re-testing ``if rr_values`` later raised
        # "truth value of an array is ambiguous" for numpy input, which the
        # except clause turned into a silent "no gaps" result.
        use_rr = rr_values is not None and len(rr_values) == len(timestamps)
        if use_rr:
            rr_array = np.array(rr_values, dtype=float) / 1000.0
            expected_diff = rr_array[1:]
            unexplained_time = ts_diff - expected_diff
            gap_mask = unexplained_time > gap_threshold_s
        else:
            gap_mask = ts_diff > gap_threshold_s
            unexplained_time = ts_diff

        gap_indices = np.where(gap_mask)[0]

        gaps = []
        total_gap_duration = 0.0
        for idx in gap_indices:
            gap_duration = (
                float(unexplained_time[idx]) if use_rr else float(ts_diff[idx])
            )
            gaps.append(
                {
                    "start_idx": int(idx),
                    "end_idx": int(idx + 1),
                    "start_time": timestamps[idx],
                    "end_time": timestamps[idx + 1],
                    "duration_s": gap_duration,
                    "timestamp_diff_s": float(ts_diff[idx]),
                }
            )
            total_gap_duration += gap_duration

        total_duration = (
            ts_seconds[-1] - ts_seconds[0] if not np.isnan(ts_seconds[0]) else 0
        )
        gap_ratio = total_gap_duration / total_duration if total_duration > 0 else 0

        return {
            "gaps": gaps,
            "total_gaps": len(gaps),
            "total_gap_duration_s": total_gap_duration,
            "gap_ratio": gap_ratio,
        }
    except (AttributeError, TypeError, ValueError) as exc:
        # Round 28 — bare ``except Exception`` previously hid every
        # bug class including KeyboardInterrupt, NameError, and any
        # future numpy API regression. Narrow to the actual recoverable
        # cases (malformed timestamps / non-numeric values), log the
        # rest so silent corruption stops happening.
        import logging

        logging.getLogger("rrational.cleaning.quality").warning(
            "detect_time_gaps recovered from %s; returning empty result.",
            type(exc).__name__,
            exc_info=True,
        )
        return empty


def fixpeaks_input(rr_values, following=()) -> np.ndarray:
    """Peak positions (ms) for NeuroKit2's ``signal_fixpeaks``.

    NeuroKit2 never checks the last two intervals of its input: its loop runs
    ``while i < rr.size - 2``. So two intervals are added at the end, the ones
    in ``following`` (the next beats of the same recording) or else mirrored
    ones. ``fixpeaks_to_rr_indices`` drops them from the result again.
    """
    rr = np.asarray(rr_values, dtype=float)
    after = np.asarray(following, dtype=float)[:2]
    rr = np.pad(np.concatenate([rr, after]), (0, 2 - len(after)), mode="reflect")
    # int64: the platform default is 32 bit on some Windows builds and wraps
    # for recordings longer than about 25 days
    return np.insert(np.cumsum(rr).astype(np.int64), 0, 0)


def fixpeaks_to_rr_indices(indices, n_rr: int) -> list[int]:
    """Map NeuroKit2 ``signal_fixpeaks`` artifact indices to RR indices.

    NK2 indexes peaks, and peak ``k`` ends the interval ``rr[k - 1]``. Indices
    without a real RR interval are dropped (peak 0 is a synthetic value).
    """
    if indices is None:
        return []
    return sorted({int(k) - 1 for k in indices if 1 <= int(k) <= n_rr})


def interpolate_artifacts(
    rr_values, artifact_indices, segment_starts=()
) -> list[float]:
    """Replace artifact beats by linear interpolation between clean beats.

    A run of adjacent artifacts (e.g. an ectopic beat and its compensatory
    pause) is bridged as a whole, so no artifact value is used to correct its
    neighbour. A single artifact becomes the mean of its two neighbours, and
    runs at either end take the nearest clean value. Length is preserved; if no
    clean beat is left, the values are returned unchanged. ``segment_starts``
    are beats that begin a new segment (e.g. after a gap); segments are
    corrected independently, so nothing is interpolated across a gap.
    """
    cuts = sorted({int(i) for i in segment_starts if 0 < i < len(rr_values)})
    if cuts:
        edges = [0, *cuts, len(rr_values)]
        artifacts = {int(i) for i in artifact_indices}
        corrected: list[float] = []
        for start, end in zip(edges, edges[1:]):
            local = [i - start for i in artifacts if start <= i < end]
            corrected += interpolate_artifacts(rr_values[start:end], local)
        return corrected
    rr = np.array(rr_values, dtype=float)
    is_artifact = np.zeros(len(rr), dtype=bool)
    is_artifact[[i for i in artifact_indices if 0 <= i < len(rr)]] = True
    if is_artifact.any() and not is_artifact.all():
        rr[is_artifact] = np.interp(
            np.flatnonzero(is_artifact), np.flatnonzero(~is_artifact), rr[~is_artifact]
        )
    return rr.tolist()


def detect_artifacts_fixpeaks(rr_values: list[int], sampling_rate: int = 1000) -> dict:
    """Detect and correct artifacts using NeuroKit2's Kubios algorithm.

    Two-phase approach: detection with iterative=False (comprehensive),
    then in-place interpolation for correction (preserves array length).

    Args:
        rr_values: RR interval values in ms.
        sampling_rate: Sampling rate (1000 for ms intervals).

    Returns:
        dict with the following keys:
            - artifacts: per-type counts (ectopic/missed/extra/longshort)
            - total_artifacts: sum of per-type counts
            - artifact_ratio: total_artifacts / len(rr_values)
            - artifact_indices: sorted list of int indices into ``rr_values``
              where NK2 flagged at least one artifact. Consumers (e.g. the
              inspector overlay) should use this set rather than diffing
              ``corrected_rr - rr_values``, which can miss artifacts that
              happen to interpolate to themselves.
            - corrected_rr: list of in-place interpolated RR values
            - correction_applied: bool
            - error: why the detection failed, or None. Without this, a failure
              would look like a recording without artifacts.
    """
    nk, available = _get_neurokit()
    empty = {
        "artifacts": {"ectopic": 0, "missed": 0, "extra": 0, "longshort": 0},
        "total_artifacts": 0,
        "artifact_ratio": 0.0,
        "artifact_indices": [],
        "corrected_rr": rr_values,
        "correction_applied": False,
        "error": None,
    }

    if len(rr_values) < 10:
        return empty
    if not available:
        return {**empty, "error": "NeuroKit2 is not available"}

    try:
        rr_array = np.array(rr_values, dtype=float)
        peak_indices = fixpeaks_input(rr_array)

        # Detection: iterative=False finds ALL artifacts
        info, _ = nk.signal_fixpeaks(
            peak_indices,
            sampling_rate=sampling_rate,
            iterative=False,
            method="Kubios",
            show=False,
        )

        # Round 30 — peak-space -> RR-space index conversion.
        # NK2's Kubios detector (_find_artifacts) works on
        # ``rr = ediff1d(peaks, to_begin=0)``, which is PEAKS-space: it has
        # the same length as ``peak_indices`` (N+1) and ``rr_nk[i]`` is the
        # interval ENDING at peak i, i.e. ``rr_nk[i] == rr_values[i-1]``
        # (rr_nk[0] is a synthetic mean, not a real interval). So an NK2
        # artifact index k refers to ``rr_values[k-1]``. The previous code
        # stored k directly, which (a) shifted every flagged beat one
        # position later and (b) silently dropped a real artifact on the
        # final beat (NK2 index N failed the ``< len(rr_values)`` guard).
        # Verified empirically against NK2 0.2.13: an ectopic injected at
        # rr_values[100] is reported by NK2 at index 101.
        artifacts = {}
        artifact_indices: set[int] = set()
        for key in ["ectopic", "missed", "extra", "longshort"]:
            indices = info.get(key, [])
            if isinstance(indices, np.ndarray):
                indices = indices.tolist()
            elif not isinstance(indices, list):
                indices = []
            in_data = fixpeaks_to_rr_indices(indices, len(rr_values))
            artifacts[key] = len(in_data)
            artifact_indices.update(in_data)

        total_artifacts = sum(artifacts.values())
        artifact_ratio = total_artifacts / len(rr_values) if rr_values else 0

        # In-place interpolation (preserves array length unlike NK2's corrected_peaks)
        corrected_rr = interpolate_artifacts(rr_array, artifact_indices)

        return {
            "artifacts": artifacts,
            "total_artifacts": total_artifacts,
            "artifact_ratio": artifact_ratio,
            "artifact_indices": sorted(artifact_indices),
            "corrected_rr": corrected_rr,
            "correction_applied": total_artifacts > 0,
            "error": None,
        }
    except Exception as e:
        return {**empty, "error": f"{type(e).__name__}: {e}"}


def to_naive_utc(t):
    """Common frame for comparing timestamps: UTC without tzinfo.

    Aware datetimes are converted to UTC, naive ones are assumed to be UTC
    already. Applied to both sides of a comparison, so a UTC beat and a zone
    given in local time do not shift by the UTC offset.
    """
    from datetime import timezone

    if getattr(t, "tzinfo", None) is not None:
        return t.astimezone(timezone.utc).replace(tzinfo=None)
    return t


def _parse_zones(exclusion_zones) -> list[tuple]:
    import pandas as pd

    parsed = []
    for zone in exclusion_zones or ():
        try:
            start, end = zone.get("start"), zone.get("end")
            if isinstance(start, str):
                start = pd.to_datetime(start)
            if isinstance(end, str):
                end = pd.to_datetime(end)
            if start and end:
                parsed.append((to_naive_utc(start), to_naive_utc(end)))
        except Exception:
            continue
    return parsed


def beats_in_zones(timestamps, exclusion_zones) -> list[bool]:
    """For each timestamp: does it lie in one of the zones (borders included)?

    Zones are dicts with 'start' and 'end' (datetime or ISO string). Beats
    without a timestamp are never excluded.
    """
    zones = _parse_zones(exclusion_zones)
    return [
        ts is not None and any(start <= t <= end for start, end in zones)
        for ts, t in ((ts, to_naive_utc(ts)) for ts in timestamps)
    ]


def filter_exclusion_zones(
    rr_intervals, exclusion_zones: list[dict]
) -> tuple[list, dict]:
    """Filter RR intervals to exclude specified time zones.

    Args:
        rr_intervals: RRInterval objects with .timestamp and .rr_ms attributes.
        exclusion_zones: List of dicts with 'start' and 'end' datetime keys.

    Returns:
        (filtered_rr_intervals, stats_dict).
    """
    rr_intervals = rr_intervals or []
    excluded = beats_in_zones([rr.timestamp for rr in rr_intervals], exclusion_zones)
    filtered = [rr for rr, out in zip(rr_intervals, excluded) if not out]
    return filtered, {
        "n_original": len(rr_intervals),
        "n_excluded": sum(excluded),
        "n_remaining": len(filtered),
        "excluded_duration_ms": sum(
            rr.rr_ms for rr, out in zip(rr_intervals, excluded) if out
        ),
        "zones_applied": len(_parse_zones(exclusion_zones)) if rr_intervals else 0,
    }
