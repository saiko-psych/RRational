"""Smoothness Priors detrending: exact, and usable on long sections.

NeuroKit2's version builds a second-difference matrix whose last two rows are
truncated, which leaves the raw RR level at the end of the detrended signal, and
it inverts the full N x N matrix.
"""

from __future__ import annotations

import numpy as np
import pytest

from rrational.analysis.hrv_compute import (
    _compute_kubios_frequency_powers,
    _smoothness_priors_detrend,
)


@pytest.mark.parametrize("n", [5, 1200])
def test_matches_tarvainen_2002(n):
    noise = np.random.default_rng(0).normal(0, 25, n)
    signal = 850 + np.linspace(0, 80, n) + noise
    d2 = np.diff(np.eye(n), n=2, axis=0)
    trend = np.linalg.solve(np.eye(n) + 500**2 * d2.T @ d2, signal)
    np.testing.assert_allclose(
        _smoothness_priors_detrend(signal, 500), signal - trend, atol=1e-4
    )


def test_removes_a_linear_trend_up_to_both_ends():
    signal = np.linspace(800, 900, 1000)
    np.testing.assert_allclose(_smoothness_priors_detrend(signal, 500), 0, atol=1e-4)


def test_two_hour_section_is_computed():
    """The dense inverse needed about 8 GB for one hour already."""
    rr = 800 + np.random.default_rng(0).normal(0, 40, 9000)
    powers = _compute_kubios_frequency_powers(rr)
    assert powers["LF"] > 0 and powers["HF"] > 0
