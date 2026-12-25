"""Tests for Phase 16 — Section boundary editing.

Covers:
- Default state of the edit-mode flag.
- ``set_section_edit_mode`` propagates ``setMovable(True)`` onto every
  existing :class:`SectionRegion`.
- Drag-end on a region updates the in-memory :class:`SectionMeta` AND
  the section file of the recording.
- Right-click context-menu actions (rename / delete / split) mutate
  the dataset and its section file, never the study's ``sections.yml``.
- Edits are back after the recording is opened again.

Isolation: the autouse fixture redirects every persistence path
(``gui.persistence.CONFIG_DIR``, the inspector persistence module,
and the global QSettings store) so nothing leaks to the user's real
``~/.rrational/sections.yml``.
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("pytestqt")
pytest.importorskip("pyqtgraph")


@pytest.fixture(autouse=True)
def isolated_settings(qapp, tmp_path, monkeypatch):
    """Match the pattern from test_artifact_persistence.py — every
    persistence layer points inside ``tmp_path`` for the duration of
    the test, so writes never reach the developer's real home dir."""
    from rrational.gui import persistence as gui_persistence
    from rrational.inspector import persistence as inspector_persistence
    from rrational.inspector import results_persistence as rp
    from rrational.inspector import settings

    settings.enable_test_mode(tmp_path)
    inspector_persistence.set_inspector_config_dir(tmp_path)
    monkeypatch.setattr(gui_persistence, "CONFIG_DIR", tmp_path / "gui_config")
    monkeypatch.setattr(
        gui_persistence,
        "SETTINGS_FILE",
        tmp_path / "gui_config" / "settings.yml",
    )
    monkeypatch.setattr(
        gui_persistence, "SECTIONS_FILE", tmp_path / "gui_config" / "sections.yml"
    )
    monkeypatch.setattr(rp, "_DEFAULT_DIR", tmp_path / "inspector_global")
    yield
    inspector_persistence.set_inspector_config_dir(None)


@pytest.fixture
def main_window(qtbot, synthetic_inspector_data):
    """A MainWindow with the 3-section synthetic dataset loaded."""
    from rrational.inspector.main_window import MainWindow

    win = MainWindow()
    win.test_mode = True
    qtbot.addWidget(win)
    win.show()
    qtbot.waitExposed(win)
    win.load_data(synthetic_inspector_data)
    return win


# ----------------------------------------------------------------------
# Default state
# ----------------------------------------------------------------------
def test_default_section_edit_mode_off(main_window):
    """The plot's edit-mode flag must be False on a freshly-built widget
    (no surprise: ``add_section_region`` then spawns non-movable regions)."""
    plot = main_window._browse_tab._plot
    assert plot._section_edit_mode is False
    # Each existing SectionRegion should reflect the flag too.
    for region in plot._section_regions:
        assert region.movable is False


# ----------------------------------------------------------------------
# Toggle propagation
# ----------------------------------------------------------------------
def test_set_section_edit_mode_toggles_movability(main_window):
    """Calling ``set_section_edit_mode(True)`` flips every region's
    movability flag (parent and child handle InfiniteLines)."""
    plot = main_window._browse_tab._plot
    assert plot._section_regions, "synthetic data must have at least 1 section"

    plot.set_section_edit_mode(True)
    assert plot._section_edit_mode is True
    for region in plot._section_regions:
        assert region.movable is True
        # The child InfiniteLines are the actual draggable handles.
        for line in region.lines:
            assert line.movable is True

    plot.set_section_edit_mode(False)
    for region in plot._section_regions:
        assert region.movable is False


# ----------------------------------------------------------------------
# Edits survive reopening and concern one recording only
# ----------------------------------------------------------------------
T0 = 1_700_000_000.0
STUDY = {
    "rest_pre": {"label": "rest_pre", "description": "baseline"},
    "music_block": {"label": "music_block"},
}


@pytest.fixture
def study(tmp_path):
    """The study's shared section definitions; no edit may change them."""
    from rrational.gui.persistence import load_sections, save_sections

    save_sections(STUDY)
    yield
    assert load_sections() == STUDY


def _open(window, name="a.csv", start=T0, bounds=((0, 99), (100, 299))):
    """Open a recording as if its file was read again."""
    from rrational.inspector.data_loader import Dataset, InspectorData, SectionMeta

    t = start + np.arange(300) * 1.0
    names = ["rest_pre", "music_block"]
    data = InspectorData(
        t=t,
        v=np.full(300, 900.0),
        sections=[
            SectionMeta(n, float(t[a]), float(t[b]), b - a + 1)
            for n, (a, b) in zip(names, bounds)
        ],
    )
    window.close_all_datasets()
    window.set_active_dataset(window.add_dataset(Dataset(name=name, data=data)))
    return window._data


def _sections(window, start=T0):
    return [
        (s.name, round(s.t_start - start, 3), round(s.t_end - start, 3), s.beat_count)
        for s in window._data.sections
    ]


def test_moved_edge_survives_reopening(main_window, study):
    _open(main_window)
    plot = main_window._browse_tab._plot
    plot.set_section_edit_mode(True)
    plot._sections_by_label["rest_pre"].setRegion((T0 + 10, T0 + 79))
    edited = [("rest_pre", 10, 79, 70), ("music_block", 100, 299, 200)]
    assert _sections(main_window) == edited

    _open(main_window)

    assert _sections(main_window) == edited
    lo, hi = plot._sections_by_label["rest_pre"].getRegion()
    assert (lo - T0, hi - T0) == pytest.approx((10, 79))


def test_rename_split_and_delete_survive_reopening(main_window, study, monkeypatch):
    from qtpy.QtWidgets import QInputDialog

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("ruhe", True))
    _open(main_window)
    plot = main_window._browse_tab._plot
    plot.sigSectionRenameRequested.emit("rest_pre")
    plot.sigSectionSplitRequested.emit("music_block", T0 + 200)
    plot.sigSectionDeleteRequested.emit("music_block_b")
    edited = [("ruhe", 0, 99, 100), ("music_block_a", 100, 200, 101)]
    assert _sections(main_window) == edited
    tree = main_window._browse_tab._dataset_tree.topLevelItem(0)
    assert tree.childCount() == 2 and tree.child(0).text(0).startswith("ruhe")

    _open(main_window)

    assert _sections(main_window) == edited


def test_other_recordings_keep_their_sections(main_window, study):
    _open(main_window)
    main_window._on_section_delete_requested("rest_pre")

    _open(main_window, name="b.csv")
    assert [s[0] for s in _sections(main_window)] == ["rest_pre", "music_block"]
    _open(main_window, name="a.rrational")
    assert [s[0] for s in _sections(main_window)] == ["rest_pre", "music_block"]


def test_edits_follow_a_recording_without_clock(main_window, study):
    """Its start is the file date, which a copy changes. Sub-second starts also
    check that rounding never drops the beat at the edge."""
    _open(main_window)
    main_window._on_section_edited("rest_pre", T0 + 10, T0 + 79)

    for start in (T0 + 86_400.1234567, T0 + 5.7654321):
        _open(main_window, start=start)
        assert _sections(main_window, start)[0] == ("rest_pre", 10, 79, 70)


def test_edits_are_not_used_when_the_file_has_other_sections(main_window, study):
    _open(main_window)
    main_window._on_section_edited("rest_pre", T0 + 10, T0 + 79)

    _open(main_window, bounds=((0, 49), (50, 299)))

    assert _sections(main_window)[0] == ("rest_pre", 0, 49, 50)
    panel = main_window._browse_tab._preprocessing_panel
    assert "other sections" in panel._section_note.text()


def test_damaged_section_file_is_reported(main_window, study, tmp_path):
    _open(main_window)
    main_window._on_section_delete_requested("rest_pre")
    (path,) = tmp_path.rglob("a_csv_sections.yml")
    path.write_text("sections: [", encoding="utf-8")

    _open(main_window)

    assert len(_sections(main_window)) == 2
    panel = main_window._browse_tab._preprocessing_panel
    assert "could not be read" in panel._section_note.text()


def test_reset_brings_the_file_sections_back(main_window, study, tmp_path):
    _open(main_window)
    panel = main_window._browse_tab._preprocessing_panel
    assert panel._reset_sections_btn.isHidden()
    main_window._on_section_delete_requested("rest_pre")
    main_window._on_section_delete_requested("music_block")
    assert _sections(main_window) == []
    assert not panel._reset_sections_btn.isHidden()

    panel._reset_sections_btn.click()

    original = [("rest_pre", 0, 99, 100), ("music_block", 100, 299, 200)]
    assert _sections(main_window) == original
    assert panel._reset_sections_btn.isHidden()
    assert not list(tmp_path.rglob("a_csv_sections.yml"))
    _open(main_window)
    assert _sections(main_window) == original


def test_redraw_keeps_the_zone_count(main_window, study):
    from rrational.inspector.exclusion_persistence import ExclusionZone

    _open(main_window)
    main_window._browse_tab._plot.add_exclusion_zone(ExclusionZone(T0 + 5, T0 + 9))

    main_window._on_section_delete_requested("music_block")

    assert main_window._info_dock._exclusions_label.text() == "1"


def test_a_section_name_is_used_once(main_window, study, monkeypatch):
    from qtpy.QtWidgets import QInputDialog

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("music_block", True))
    _open(main_window)
    main_window._on_section_rename_requested("rest_pre")
    assert [s[0] for s in _sections(main_window)] == ["rest_pre", "music_block"]


def test_rename_request_cancelled_is_noop(main_window, monkeypatch):
    from qtpy.QtWidgets import QInputDialog

    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("ignored", False))

    plot = main_window._browse_tab._plot
    plot.set_section_edit_mode(True)
    before = [s.name for s in main_window._data.sections]
    plot.sigSectionRenameRequested.emit("rest_pre")
    after = [s.name for s in main_window._data.sections]
    assert before == after


# ----------------------------------------------------------------------
# Split
# ----------------------------------------------------------------------
def test_split_request_creates_two_sections(main_window):
    plot = main_window._browse_tab._plot
    plot.set_section_edit_mode(True)

    target = main_window._data.sections[1]  # "music_block"
    original_total = target.t_end - target.t_start
    midpoint = target.t_start + original_total / 2

    plot.sigSectionSplitRequested.emit(target.name, midpoint)

    names = [s.name for s in main_window._data.sections]
    assert f"{target.name}_a" in names
    assert f"{target.name}_b" in names
    assert target.name not in names

    by_name = {s.name: s for s in main_window._data.sections}
    a = by_name[f"{target.name}_a"]
    b = by_name[f"{target.name}_b"]
    # Boundaries: t_start preserved on _a, t_end preserved on _b,
    # the shared boundary == the snapped midpoint.
    assert a.t_start == pytest.approx(target.t_start, abs=1.5)
    assert b.t_end == pytest.approx(target.t_end, abs=1.5)
    assert a.t_end == pytest.approx(b.t_start, abs=1e-6)


def test_split_outside_section_is_noop(main_window):
    """Splitting at a point that lies outside the section's range
    must leave the dataset unchanged (and not crash)."""
    plot = main_window._browse_tab._plot
    plot.set_section_edit_mode(True)

    target = main_window._data.sections[0]  # "rest_pre"
    bad_t = target.t_end + 9999.0  # well past the section's end
    before = [s.name for s in main_window._data.sections]
    plot.sigSectionSplitRequested.emit(target.name, bad_t)
    after = [s.name for s in main_window._data.sections]
    assert before == after


def test_each_project_has_its_own_edits(main_window, study, tmp_path):
    from rrational.gui.project import ProjectManager
    from rrational.inspector.exclusion_persistence import (
        ExclusionZone,
        load_exclusion_zones,
    )

    first, second = (
        ProjectManager.create_project(tmp_path / name, name) for name in ("A", "B")
    )
    plot = main_window._browse_tab._plot
    main_window.set_active_project(first)
    _open(main_window)
    main_window._on_section_edited("rest_pre", T0 + 10, T0 + 79)
    plot.add_exclusion_zone(ExclusionZone(T0 + 20, T0 + 30))

    main_window.set_active_project(second)

    assert _sections(main_window)[0] == ("rest_pre", 0, 99, 100)
    assert plot._exclusion_zones == []
    plot.add_exclusion_zone(ExclusionZone(T0 + 50, T0 + 60))
    (zone,) = load_exclusion_zones("a", project_path=second.project_path)
    assert zone.start_t == T0 + 50

    main_window.set_active_project(first)

    assert _sections(main_window)[0] == ("rest_pre", 10, 79, 70)
    assert [z.start_t for z in plot._exclusion_zones] == [T0 + 20]


def test_open_folder_skips_event_files(main_window, tmp_path, monkeypatch):
    for name in ("x_RR_1.csv", "x_Events_1.csv", "x_RR_2.csv", "x_Events_2.csv"):
        (tmp_path / "raw" / name).parent.mkdir(exist_ok=True)
        (tmp_path / "raw" / name).touch()
    opened = []
    monkeypatch.setattr(main_window, "open_path", lambda p: opened.append(p.name))

    main_window.open_folder(tmp_path / "raw")

    assert opened == ["x_RR_1.csv", "x_RR_2.csv"]
