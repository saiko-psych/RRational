"""Scoping regression test for gui/tabs/analysis.py."""

from __future__ import annotations

import types

import pytest


def _functions(module):
    return [
        f
        for f in vars(module).values()
        if isinstance(f, types.FunctionType) and f.__module__ == module.__name__
    ]


def test_path_is_not_shadowed_in_any_function():
    """``from pathlib import Path`` inside _render_single_participant_analysis
    made ``Path`` a local name for the whole function, so the earlier VNS
    re-discovery raised UnboundLocalError."""
    pytest.importorskip("streamlit")
    from rrational.gui.tabs import analysis

    functions = _functions(analysis)
    assert analysis._render_single_participant_analysis in functions
    assert [f.__name__ for f in functions if "Path" in f.__code__.co_varnames] == []
