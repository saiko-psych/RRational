"""Errors found by clicking through the Inspector with a real mouse.

The tests send Qt mouse events to the plot, so the whole path from the pointer
position to the beat is covered.
"""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("pytestqt")
pytest.importorskip("pyqtgraph")

from qtpy.QtCore import QPoint, QPointF, Qt
from qtpy.QtGui import QWheelEvent
from qtpy.QtWidgets import QApplication, QLabel, QScrollArea


@pytest.fixture(autouse=True)
def isolated_settings(qapp, tmp_path, monkeypatch):
    from rrational.gui import persistence as gui_persistence
    from rrational.inspector import persistence as inspector_persistence
    from rrational.inspector import results_persistence as rp
    from rrational.inspector import settings

    settings.enable_test_mode(tmp_path)
    inspector_persistence.set_inspector_config_dir(tmp_path)
    monkeypatch.setattr(gui_persistence, "CONFIG_DIR", tmp_path / "gui_config")
    monkeypatch.setattr(rp, "_DEFAULT_DIR", tmp_path / "inspector_global")
    yield
    inspector_persistence.set_inspector_config_dir(None)


@pytest.fixture
def window(qtbot):
    """A window with 60 beats; beats 30 and 31 share one whole-second time."""
    from rrational.inspector.data_loader import (
        Dataset,
        EventMeta,
        InspectorData,
        SectionMeta,
    )
    from rrational.inspector.main_window import MainWindow

    win = MainWindow()
    win.test_mode = True
    win.set_ui_layout("mnelab")
    qtbot.addWidget(win)
    win.resize(1366, 740)
    win.show()
    qtbot.waitExposed(win)

    t = 1_700_000_000.0 + np.arange(60, dtype=float)
    t[31:] -= 1.0
    v = 900 + 40 * np.sin(np.arange(60))
    v[30], v[31] = 1000.0, 700.0
    data = InspectorData(
        t=t,
        v=v,
        sections=[SectionMeta(name="s", t_start=t[0], t_end=t[-1], beat_count=60)],
        events=[
            EventMeta(label="Pause Ende", t=t[20]),
            EventMeta(label="Messung Start", t=t[20] + 0.5),
        ],
    )
    win.add_dataset(Dataset(name="demo.csv", data=data))
    win.set_active_dataset(0)
    QApplication.processEvents()
    return win


def _viewport_pos(plot, t: float, v: float) -> QPoint:
    return plot.mapFromScene(plot.getViewBox().mapViewToScene(QPointF(t, v)))


@pytest.mark.parametrize("beat", [30, 31])
def test_click_marks_the_beat_under_the_pointer(window, qtbot, beat):
    plot = window._browse_tab._plot
    plot.set_manual_mark_mode(True)
    pos = _viewport_pos(plot, plot._times[beat], plot._values[beat])

    qtbot.mouseClick(plot.viewport(), Qt.LeftButton, pos=pos)

    assert plot._manual_added_indices == {beat}


def test_click_away_from_the_line_takes_the_nearest_time(window, qtbot):
    plot = window._browse_tab._plot
    plot.set_manual_mark_mode(True)

    pos = _viewport_pos(plot, plot._times[10], 750.0)
    qtbot.mouseClick(plot.viewport(), Qt.LeftButton, pos=pos)

    assert plot._manual_added_indices == {10}


def _turn_wheel(widget, pos: QPoint, delta: int = 120) -> None:
    event = QWheelEvent(
        QPointF(pos),
        QPointF(widget.mapToGlobal(pos)),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


def test_wheel_zooms_time_and_keeps_the_rr_range(window):
    plot = window._browse_tab._plot
    (t0, t1), rr_before = plot.getViewBox().viewRange()

    for _ in range(10):
        _turn_wheel(plot.viewport(), _viewport_pos(plot, plot._times[15], 950.0))

    (z0, z1), rr_after = plot.getViewBox().viewRange()
    assert z1 - z0 < (t1 - t0) / 2
    assert rr_after == pytest.approx(rr_before)


def test_window_fits_a_laptop_screen(window):
    assert window.minimumSizeHint().height() <= 700
    window._browse_tab._preprocessing_panel._toggle_manual_mark.setChecked(True)
    QApplication.processEvents()
    assert window.height() == 740


def test_wheel_over_a_setting_does_not_change_it(window):
    tab = window._analysis_tab
    window._tabs_widget.setCurrentWidget(tab)
    assert tab.findChild(QScrollArea) is not None
    before = tab._mode_combo.currentIndex()

    _turn_wheel(tab._mode_combo, QPoint(5, 5), delta=-120)

    assert tab._mode_combo.currentIndex() == before


def test_info_dock_follows_zones_and_history(window):
    from rrational.inspector.exclusion_persistence import ExclusionZone

    plot = window._browse_tab._plot
    plot.add_exclusion_zone(
        ExclusionZone(start_t=plot._times[5], end_t=plot._times[9], reason="x")
    )

    texts = [label.text() for label in window._info_dock.findChildren(QLabel)]
    assert window._info_dock._exclusions_label.text() == "1"
    assert any("AddExclusionZone" in text for text in texts)


def test_event_labels_do_not_cover_each_other(window, qtbot):
    plot = window._browse_tab._plot
    first, second = plot._event_markers

    def apart():
        boxes = [m.label.sceneBoundingRect() for m in (first, second)]
        assert not boxes[0].intersects(boxes[1])

    qtbot.waitUntil(lambda: apart() is None, timeout=2000)


def test_locked_step_uses_theme_colours(window):
    from rrational.inspector.style.theme import _DARK, _LIGHT, _qss_for

    stepper = window._browse_tab._preprocessing_panel._stepper
    stepper.set_step_states({4: "locked"})
    button = stepper.button_for(4)

    assert button.property("stepLocked") is True
    assert "palette(" not in button.styleSheet()
    for colours in (_DARK, _LIGHT):
        assert 'QPushButton[stepLocked="true"]' in _qss_for(colours)


def test_theme_images_exist():
    import re
    from pathlib import Path

    from rrational.inspector.style.theme import _DARK, _LIGHT, _qss_for

    for colours in (_DARK, _LIGHT):
        images = re.findall(r'url\("([^"]+)"\)', _qss_for(colours))
        assert images and all(Path(p).is_file() for p in images)


def test_section_beat_count_follows_its_edges(window):
    plot = window._browse_tab._plot

    window._on_section_edited("s", plot._times[10], plot._times[19])
    assert window._data.sections[0].beat_count == 10
    tree = window._browse_tab._dataset_tree
    assert "(10 beats" in tree.topLevelItem(0).child(0).text(0)

    window._on_section_split_requested("s", plot._times[14])
    assert [s.beat_count for s in window._data.sections] == [5, 6]


@pytest.mark.parametrize("edit_mode", [True, False])
def test_right_click_on_a_section_opens_its_menu(window, qtbot, monkeypatch, edit_mode):
    from rrational.inspector.graphic_items import SectionRegion

    opened = []
    monkeypatch.setattr(
        SectionRegion, "_show_context_menu", lambda self, pos, t: opened.append(t)
    )
    plot = window._browse_tab._plot
    monkeypatch.setattr(plot.getViewBox(), "raiseContextMenu", lambda ev: None)
    plot.set_section_edit_mode(edit_mode)
    t = plot._times[25]

    qtbot.mouseClick(plot.viewport(), Qt.RightButton, pos=_viewport_pos(plot, t, 950.0))

    assert len(opened) == edit_mode
    if edit_mode:
        assert opened[0] == pytest.approx(t, abs=0.2)
