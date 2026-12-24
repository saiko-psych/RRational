"""Streamlit artifact detection flags and corrects the right beat.

NeuroKit2 reports peak indices; index ``k`` belongs to ``rr[k - 1]``. The
Streamlit detection used ``k`` directly, so the artifact stayed in the data and
the normal beat after it was overwritten. ``cleaning.quality`` already had the
conversion; these tests hold the Streamlit paths to the same ground truth.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta

import numpy as np
import pytest

pytest.importorskip("streamlit")
pytest.importorskip("neurokit2")

INJECTED = [200, 400, 600]
LIPPONEN = ["lipponen2019", "lipponen2019_segmented"]


@pytest.fixture(scope="module")
def app():
    argv, sys.argv = sys.argv, ["app.py"]
    try:
        import rrational.gui.app as module
    finally:
        sys.argv = argv
    return module


def _clean(n: int = 900) -> list[int]:
    t = np.arange(n) * 0.85
    noise = np.random.default_rng(1).normal(0, 8, n)
    rr = 850 + 30 * np.sin(0.2 * np.pi * t) + 25 * np.sin(0.5 * np.pi * t) + noise
    return [int(x) for x in rr.round()]


def _timestamps(rr):
    start = datetime(2025, 1, 1)
    return [start + timedelta(milliseconds=int(ms)) for ms in np.cumsum(rr)]


def _rmssd(rr) -> float:
    return float(np.sqrt(np.mean(np.diff(np.asarray(rr, float)) ** 2)))


def _assert_injected_beats_corrected(result, rr, clean):
    flagged = set(result["artifact_indices"])
    typed = {i for v in result["indices_by_type"].values() for i in v}
    corrected = result["corrected_rr"]
    assert len(corrected) == len(rr)
    assert typed == flagged
    for i in INJECTED:
        assert i in flagged
        assert i + 1 not in flagged
        assert corrected[i] == (rr[i - 1] + rr[i + 1]) / 2
        assert corrected[i + 1] == rr[i + 1]
    assert _rmssd(corrected) == pytest.approx(_rmssd(clean), rel=0.05)


@pytest.mark.parametrize("method", LIPPONEN)
def test_detection_corrects_the_injected_beats(app, method):
    clean = _clean()
    rr = list(clean)
    for i in INJECTED:
        rr[i] = 1700
    result = app.cached_artifact_detection(
        tuple(rr), tuple(_timestamps(rr)), method=method
    )
    _assert_injected_beats_corrected(result, rr, clean)


@pytest.mark.parametrize("method", LIPPONEN)
def test_detection_across_gap_segments_corrects_the_injected_beats(app, method):
    clean = _clean()
    rr = list(clean)
    for i in INJECTED:
        rr[i] = 1700
    result = app.run_segmented_artifact_detection_at_gaps(
        rr, _timestamps(rr), {500}, method=method
    )
    _assert_injected_beats_corrected(result, rr, clean)


def test_segment_artifact_count_matches_flagged_beats(app):
    """Several types in one segment must add up, not overlap."""
    n = 340
    noise = np.random.default_rng(3).normal(0, 8, n)
    rr = [int(x) for x in (850 + 30 * np.sin(np.arange(n) * 0.53) + noise).round()]
    for i in (40, 90, 140, 190):
        rr[i] = 1700
    for i in (60, 110, 160, 210, 260):
        rr[i] -= 300
        rr[i + 1] += 300
    result = app.cached_artifact_detection(
        tuple(rr), tuple(_timestamps(rr)), method="lipponen2019_segmented"
    )
    assert sum(1 for c in result["by_type"].values() if c) >= 2
    for seg in result["segment_stats"]:
        expected = sum(
            seg["start_beat"] <= i < seg["end_beat"] for i in result["artifact_indices"]
        )
        assert seg["n_artifacts"] == expected


@pytest.mark.parametrize("method", [*LIPPONEN, "threshold"])
def test_ectopic_pairs_are_bridged(app, method):
    clean = _clean()
    rr = list(clean)
    for i in INJECTED:
        rr[i] -= 300
        rr[i + 1] += 300
    result = app.cached_artifact_detection(
        tuple(rr), tuple(_timestamps(rr)), method=method
    )
    assert _rmssd(result["corrected_rr"]) == pytest.approx(_rmssd(clean), rel=0.05)


def _ends(app, rr, method, **kwargs):
    """Last two beats of every window that the detection used."""
    result = app.cached_artifact_detection(
        tuple(rr), tuple(_timestamps(rr)), method=method, **kwargs
    )
    ends = [s["end_beat"] for s in result["segment_stats"]] or [len(rr)]
    return [i for end in ends for i in (end - 2, end - 1)]


@pytest.mark.parametrize("factor", [0.6, 1.6])
@pytest.mark.parametrize("method", LIPPONEN)
def test_last_two_beats_are_checked(app, method, factor):
    """NeuroKit2 alone skips them, at the end of each window it is given."""
    clean = _clean()
    ends = _ends(app, clean, method, window_s=200)
    assert len(ends) == (2 if method == "lipponen2019" else 8)
    for i in ends:
        rr = list(clean)
        rr[i] = int(rr[i] * factor)
        result = app.cached_artifact_detection(
            tuple(rr), tuple(_timestamps(rr)), method=method, window_s=200
        )
        assert i in result["artifact_indices"], i
        assert max(result["artifact_indices"]) < len(rr)
        assert len(result["corrected_rr"]) == len(rr)
        assert abs(result["corrected_rr"][i] - clean[i]) < 100


@pytest.mark.parametrize("method", LIPPONEN)
def test_last_two_beats_before_a_gap_are_checked(app, method):
    clean = _clean()
    for i in (448, 449):
        rr = list(clean)
        rr[i] = 1400
        result = app.run_segmented_artifact_detection_at_gaps(
            rr, _timestamps(rr), {450}, method=method
        )
        assert i in result["artifact_indices"]


def test_short_rest_after_the_last_window_is_checked(app):
    """Fewer than 10 beats after the last full window were never checked."""
    rr = [800 + (i % 5) * 8 for i in range(255)]  # 100 s = 122.5 beats
    rr[250] = 1400
    result = app.cached_artifact_detection(
        tuple(rr),
        tuple(_timestamps(rr)),
        method="lipponen2019_segmented",
        window_s=100,
    )
    assert 250 in result["artifact_indices"]
    stats = result["segment_stats"]
    assert stats[-1]["end_beat"] == 255
    assert sum(s["n_beats"] for s in stats) == 255
