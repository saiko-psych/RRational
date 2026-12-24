"""The results card shows LF/HF as a plain number (Quigley 2024, Billman 2013)."""

from __future__ import annotations

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402


def _card():
    import pandas as pd

    from rrational.gui.tabs.analysis import display_hrv_metrics_professional

    values = {
        "HRV_RMSSD": 30.0,
        "HRV_SDNN": 55.0,
        "HRV_pNN50": 5.0,
        "HRV_MeanNN": 900.0,
        "HRV_LF": 900.0,
        "HRV_HF": 200.0,
        "HRV_LFHF": 4.5,
    }
    display_hrv_metrics_professional(pd.DataFrame([values]), n_beats=400)


def test_lf_hf_has_no_balance_interpretation():
    at = AppTest.from_function(_card).run(timeout=60)
    assert not at.exception
    ratio = next(m for m in at.metric if m.label == "LF/HF Ratio")
    assert ratio.value == "4.50"
    assert not ratio.delta
    captions = " ".join(c.value for c in at.caption)
    assert "Autonomic Balance" not in captions
    assert "SNS" not in captions
