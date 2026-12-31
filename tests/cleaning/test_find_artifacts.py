"""The artifact detection after Lipponen & Tarvainen (2019)."""

from __future__ import annotations

import numpy as np
import pytest

from rrational.cleaning.quality import (
    _LT_ALPHA,
    _lipponen_threshold,
    detect_artifacts_fixpeaks,
    find_artifacts,
)


def _peaks(n=400, seed=0):
    """Beat times (ms) with a breathing rhythm and some noise."""
    rng = np.random.default_rng(seed)
    rr = 850 + 40 * np.sin(np.arange(n) / 2.5) + rng.normal(0, 12, n)
    return np.cumsum(np.concatenate([[0], rr]))


def _marks(peaks):
    return {k: v for k, v in find_artifacts(np.diff(peaks)).items() if v}


def test_clean_rhythm_is_untouched():
    assert _marks(_peaks()) == {}


def test_missed_beat():
    assert _marks(np.delete(_peaks(), 200)) == {"missed": [199]}


def test_extra_beat_marks_both_parts():
    p = _peaks()
    p = np.insert(p, 201, (p[200] + p[201]) / 2)
    assert _marks(p) == {"extra": [200, 201]}


@pytest.mark.parametrize("shift", [-300, -200, 200, 300])
def test_misplaced_beat_marks_both_intervals(shift):
    """Only the second one was corrected with NeuroKit2's index."""
    p = _peaks()
    p[200] += shift
    marks = _marks(p)
    assert marks == {"ectopic": [199, 200]}
    corrected = detect_artifacts_fixpeaks(np.diff(p).tolist())["corrected_rr"]
    assert np.abs(np.array(corrected) - np.diff(_peaks())).max() < 100


def test_quick_change_of_the_heart_rate_is_no_artifact():
    """From the ECG-checked series of Cilhoroz et al.; Kubios keeps it too."""
    slow = 780 + 25 * np.sin(np.arange(150) / 2.5)
    fast = 515 + 12 * np.sin(np.arange(150) / 2.5)
    rr = np.concatenate([fast, [547, 627, 891, 768], slow])
    assert not any(find_artifacts(rr).values())


def test_threshold_covers_what_the_paper_states():
    """99.95 % of normally distributed values; |x| would give 96.9 %."""
    x = np.random.default_rng(2).normal(0, 100, 50_000)
    threshold = np.median(_lipponen_threshold(x))
    assert threshold == pytest.approx(_LT_ALPHA * 67.45, rel=0.03)
    assert np.mean(np.abs(x) < threshold) > 0.999


def test_clock_steps_of_a_steady_recording_are_no_artifacts():
    """128 Hz devices: the quartile deviation of the differences is 0."""
    rr = np.full(300, 812.5)
    rr[::7] += 7.8125
    rr[100] += 7.8125
    assert not any(find_artifacts(rr).values())


def test_following_beats_and_short_input():
    rr = np.diff(_peaks())
    rr[199] *= 1.9
    assert find_artifacts(rr[:200], following=rr[200:])["missed"] == [199]
    assert find_artifacts(rr[:200])["missed"] == [199]
    assert not any(find_artifacts([800, 810]).values())


def test_every_interval_has_one_type():
    rng = np.random.default_rng(3)
    rr = rng.choice([400, 800, 1600], 500, p=[0.1, 0.8, 0.1]).astype(float)
    marks = [i for found in find_artifacts(rr).values() for i in found]
    assert len(marks) == len(set(marks))
    assert 0 <= min(marks) and max(marks) < len(rr)
