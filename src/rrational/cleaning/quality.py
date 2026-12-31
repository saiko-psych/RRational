"""Signal quality analysis: changepoint detection, time gaps, artifact detection.

Pure algorithms — no Streamlit dependency.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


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


# Lipponen & Tarvainen (2019), J Med Eng Technol 43(3), 173-181
_LT_ALPHA = 5.2
_LT_C1 = 0.13
_LT_C2 = 0.17
_LT_WINDOW = 91
_LT_MEDIAN = 11
# Lower limit of both thresholds. Devices with 128 Hz store RR in steps of
# 8 ms; with a low HRV the quartile deviation is then 0 and every step of the
# clock would be an artifact.
_LT_MIN_THRESHOLD_MS = 20.0
# A single interval without an opposite neighbour can only come from a missed
# or an extra beat or from signal loss, and these change it by far more than
# 20 %. Anything smaller is a real change of the heart rate.
_LT_MIN_SINGLE_DEVIATION = 0.20
ARTIFACT_TYPES = ("ectopic", "missed", "extra", "longshort")


def _lipponen_threshold(values: np.ndarray) -> np.ndarray:
    """alpha times the quartile deviation of the 91 surrounding values.

    The quartiles are taken from the signed values. Eq. 2 and 6 of the paper
    print an absolute value, but only the signed form covers the 99.95 % of
    normally distributed beats that the paper states for alpha = 5.2 (with the
    absolute value it is 96.9 %) and comes near its false alarm rate.
    """
    rolling = pd.Series(values).rolling(_LT_WINDOW, center=True, min_periods=1)
    deviation = (rolling.quantile(0.75) - rolling.quantile(0.25)).to_numpy() / 2
    return np.maximum(_LT_ALPHA * deviation, _LT_MIN_THRESHOLD_MS)


def lipponen_subspaces(rr_values) -> dict:
    """Normalised series of the decision algorithm, one value per RR interval."""
    rr = np.asarray(rr_values, dtype=float)
    drrs = np.diff(rr, prepend=rr[:1])
    median = (
        pd.Series(rr).rolling(_LT_MEDIAN, center=True, min_periods=1).median()
    ).to_numpy()
    mrrs = rr - median
    mrrs = np.where(mrrs < 0, 2 * mrrs, mrrs)
    th2 = _lipponen_threshold(mrrs)
    drrs = drrs / _lipponen_threshold(drrs)
    before = np.concatenate([[0.0], drrs[:-1]])
    after = np.concatenate([drrs[1:], [0.0]])
    after2 = np.concatenate([drrs[2:], [0.0, 0.0]])
    return {
        "rr": rr,
        "median": median,
        "th2": th2,
        "drrs": drrs,
        "mrrs": mrrs / th2,
        "s12": np.where(drrs > 0, np.maximum(before, after), np.minimum(before, after)),
        "s22": np.where(
            drrs >= 0, np.minimum(after, after2), np.maximum(after, after2)
        ),
        "c1": _LT_C1,
        "c2": _LT_C2,
    }


def find_artifacts(rr_values, following=()) -> dict[str, list[int]]:
    """Artifacts after Lipponen & Tarvainen (2019), as indices of RR intervals.

    Own implementation, because the one in NeuroKit2 (0.2.13) marks two to
    seven times as many normal beats; docs/science/validation.md has the comparison.
    Every interval an error has changed is reported: a misplaced or ectopic
    beat and an extra beat each change two. An interval has one type only.

    ``following`` are the next beats of the same recording, if there are any.
    Without them the end is mirrored, so the last beats are checked as well.
    """
    n = len(rr_values)
    found: dict[str, set[int]] = {name: set() for name in ARTIFACT_TYPES}
    if n < 3:
        return {name: [] for name in ARTIFACT_TYPES}
    rr = np.asarray(rr_values, dtype=float)
    rest = np.asarray(following, dtype=float)[:2]
    rr = np.pad(np.concatenate([rr, rest]), (0, 2 - len(rest)), mode="reflect")

    space = lipponen_subspaces(rr)
    median, th2 = space["median"], space["th2"]
    drr, mrr, s12, s22 = (space[k] for k in ("drrs", "mrrs", "s12", "s22"))
    size = np.abs(drr)
    ectopic = ((drr > 1) & (s12 < -_LT_C1 * drr - _LT_C2)) | (
        (drr < -1) & (s12 > -_LT_C1 * drr + _LT_C2)
    )
    single = np.abs(rr - median) >= _LT_MIN_SINGLE_DEVIATION * median

    for j in np.flatnonzero((size > 1) | (np.abs(mrr) > 3)):
        j = int(j)
        if j >= n:
            break
        if ectopic[j]:
            # drr[j] is the step from interval j-1 to j. It is largest at the
            # misplaced beat itself, which both intervals share.
            left, right = size[j - 1], size[j + 1]
            if size[j] >= left and size[j] >= right:
                found["ectopic"].update((j - 1, j))
            elif left > right and ectopic[j - 1]:
                found["ectopic"].add(j - 1)
            else:
                found["ectopic"].add(j)
            continue
        candidates = [j]
        if size[j + 1] < size[min(j + 2, n + 1)]:
            candidates.append(j + 1)
        for k in candidates:
            if k >= n:
                continue
            is_long = (drr[k] > 1 and s22[k] < -1) or mrr[k] > 3
            is_short = (drr[k] < -1 and s22[k] > 1) or mrr[k] < -3
            if not (is_long or is_short) or not single[k]:
                continue
            if is_short and abs(rr[k] + rr[k + 1] - median[k]) < th2[k]:
                found["extra"].update((k, k + 1))
            elif is_long and abs(rr[k] / 2 - median[k]) < th2[k]:
                found["missed"].add(k)
            else:
                found["longshort"].add(k)

    result: dict[str, list[int]] = {}
    taken: set[int] = set()
    for name in ("missed", "extra", "ectopic", "longshort"):
        own = {i for i in found[name] if 0 <= i < n} - taken
        taken |= own
        result[name] = sorted(own)
    return {name: result[name] for name in ARTIFACT_TYPES}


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


def detect_artifacts_fixpeaks(rr_values: list[int]) -> dict:
    """Detect artifacts (``find_artifacts``) and interpolate them in place.

    Args:
        rr_values: RR interval values in ms.

    Returns:
        dict with the following keys:
            - artifacts: intervals per type (ectopic/missed/extra/longshort)
            - total_artifacts: number of marked intervals
            - artifact_ratio: total_artifacts / len(rr_values)
            - artifact_indices: sorted indices into ``rr_values``. Use these
              rather than ``corrected_rr - rr_values``, which misses artifacts
              that happen to interpolate to themselves.
            - corrected_rr: list of in-place interpolated RR values
            - correction_applied: bool
            - error: why the detection failed, or None. Without this, a failure
              would look like a recording without artifacts.
    """
    empty = {
        "artifacts": dict.fromkeys(ARTIFACT_TYPES, 0),
        "total_artifacts": 0,
        "artifact_ratio": 0.0,
        "artifact_indices": [],
        "corrected_rr": rr_values,
        "correction_applied": False,
        "error": None,
    }
    if len(rr_values) < 10:
        return empty

    try:
        by_type = find_artifacts(rr_values)
        indices = sorted(i for found in by_type.values() for i in found)
        return {
            "artifacts": {name: len(found) for name, found in by_type.items()},
            "total_artifacts": len(indices),
            "artifact_ratio": len(indices) / len(rr_values),
            "artifact_indices": indices,
            "corrected_rr": interpolate_artifacts(rr_values, indices),
            "correction_applied": bool(indices),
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
