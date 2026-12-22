"""Ectopic / long-short correction: time-preserving cubic-spline re-placement.

Kubios HRV User's Guide (3.3, the implementation of Lipponen & Tarvainen
2019): "Detected ectopic beats are corrected by replacing corrupted RR times
by interpolated RR values. Similarly too long and short beats are corrected
by interpolating new values to the RR time series ... A piecewise cubic
spline interpolation method is used in the corrections."

NeuroKit2 instead moves each misaligned peak to the midpoint of its two
neighbours, using the neighbours' UNCORRECTED positions, so an ectopic pair
is only partly repaired and the error leaks into the next beat
(550/1050/785 -> 733/734/918 ms). RRational keeps NK2's handling of missed
and extra beats (insert/remove a peak) and, for runs of beats whose peaks
were only MOVED, re-places the peaks inside the run with the shape of a
cubic spline through the neighbouring clean RR values, scaled so the run
keeps its exact duration (the bounding R-peaks stay fixed). That keeps the
time axis and the raw->corrected map intact.
"""

from __future__ import annotations

import numpy as np
import pytest

from rrational.cleaning.quality import correct_artifacts_lipponen, map_raw_range

pytestmark = pytest.mark.filterwarnings("ignore")


def _clean(n=600, seed=0):
    """Respiratory + Mayer waves + AR(1) noise (autocorrelated like real RR)."""
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    ar = np.zeros(n)
    e = rng.normal(0, 8, n)
    for i in range(1, n):
        ar[i] = 0.7 * ar[i - 1] + e[i]
    rr = 800 + 30 * np.sin(2 * np.pi * t / 4.2) + 25 * np.sin(2 * np.pi * t / 11) + ar
    return np.round(rr).astype(int).tolist()


def _ectopic_pair(rr, pos, prem=0.65):
    """Premature beat + full compensatory pause: the next R-peak is unmoved."""
    rr = list(rr)
    short = int(rr[pos] * prem)
    rr[pos + 1] += rr[pos] - short
    rr[pos] = short
    return rr


def _rmssd(x):
    return float(np.sqrt(np.mean(np.diff(np.asarray(x, float)) ** 2)))


def test_default_is_spline_and_nk2_remains_selectable():
    truth = _clean()
    rr = _ectopic_pair(truth, 300)
    spline = correct_artifacts_lipponen(rr)
    nk2 = correct_artifacts_lipponen(rr, ectopic_correction="nk2")
    explicit = correct_artifacts_lipponen(rr, ectopic_correction="spline")
    assert spline["corrected_rr"] == explicit["corrected_rr"]
    assert spline["corrected_rr"] != nk2["corrected_rr"]
    with pytest.raises(ValueError, match="ectopic_correction"):
        correct_artifacts_lipponen(rr, ectopic_correction="linear")


@pytest.mark.parametrize("seed", range(6))
def test_ectopic_pair_is_repaired_close_to_truth(seed):
    truth = _clean(seed=seed)
    rr = _ectopic_pair(truth, 300)
    c = correct_artifacts_lipponen(rr)["corrected_rr"]
    c_nk2 = correct_artifacts_lipponen(rr, ectopic_correction="nk2")["corrected_rr"]
    window = slice(299, 303)
    err = np.abs(np.asarray(c[window]) - truth[window])
    err_nk2 = np.abs(np.asarray(c_nk2[window]) - truth[window])
    assert err.max() < 60  # ms, around the pair
    assert err.mean() < err_nk2.mean()


def test_rmssd_bias_is_small_with_several_ectopic_pairs():
    biases, biases_nk2 = [], []
    for seed in range(10):
        truth = _clean(seed=seed)
        rr = truth
        for p in (80, 200, 320, 440, 520):
            rr = _ectopic_pair(rr, p)
        c = correct_artifacts_lipponen(rr)["corrected_rr"]
        c2 = correct_artifacts_lipponen(rr, ectopic_correction="nk2")["corrected_rr"]
        biases.append(abs(_rmssd(c) / _rmssd(truth) - 1))
        biases_nk2.append(abs(_rmssd(c2) / _rmssd(truth) - 1))
    assert np.mean(biases) < 0.04  # observed ~1 %
    assert np.mean(biases) < np.mean(biases_nk2) / 3  # NK2 midpoint ~15 %


def test_time_and_map_are_preserved_exactly():
    truth = _clean(seed=3)
    rr = _ectopic_pair(_ectopic_pair(truth, 150), 400)
    res = correct_artifacts_lipponen(rr)
    c = res["corrected_rr"]
    assert len(c) == len(rr)
    assert sum(c) == pytest.approx(sum(rr), abs=1)
    assert res["raw_to_corrected"] == list(range(len(rr) + 1))
    # Every raw slice that does not cut through a corrected run keeps its duration.
    for s, e in [(0, 140), (0, 300), (160, 390), (410, 600)]:
        cs, ce = map_raw_range(res["raw_to_corrected"], s, e)
        assert sum(c[cs:ce]) == pytest.approx(sum(rr[s:e]), abs=1)


def test_beats_outside_corrected_runs_are_untouched():
    truth = _clean(seed=4)
    rr = _ectopic_pair(truth, 300)
    res = correct_artifacts_lipponen(rr)
    c, flags = res["corrected_rr"], res["corrected_flags"]
    for j, f in enumerate(flags):
        if not f:
            assert c[j] == rr[j], j


def test_missed_and_extra_beats_keep_nk2_handling():
    """Insert/remove is the documented procedure for missed/extra beats; the
    spline only re-places peaks that were merely moved."""
    rng = np.random.default_rng(0)
    t = np.arange(600)
    base = np.round(800 + 40 * np.sin(t / 5) + 24 * np.sin(t / 23 + 1) + rng.normal(0, 15, 600)).astype(int).tolist()
    missed = list(base)
    missed[300] = 2 * missed[300]
    first = int(base[300] * 0.4)
    extra = base[:300] + [first, base[300] - first] + base[301:]
    # The split (missed) / merged (extra) intervals themselves are NK2's.
    # Independent long/short beats nearby (NK2 flags one at 303 here) are
    # pure moves and are legitimately re-placed by the spline.
    for rr, (s, e) in ((missed, (300, 301)), (extra, (300, 302))):
        a = correct_artifacts_lipponen(rr)
        b = correct_artifacts_lipponen(rr, ectopic_correction="nk2")
        cs, ce = map_raw_range(a["raw_to_corrected"], s, e)
        cs2, ce2 = map_raw_range(b["raw_to_corrected"], s, e)
        assert a["corrected_rr"][cs:ce] == b["corrected_rr"][cs2:ce2]
        assert (a["n_inserted"], a["n_removed"]) == (b["n_inserted"], b["n_removed"])


def test_clean_signal_unchanged_and_edge_runs_safe():
    truth = _clean(seed=5)
    assert correct_artifacts_lipponen(truth)["corrected_rr"] == pytest.approx(truth)
    # Ectopic pair right at the start/end: fewer clean neighbours, must not crash
    for pos in (1, 2, len(truth) - 4):
        rr = _ectopic_pair(truth, pos)
        res = correct_artifacts_lipponen(rr)
        assert sum(res["corrected_rr"]) == pytest.approx(sum(rr), abs=1)
        assert all(v > 0 for v in res["corrected_rr"])
