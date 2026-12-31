"""HRV metrics against values published by others for the same RR intervals.

Sources, licences and how the excerpts were made:
tests/fixtures/published/README.md.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from scipy.stats import spearmanr

from rrational.analysis.hrv_compute import calculate_hrv_metrics

DATA = Path(__file__).parents[1] / "fixtures" / "published"

pytestmark = pytest.mark.filterwarnings("ignore")


def _load(name):
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def _metrics(rr, names, method="neurokit"):
    values, _, _ = calculate_hrv_metrics(
        rr, use_windows=False, selected_metrics=names, freq_method=method
    )
    return values


# file -> {our metric: (published column, relative tolerance)}. The
# tolerances cover rounding in the tables: the Kubios study gives two decimals
# for some participants and uses the SD of the differences as RMSSD.
TIME_DOMAIN = {
    "cilhoroz2020_kubios": {
        "SDNN": ("SDNN", 5e-4),
        "RMSSD": ("RMSSD", 1e-3),
    },
    "breathing_zenodo23820925": {
        "MeanNN": ("mRR", 1e-6),
        "SDNN": ("SDNN", 1e-6),
        "RMSSD": ("RMSSD", 1e-6),
    },
    "physionet_toolbox": {
        "MeanNN": ("NNmean", 1e-4),
        "SDNN": ("SDNN", 1e-4),
        "RMSSD": ("RMSSD", 1e-4),
        "SD1": ("SD1", 1e-3),
        "SD2": ("SD2", 1e-2),
    },
}


@pytest.mark.parametrize("name", TIME_DOMAIN)
def test_time_domain_matches_published_values(name):
    columns = TIME_DOMAIN[name]
    records = _load(name)
    assert len(records) >= 20
    for record in records:
        got = _metrics(record["rr"], list(columns))
        for metric, (column, tolerance) in columns.items():
            assert got[metric] == pytest.approx(record[column], rel=tolerance), (
                record["id"],
                metric,
            )


@pytest.mark.parametrize(
    "name,column,factor",
    [
        ("cilhoroz2020_kubios", "pNN50", 1),
        ("breathing_zenodo23820925", "pNN50", 1),
        ("physionet_toolbox", "pnn50", 100),
    ],
)
def test_pnn50_matches_published_values(name, column, factor):
    """Tools divide by the number of beats or of differences (one less)."""
    for record in _load(name):
        got = _metrics(record["rr"], ["pNN50"])["pNN50"]
        published = record[column] * factor
        assert got == pytest.approx(published, abs=100 / len(record["rr"])), record[
            "id"
        ]


@pytest.mark.parametrize("method", ["neurokit", "kubios"])
def test_spectrum_ranks_participants_like_kubios(method):
    """LF and HF depend on the spectral method: the published columns match an
    autoregressive spectrum, RRational uses Welch. The absolute values differ
    by 10-25 % (docs/science/validation.md), the order must not."""
    records = [r for r in _load("cilhoroz2020_kubios") if len(r["rr"]) >= 300]
    got = [_metrics(r["rr"], ["LF", "HF", "LF_HF"], method) for r in records]
    for ours, column in (("LF", "LF"), ("HF", "HF"), ("LF_HF", "LFHF")):
        a = np.array([g[ours] for g in got])
        b = np.array([r[column] for r in records])
        assert spearmanr(a, b)[0] > 0.9, ours
        assert np.median(np.abs(a / b - 1)) < 0.30, ours
