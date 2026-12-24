"""Artifact correction bridges runs of adjacent artifacts as a whole.

Ectopic beats come as a pair (premature beat + compensatory pause). The old
code averaged each beat's direct neighbours one after the other, so the first
beat of the pair was "corrected" with the second, still wrong value.
"""

from __future__ import annotations

import numpy as np
import pytest

from rrational.cleaning.quality import (
    detect_artifacts_fixpeaks,
    interpolate_artifacts,
)


def _rmssd(rr) -> float:
    return float(np.sqrt(np.mean(np.diff(np.asarray(rr, float)) ** 2)))


@pytest.mark.parametrize(
    ("rr", "indices", "expected"),
    [
        ([800, 1700, 900], [1], [800, 850, 900]),  # single: mean of neighbours
        ([800, 500, 1200, 860], [2, 1], [800, 820, 840, 860]),  # pair, any order
        ([500, 400, 800, 810], [0, 1], [800, 800, 800, 810]),  # start
        ([800, 810, 400, 500], [2, 3], [800, 810, 810, 810]),  # end
        ([800, 810], [], [800, 810]),
        ([800, 810], [0, 1], [800, 810]),  # nothing clean left
        ([800, 1700, 900], [1, 7, -1], [800, 850, 900]),  # out of range ignored
    ],
)
def test_interpolate_artifacts(rr, indices, expected):
    assert interpolate_artifacts(rr, indices) == pytest.approx(expected)


def ectopic_series() -> tuple[list[int], list[int]]:
    noise = np.random.default_rng(0).standard_normal(600)
    clean = [int(x) for x in (850 + 15 * noise).round()]
    rr = list(clean)
    for i in range(50, 560, 60):
        rr[i] -= 300
        rr[i + 1] += 300
    return clean, rr


def test_ectopic_pairs_do_not_inflate_rmssd():
    clean, rr = ectopic_series()
    corrected = detect_artifacts_fixpeaks(rr)["corrected_rr"]
    # Sequential midpoints gave +38 % here; bridging runs stays within 10 %.
    assert _rmssd(corrected) == pytest.approx(_rmssd(clean), rel=0.10)


def test_segments_are_corrected_independently():
    """Nothing is interpolated across a gap."""
    rr = [800, 800, 1500, 600, 600, 600]
    assert interpolate_artifacts(rr, [2], segment_starts=[3]) == [
        800,
        800,
        800,
        600,
        600,
        600,
    ]
    assert interpolate_artifacts(rr, [2], segment_starts=[0, 6]) == [
        800,
        800,
        700,
        600,
        600,
        600,
    ]
