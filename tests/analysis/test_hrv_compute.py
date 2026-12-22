"""Tests for extracted HRV computation and result transforms."""

import numpy as np
import pytest

from rrational.analysis.hrv_metrics import ParticipantSectionResult
from rrational.analysis.hrv_compute import (
    calculate_hrv_metrics,
    results_to_long_df,
    results_to_wide_df,
    calculate_group_stats,
    FREQ_METHOD_NEUROKIT,
    FREQ_METHOD_KUBIOS,
    VALID_FREQ_METHODS,
    _compute_kubios_frequency_powers,
    hrv_frequency_frame,
)


def _make_rr(n: int = 400, ms: float = 800.0) -> list[float]:
    return [ms] * n


def _make_realistic_rr(
    n: int = 400, mean_ms: float = 800.0, sd_ms: float = 50.0
) -> list[float]:
    """Generate realistic RR intervals with variability and HF respiratory component."""
    rng = np.random.default_rng(42)
    t = np.arange(n) * mean_ms / 1000
    # 0.25 Hz HF respiratory variation + Gaussian noise
    hf = 20 * np.sin(2 * np.pi * 0.25 * t)
    noise = rng.normal(0, sd_ms, n)
    return (mean_ms + hf + noise).tolist()


class TestCalculateHrvMetrics:
    def test_basic_metrics(self):
        rr = _make_rr(200)
        metrics, std, n_win = calculate_hrv_metrics(rr, use_windows=False)
        assert "RMSSD" in metrics
        assert "SDNN" in metrics
        assert std is None
        assert n_win == 1

    def test_with_windows(self):
        rr = _make_rr(600)
        metrics, std, n_win = calculate_hrv_metrics(
            rr, use_windows=True, window_beats=200, overlap_pct=50.0
        )
        assert n_win >= 2
        assert std is not None

    def test_short_data_fallback(self):
        rr = _make_rr(50)
        metrics, std, n_win = calculate_hrv_metrics(rr, use_windows=True)
        assert n_win == 1  # too short for windows, falls back to single


class TestFrequencyMethod:
    def test_valid_methods_constant(self):
        assert FREQ_METHOD_NEUROKIT in VALID_FREQ_METHODS
        assert FREQ_METHOD_KUBIOS in VALID_FREQ_METHODS

    @pytest.mark.parametrize("freq_method", VALID_FREQ_METHODS)
    def test_frame_and_metrics_report_the_same_values(self, freq_method):
        """Single-participant view (frame) and group analysis must agree.

        The frame used to call NeuroKit2 without Smoothness Priors detrending
        in Kubios mode, so the same data gave different LF/HF in the two views.
        """
        beats = np.arange(400)
        drift = 0.2 * beats + 40 * np.sin(2 * np.pi * beats / 200)
        rr = [round(v + d) for v, d in zip(_make_realistic_rr(400), drift)]
        peaks = np.concatenate(([0], np.cumsum(rr)))
        frame = hrv_frequency_frame(peaks, freq_method).iloc[0]
        metrics, _, _ = calculate_hrv_metrics(
            rr,
            use_windows=False,
            selected_metrics=["VLF", "LF", "HF", "LF_HF"],
            freq_method=freq_method,
        )
        for name, value in metrics.items():
            column = "HRV_LFHF" if name == "LF_HF" else f"HRV_{name}"
            assert frame[column] == pytest.approx(value, rel=1e-6)

    def test_kubios_frame_uses_the_kubios_pipeline(self):
        rr = [round(v) for v in _make_realistic_rr(400)]
        frame = hrv_frequency_frame(np.cumsum([0, *rr]), FREQ_METHOD_KUBIOS).iloc[0]
        powers = _compute_kubios_frequency_powers(rr)
        assert frame["HRV_LF"] == pytest.approx(powers["LF"])
        assert frame["HRV_HF"] == pytest.approx(powers["HF"])
        assert frame["HRV_LFn"] == pytest.approx(powers["LF"] / powers["TP"])

    def test_kubios_frame_is_nan_when_too_short(self):
        frame = hrv_frequency_frame(np.arange(20) * 800, FREQ_METHOD_KUBIOS)
        assert frame.isna().all(axis=None)

    def test_invalid_freq_method_raises(self):
        with pytest.raises(ValueError, match="freq_method"):
            calculate_hrv_metrics([800.0] * 100, freq_method="bogus")

    def test_kubios_vlf_band_starts_above_zero(self):
        """Task Force (1996): VLF lower bound is 0.0033 Hz, not 0 Hz.

        Including 0-0.0033 Hz pulls DC/ULF noise into the VLF estimate.
        """
        from rrational.analysis.hrv_compute import KUBIOS_BAND_VLF

        assert KUBIOS_BAND_VLF[0] >= 0.0033, (
            "VLF must not include 0-0.0033 Hz (DC/ULF) per Task Force 1996"
        )
        assert KUBIOS_BAND_VLF == (0.0033, 0.04)

    @pytest.mark.parametrize("freq_method", VALID_FREQ_METHODS)
    @pytest.mark.parametrize("duration_s", [300, 900])
    @pytest.mark.parametrize(("lf_amp", "hf_amp"), [(30, 20), (60, 40)])
    def test_band_powers_are_absolute_ms2(
        self, freq_method, duration_s, lf_amp, hf_amp
    ):
        """A sine of amplitude A has power A²/2, whatever the recording length."""
        t, rr = 0.0, []
        while t < duration_s:
            rr.append(
                850
                + lf_amp * np.sin(2 * np.pi * 0.10 * t)
                + hf_amp * np.sin(2 * np.pi * 0.25 * t)
            )
            t += rr[-1] / 1000
        metrics, _, _ = calculate_hrv_metrics(
            rr,
            use_windows=False,
            selected_metrics=["LF", "HF", "TP", "LF_HF"],
            freq_method=freq_method,
        )
        lf, hf = lf_amp**2 / 2, hf_amp**2 / 2
        assert metrics["LF"] == pytest.approx(lf, rel=0.05)
        assert metrics["HF"] == pytest.approx(hf, rel=0.05)
        assert metrics["TP"] == pytest.approx(lf + hf, rel=0.05)
        assert metrics["LF_HF"] == pytest.approx(lf / hf, rel=0.05)

    def test_freq_method_does_not_affect_time_domain(self):
        rr = _make_realistic_rr(400)
        time_metrics = ["RMSSD", "SDNN", "MeanNN"]
        m_nk, _, _ = calculate_hrv_metrics(
            rr,
            use_windows=False,
            selected_metrics=time_metrics,
            freq_method=FREQ_METHOD_NEUROKIT,
        )
        m_k, _, _ = calculate_hrv_metrics(
            rr,
            use_windows=False,
            selected_metrics=time_metrics,
            freq_method=FREQ_METHOD_KUBIOS,
        )
        assert m_nk["RMSSD"] == pytest.approx(m_k["RMSSD"])
        assert m_nk["SDNN"] == pytest.approx(m_k["SDNN"])


class TestResultTransforms:
    def _results(self) -> list[ParticipantSectionResult]:
        return [
            ParticipantSectionResult(
                participant_id="001",
                group="A",
                section_name="rest",
                n_beats=500,
                duration_s=400.0,
                quality_grade="good",
                artifact_rate=0.01,
                hrv_metrics={"RMSSD": 42.0, "SDNN": 55.0},
                hrv_std=None,
                n_windows=1,
            ),
            ParticipantSectionResult(
                participant_id="002",
                group="A",
                section_name="rest",
                n_beats=600,
                duration_s=480.0,
                quality_grade="good",
                artifact_rate=0.02,
                hrv_metrics={"RMSSD": 38.0, "SDNN": 50.0},
                hrv_std=None,
                n_windows=1,
            ),
        ]

    def test_long_df(self):
        df = results_to_long_df(self._results())
        assert len(df) == 2
        assert "rmssd" in df.columns
        assert "participant_id" in df.columns

    def test_wide_df(self):
        df = results_to_wide_df(self._results())
        assert len(df) == 2
        assert "rest_rmssd" in df.columns

    def test_group_stats(self):
        long_df = results_to_long_df(self._results())
        stats = calculate_group_stats(long_df)
        assert len(stats) > 0
        assert "mean" in stats.columns
        assert "sd" in stats.columns
