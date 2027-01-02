"""Scrollable RR-tachogram plot widget built on PyQtGraph.

Renders ONE continuous timeline of RR intervals (ms) against absolute
wall-clock time, with optional overlays:

- ``SectionRegion`` — coloured bands marking named sections
- ``EventMarker`` — vertical lines at event timestamps

A custom ``RRViewBox`` subclass is the hook point for drag-create
gestures (currently used by exclusion-zone creation).

Keyboard model:
    Left  / Right  — pan 25 % of the visible window
    Up    / Down   — zoom out / in
    Home  / End    — jump to first / last 60 s of signal
                     (Home/End live on MainWindow as an eventFilter —
                     QGraphicsView eats them if wired here directly)
    R              — reset view to full recording (``autoRange`` on X)
    1 / 2 / 3      — zoom presets: last 1 min / 10 min / full recording
    A              — request a toggle of annotation mode (parent panel
                     owns the checkbox state; plot only asks)
    E              — request a toggle of exclusion mode (same pattern)

Drag model in annotation mode:
    Left-button drag emits ``plot_range_selected(t0, t1)`` so the panel
    can prompt for a label and pin an :class:`Annotation` at the
    midpoint. A single left click (no meaningful drag width) still
    fires the existing ``plot_clicked(t)`` signal, preserving the
    original click-to-annotate flow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
import pyqtgraph as pg
from qtpy.QtCore import Qt, QTimer, Signal
from qtpy.QtGui import QColor, QKeySequence, QShortcut

from rrational.inspector.exclusion_persistence import ExclusionZone
from rrational.inspector.graphic_items import (
    AnnotationMarker,
    ArtifactOverlay,
    EventMarker,
    ExcludedArtifactOverlay,
    ExclusionRegion,
    ManualArtifactOverlay,
    SectionRegion,
)

# Module-level alias keeps the AnnotationMarker import alive in spite
# of the ruff/black unused-import lint — every reference inside the
# class body is hidden behind ``from __future__ import annotations``
# (string-evaluated type hints), so the linter can't see them.
_AnnotationMarker = AnnotationMarker

if TYPE_CHECKING:
    from rrational.inspector.data_loader import (
        EventMeta,
        InspectorData,
        SectionMeta,
    )

# Re-exported so callers can ``from rrational.inspector.plot_widget
# import ExclusionZone`` without crossing module boundaries — mirrors
# how ``SectionRegion`` / ``EventMarker`` are surfaced here too.
__all__ = ["RRPlotWidget", "ExclusionZone", "ExclusionRegion"]

PAN_FRACTION = 0.25  # fraction of the visible window per Left/Right press
# A click this close to a drawn beat means that beat.
CLICK_RADIUS_PX = 12

ZOOM_FACTOR = 1.25  # multiplicative zoom per Up/Down press
JUMP_WINDOW_S = 60.0  # Home/End viewport size
LINE_COLOR = "#2E86AB"  # matches Scientific theme accent in color_scheme.py
EXCLUSION_COLOR = "#FFA500"  # default; ColorScheme.exclusion overrides
MIN_EXCLUSION_WIDTH_S = 0.5  # ignore microscopic drags (jitter from a click)
# Same threshold for annotation drags — anything narrower is treated as
# a stray click and routed to ``plot_clicked`` instead of the range path.
MIN_ANNOTATION_DRAG_WIDTH_S = 0.5
# Zoom-preset window sizes for the 1 / 2 keys (Key_3 falls back to full
# recording via ``reset_view``). Picked to mirror common HRV windows:
# 1 min (short-term metrics) and 10 min (ultra-short → standard).
PRESET_WINDOW_1_S = 60.0
PRESET_WINDOW_2_S = 600.0

# Distinct colours cycled through section regions / event markers. Picked
# from the matplotlib "tab10" palette for adequate contrast against the
# blue RR-tachogram on a white background.
_SECTION_PALETTE = [
    "#1f77b4",
    "#ff7f0e",
    "#2ca02c",
    "#d62728",
    "#9467bd",
    "#8c564b",
    "#e377c2",
    "#7f7f7f",
    "#bcbd22",
    "#17becf",
]


class RRViewBox(pg.ViewBox):
    """Custom ViewBox — drag-create for exclusion zones.

    When ``exclusion_mode`` is ON (toggled from the PreprocessingPanel
    sidebar), a left-button drag emits ``exclusion_drag_finished(t0, t1)``
    instead of the default pan behaviour. The RRPlotWidget catches the
    signal and materialises a new ``ExclusionRegion``.

    When OFF, every default ``ViewBox`` behaviour (drag-to-pan,
    scroll-zoom, right-click menu) is inherited so users can still
    explore the timeline normally.

    Same architectural choice as mne-qt-browser's ``RawViewBox`` — a
    single override point keeps the rest of the codebase ignorant of
    Qt's event model.
    """

    # (t_start, t_end) of a finished left-drag, in data-coordinate seconds
    exclusion_drag_finished = Signal(float, float)
    # Same payload, but emitted while annotation mode is on. Kept as a
    # distinct signal so the plot widget can route exclusion drags into
    # ExclusionRegion creation and annotation drags into the panel's
    # input-dialog prompt without a mode-tag string.
    annotation_drag_finished = Signal(float, float)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._exclusion_mode = False
        self._annotation_mode = False

    def set_exclusion_mode(self, enabled: bool) -> None:
        self._exclusion_mode = bool(enabled)

    def set_annotation_mode(self, enabled: bool) -> None:
        self._annotation_mode = bool(enabled)

    def wheelEvent(self, ev, axis=None) -> None:  # noqa: N802 — Qt API
        # Over the plot the wheel zooms TIME only, like the Up / Down keys.
        # PyQtGraph's default also shrinks the RR range around the cursor, so
        # the signal left the view after a few steps. Over the RR axis itself
        # (``axis=1``) the wheel still zooms the RR range.
        super().wheelEvent(ev, axis=0 if axis is None else axis)

    def mouseClickEvent(self, ev) -> None:  # noqa: N802 — Qt API
        # Section bands are drawn behind this box, so PyQtGraph offers a click
        # to the box first and the plot menu hid the section menu.
        if ev.button() == Qt.RightButton:
            t = self.mapSceneToView(ev.scenePos()).x()
            for item in self.addedItems:
                if isinstance(item, SectionRegion) and item.is_editable_at(t):
                    item.mouseClickEvent(ev)
                    return
        super().mouseClickEvent(ev)

    def mouseDragEvent(self, ev, axis=None) -> None:  # noqa: N802 — Qt API
        # In exclusion / annotation mode we intercept LEFT-button drags
        # only. Middle / right keep their stock zoom/menu semantics so
        # users still have an escape hatch for navigation.
        intercept = (
            self._exclusion_mode or self._annotation_mode
        ) and ev.button() == Qt.LeftButton
        if not intercept:
            # Pan along time only; the rubber-band zoom needs ``axis=None``.
            if axis is None and self.state["mouseMode"] == pg.ViewBox.PanMode:
                axis = 0
            return super().mouseDragEvent(ev, axis=axis)
        ev.accept()
        if ev.isFinish():
            start_scene = ev.buttonDownScenePos()
            end_scene = ev.scenePos()
            t0 = float(self.mapSceneToView(start_scene).x())
            t1 = float(self.mapSceneToView(end_scene).x())
            if t0 > t1:
                t0, t1 = t1, t0
            # Exclusion takes precedence — both modes ON is an
            # accidental state the user can resolve by un-ticking one.
            if self._exclusion_mode:
                self.exclusion_drag_finished.emit(t0, t1)
            else:
                self.annotation_drag_finished.emit(t0, t1)


class RRPlotWidget(pg.PlotWidget):
    """A pan/zoom-able plot of one RR signal vs absolute time, with overlays."""

    # Emitted whenever the mouse moves over the plot AND data is loaded.
    # (t = seconds-since-epoch, v = interpolated RR ms; v is NaN if the
    # cursor is over a gap between sections.)
    cursor_moved = Signal(float, float)
    # Emitted when the mouse leaves the plot region — readout should clear.
    cursor_left = Signal()
    # Emitted after a successful manual mark / unmark click. The payload
    # is the beat-index touched and a short string action tag
    # ("add" | "remove_manual" | "exclude_algo" | "include_algo").
    # PreprocessingPanel listens to auto-save + update the undo stack.
    manual_artifact_changed = Signal(int, str)
    # Emitted after any zone create/edit/delete so the PreprocessingPanel
    # can refresh its sidebar list + auto-save to disk.
    exclusion_zones_changed = Signal()
    # Emitted when the user left-clicks on an empty part of the plot AND
    # annotation mode is enabled. Carries the data-coords X position
    # (t, seconds-since-epoch).
    plot_clicked = Signal(float)
    # Emitted on right-click of an AnnotationMarker so the panel can pop
    # an edit / delete menu without coupling to QInfiniteLine.
    annotation_context = Signal(object, object)  # (AnnotationMarker, QPoint)
    # Emitted when a left-drag finishes in annotation mode AND has a
    # meaningful width (>= ``MIN_ANNOTATION_DRAG_WIDTH_S``). Carries the
    # ordered range ``(t0, t1)`` in seconds-since-epoch. The panel pops
    # an input dialog and pins an Annotation at the midpoint.
    plot_range_selected = Signal(float, float)
    # Asks the MainWindow to toggle a mode owned by the panel
    # (currently "annotation" or "exclusion"). The plot fires this from
    # keyboard shortcuts so checkbox state stays in lockstep with the
    # underlying ViewBox flags — the panel's checkbox is the single
    # source of truth.
    mode_toggle_requested = Signal(str)
    # Transient status-bar message request. Payload: (text, ms_timeout).
    # Routed through a signal so the plot stays ignorant of QMainWindow.
    status_message_requested = Signal(str, int)

    # Section editing signals. Emitted by SectionRegion handles after a
    # drag finishes or a context-menu action is chosen. MainWindow
    # connects these to mutate the active dataset's SectionMeta + save
    # it for this recording (section_persistence).
    sigSectionEdited = Signal(str, float, float)  # label, new_t_start, new_t_end
    sigSectionRenameRequested = Signal(str)
    sigSectionDeleteRequested = Signal(str)
    sigSectionSplitRequested = Signal(str, float)  # label, cursor_t

    def __init__(self, parent=None) -> None:
        super().__init__(parent, viewBox=RRViewBox())
        # Flag controlling whether NEW SectionRegions spawn in edit
        # mode. Toggled by MainWindow via ``set_section_edit_mode``.
        # When True, each newly-added region accepts edge drags + right-
        # click context menu (rename / delete / split).
        self._section_edit_mode: bool = False

        # X-axis is a DateAxis so the user sees real wall-clock time, not
        # epoch milliseconds. PyQtGraph's built-in DateAxisItem handles
        # tick formatting at every zoom level.
        date_axis = pg.DateAxisItem(orientation="bottom")
        self.setAxisItems({"bottom": date_axis})

        # Y-axis: RR in ms. Disable PyQtGraph's autoSIPrefix — RR values
        # cluster around 800 ms, which the SI auto-formatter would
        # otherwise relabel as "0.8 kms" (kiloseconds). That unit just
        # doesn't exist in HRV literature; we keep it plain ms.
        self.setLabel("left", "RR interval", units="ms")
        self.getAxis("left").enableAutoSIPrefix(False)
        self.setLabel("bottom", "Time")
        self.showGrid(x=True, y=True, alpha=0.25)

        # Single persistent PlotDataItem — never recreated, just .setData()'d.
        # Avoids the QGraphicsLayout memory leaks PyQtGraph has on
        # PySide6 ≥ 6.5 (mne-qt-browser issues #136/#82).
        # Speed knobs:
        #   - clipToView: only paint visible X-range
        #   - autoDownsample/peak: keep min/max so artifact spikes survive
        #   - connect="finite": NaN samples in the timeline break the line
        #     (used for inter-section gaps from data_loader)
        # skipFiniteCheck is OFF because connect="finite" requires the
        # finite check to know where to break.
        # Cluster A1 — penWidth 1.5 reads noticeably crisper than 1px on
        # HiDPI displays without bleeding into a fat "marker pen" look.
        # Matches mne_qt_browser's default trace width.
        self._curve = pg.PlotDataItem(
            pen=pg.mkPen(LINE_COLOR, width=1.5),
            connect="finite",
            clipToView=True,
            autoDownsample=True,
            downsampleMethod="peak",
        )
        self.addItem(self._curve)

        # Tachogram values are always positive — clamp the lower Y bound so
        # accidental vertical pan can't show negative ms.
        self.getViewBox().setLimits(yMin=0)

        # Data cache — used by the QShortcut handlers below.
        self._times: np.ndarray | None = None
        self._values: np.ndarray | None = None

        # Overlay containers. Lists keep strong Python refs to every
        # item; without these, PySide6 garbage-collects them and the
        # plot ends up with "wrapped C++ object deleted" errors
        # (mne-qt-browser issue #82).
        self._section_regions: list[SectionRegion] = []
        self._event_markers: list[EventMarker] = []
        # Coalesces bursts of range changes into one label layout.
        self._label_timer = QTimer(self)
        self._label_timer.setSingleShot(True)
        self._label_timer.setInterval(0)
        self._label_timer.timeout.connect(self._stagger_event_labels)
        self.getViewBox().sigRangeChanged.connect(lambda *_: self._label_timer.start())
        self.getViewBox().sigResized.connect(lambda *_: self._label_timer.start())
        self._sections_by_label: dict[str, SectionRegion] = {}

        # Artifact overlay — one ScatterPlotItem holds every artifact
        # dot for the current dataset; ``set_artifacts`` replaces the
        # whole point set, so re-detection doesn't stack stale dots.
        self._artifact_overlay = ArtifactOverlay()
        self._artifact_overlay.setVisible(False)
        self.addItem(self._artifact_overlay)

        # Manual-mark mode (MNE-LAB-style).
        # ``_manual_added_indices`` are beat-indices the user clicked to
        # ADD as artifacts; ``_manual_removed_indices`` are algorithm-
        # detected indices the user clicked to exclude from analysis.
        # The disjoint sets keep the click logic simple - there's no
        # state where the same index is in both.
        self._manual_added_indices: set[int] = set()
        self._manual_removed_indices: set[int] = set()
        # Latest algorithm-detected indices (cached so the click handler
        # can decide between "click on algo dot" vs "click on free
        # beat"). Updated by ``set_artifacts``.
        self._algorithm_indices: set[int] = set()
        self._manual_overlay = ManualArtifactOverlay()
        self._manual_overlay.setVisible(False)
        self.addItem(self._manual_overlay)
        self._excluded_overlay = ExcludedArtifactOverlay()
        self._excluded_overlay.setVisible(False)
        self.addItem(self._excluded_overlay)
        # Flipped by PreprocessingPanel.manual-mark checkbox.
        self._manual_mark_mode = False
        # Click tolerance - within this many seconds of a beat, a click
        # snaps to that beat. 2 s matches the resting RR period at the
        # low end (bradycardia ~30 bpm) so single-beat snapping always
        # works on real recordings.
        self._click_tolerance_s = 2.0

        # Annotation overlays. ``_annotation_markers`` keeps strong
        # Python refs so PySide6 doesn't garbage-collect the InfiniteLine
        # items out from under the scene.
        self._annotation_markers: list[AnnotationMarker] = []
        self._annotation_mode = False
        # Scene-level click signal is connected once below alongside the
        # sigMouseMoved hookup — keep ordering centralized.

        # Focus is required for mouse-wheel zoom to feel responsive even
        # before the user has clicked into the plot.
        self.setFocusPolicy(Qt.StrongFocus)

        # ------------------------------------------------------------------
        # Keyboard shortcuts for arrow keys live on the plot widget itself.
        # Home/End are registered separately at MainWindow level with an
        # eventFilter — QGraphicsView (PlotWidget's parent class) eats
        # Home/End for its own scroll-area handling, so a shortcut hung
        # off this widget never fires for those two keys.
        # ------------------------------------------------------------------
        self._make_shortcut(QKeySequence(Qt.Key_Left), self.pan_left)
        self._make_shortcut(QKeySequence(Qt.Key_Right), self.pan_right)
        self._make_shortcut(QKeySequence(Qt.Key_Up), self.zoom_out)
        self._make_shortcut(QKeySequence(Qt.Key_Down), self.zoom_in)
        # R / 1 / 2 / 3 mirror MNE-Python's plot_raw zoom helpers — R
        # resets to full extent, 1 / 2 / 3 are window-size presets
        # picked for short-term HRV review.
        self._make_shortcut(QKeySequence(Qt.Key_R), self.reset_view)
        self._make_shortcut(
            QKeySequence(Qt.Key_1), lambda: self.zoom_last_seconds(PRESET_WINDOW_1_S)
        )
        self._make_shortcut(
            QKeySequence(Qt.Key_2), lambda: self.zoom_last_seconds(PRESET_WINDOW_2_S)
        )
        self._make_shortcut(QKeySequence(Qt.Key_3), self.reset_view)
        # A / E ask the panel (via MainWindow) to flip the matching
        # checkbox so the ViewBox flag + checkbox state never drift.
        self._make_shortcut(
            QKeySequence(Qt.Key_A),
            lambda: self.mode_toggle_requested.emit("annotation"),
        )
        self._make_shortcut(
            QKeySequence(Qt.Key_E),
            lambda: self.mode_toggle_requested.emit("exclusion"),
        )
        # Cluster A7 — MNE-Python keyboard aliases. Users coming from
        # mne_qt_browser/mnelab expect these to "just work". They don't
        # collide with the RRational-specific R/1/2/3/A/E set.
        #   z: zen mode  (toggle HUD + crosshair off for distraction-free)
        #   h: HUD toggle (data-cursor readout on/off)
        #   c: crosshair toggle (cursor-following vertical line on/off)
        self._make_shortcut(QKeySequence(Qt.Key_Z), self._toggle_zen_mode)
        self._make_shortcut(
            QKeySequence(Qt.Key_H),
            lambda: self.set_hud_visible(not self._hud_enabled),
        )
        self._make_shortcut(
            QKeySequence(Qt.Key_C),
            lambda: self.set_crosshair_visible(not self._crosshair_enabled),
        )

        # ----- Crosshair ----------------------------------------------------
        # Vertical InfiniteLine that tracks the cursor X position. Cluster
        # A2/A3 — default ENABLED so first-launch users see the data-cursor
        # without having to discover the View menu toggle. The MainWindow's
        # View > Crosshair toggle still gates visibility on demand.
        # Pen sized to track the curve weight (width 1.5) so it reads as
        # "part of the plot frame" rather than a chunky overlay.
        self._crosshair = pg.InfiniteLine(
            angle=90,
            pen=pg.mkPen(QColor(232, 161, 58, 140), width=1, style=Qt.DashLine),
            movable=False,
        )
        self._crosshair.setZValue(20)
        self._crosshair.setVisible(False)
        self.addItem(self._crosshair)
        self._crosshair_enabled = True  # A3 — on by default

        # ----- Heads-Up Display (Cluster A2) --------------------------------
        # Persistent overlay top-right showing t / RR / HR / window# under
        # the cursor. mne_qt_browser SignalProxy-pattern (rate-limited
        # mouse-move handler). The TextItem is anchored to the upper-right
        # corner of the visible ViewBox range via setPos in the move
        # handler, so it stays "stuck" while the user pans/zooms.
        self._hud = pg.TextItem(
            anchor=(1.0, 0.0),
            color=QColor("#eaecef"),
            fill=QColor(26, 29, 34, 220),
            border=pg.mkPen(QColor(232, 161, 58, 90), width=1),
        )
        self._hud.setZValue(30)
        self._hud.setVisible(False)
        self.addItem(self._hud, ignoreBounds=True)
        self._hud_enabled = True
        self._hud_html_template = (
            '<div style="font-family: Consolas, monospace; font-size: 11px;'
            ' padding: 4px 8px; line-height: 1.4;">'
            '<span style="color:#a8adb5;">t&nbsp;&nbsp;</span> {t}<br>'
            '<span style="color:#a8adb5;">RR&nbsp;</span> '
            '<span style="color:#e8a13a;">{rr}&nbsp;ms</span><br>'
            '<span style="color:#a8adb5;">HR&nbsp;</span> {hr}&nbsp;bpm'
            "</div>"
        )

        # The PyQtGraph scene exposes a mouse-moved signal that gives us
        # pixel coordinates; we'll convert to data coords in the handler.
        self.scene().sigMouseMoved.connect(self._on_scene_mouse_moved)
        # Left-clicks land here in manual-mark mode.
        self.scene().sigMouseClicked.connect(self._on_scene_mouse_clicked)

        # ----- Exclusion zones ----------------------------------------------
        # ``_exclusion_zones`` is the model: a list of dataclasses kept in
        # lock-step with the on-plot ExclusionRegion widgets in
        # ``_exclusion_regions``. Same array index => same zone. Selection
        # tracks the currently-active region so Delete-key / context-menu
        # actions know which one to mutate.
        self._exclusion_zones: list[ExclusionZone] = []
        self._exclusion_regions: list[ExclusionRegion] = []
        self._exclusion_color: QColor = QColor(EXCLUSION_COLOR)
        self._selected_exclusion_idx: int | None = None
        self.getViewBox().exclusion_drag_finished.connect(
            self._on_exclusion_drag_finished
        )
        self.getViewBox().annotation_drag_finished.connect(
            self._on_annotation_drag_finished
        )
        # Delete-key shortcut removes the currently-selected zone.
        self._make_shortcut(
            QKeySequence(Qt.Key_Delete), self._delete_selected_exclusion
        )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _make_shortcut(self, key_seq: QKeySequence, slot) -> QShortcut:
        sc = QShortcut(key_seq, self)
        # Round 25 — was Qt.WindowShortcut, which made A / E / R / 1 / 2
        # / 3 / Z / H / C / Delete fire from ANY tab. A user typing into
        # the Analysis tab's text fields would silently flip the Browse
        # plot's annotation/exclusion mode every time they pressed "a"
        # or "e". WidgetWithChildrenShortcut scopes activation to the
        # plot widget or its focus chain, so typing in other tabs no
        # longer hijacks plot state.
        sc.setContext(Qt.WidgetWithChildrenShortcut)
        sc.activated.connect(slot)
        return sc

    def _x_window(self) -> tuple[float, float, float]:
        x_lo, x_hi = self.getViewBox().viewRange()[0]
        return x_lo, x_hi, x_hi - x_lo

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def set_data(self, data: "InspectorData") -> None:
        """Replace the displayed timeline.

        Clears any previously-added section/event overlays — the caller
        (MainWindow) is responsible for re-adding them after ``set_data``,
        because the colour assignment depends on per-application state
        the widget doesn't track.
        """
        self.clear_overlays()

        if len(data.t) == 0:
            self._curve.clear()
            self._times = None
            self._values = None
            return

        self._times = data.t
        self._values = data.v
        self._curve.setData(data.t, data.v)

        # Initial view: show the WHOLE recording. The continuous-timeline
        # UX is built around the user picking out structure visually
        # (sections, events) at a glance, then zooming into the bit they
        # want via sidebar click or Home/End. mne-qt-browser does the
        # same on first load (`_pg_figure.py: _onload_data_finished`).
        t0, t1 = data.t_start, data.t_end
        self.setXRange(t0, t1, padding=0.02)
        self.enableAutoRange(axis="y")

    # ------------------------------------------------------------------
    # Overlay API
    # ------------------------------------------------------------------
    def add_section_region(
        self, meta: "SectionMeta", color: QColor | None = None
    ) -> SectionRegion:
        """Add a coloured band for one section. Returns the created item.

        The region is spawned with ``editable=self._section_edit_mode``
        so it honours whatever section-edit toggle is currently active,
        and the snap_fn is installed so drags snap to the nearest beat
        in the active dataset. The four ``sig*Requested`` signals from
        the region are forwarded onto the widget-level signals so
        MainWindow can connect once at construction.
        """
        if color is None:
            color = self._color_for_index(len(self._section_regions))
        region = SectionRegion(
            meta.t_start,
            meta.t_end,
            meta.name,
            color,
            editable=self._section_edit_mode,
        )
        region.set_snap_function(self._snap_to_beat)
        # Forward the region's drag-end + context-menu signals onto the
        # widget level. ``label`` is captured by default-argument so the
        # closure binds the CURRENT region's label rather than a name
        # that may change after rename.
        region.sigRegionChangeFinished.connect(
            lambda r=region: self._on_region_drag_finished(r)
        )
        region.sigRenameRequested.connect(self.sigSectionRenameRequested)
        region.sigDeleteRequested.connect(self.sigSectionDeleteRequested)
        region.sigSplitRequested.connect(self.sigSectionSplitRequested)
        self.addItem(region)
        self._section_regions.append(region)
        self._sections_by_label[meta.name] = region
        return region

    # ------------------------------------------------------------------
    # Section edit mode + snap helper + forwarding
    # ------------------------------------------------------------------
    def set_section_edit_mode(self, enabled: bool) -> None:
        """Toggle edit mode for every existing section region.

        When ``True``, region edges become draggable and right-click opens
        a context menu (rename / split / delete). New regions created via
        ``add_section_region`` after this call will also spawn in the
        requested mode.
        """
        self._section_edit_mode = bool(enabled)
        for region in self._section_regions:
            region.set_editable(self._section_edit_mode)
            region.set_snap_function(self._snap_to_beat)

    def _snap_to_beat(self, t: float) -> float:
        """Snap ``t`` (seconds-since-epoch) to the nearest beat timestamp.

        Returns ``t`` unchanged if no data is loaded. Ignores NaN samples
        (inter-section gaps), so a drag that lands inside a gap snaps to
        the closest real beat on either side instead of disappearing.
        """
        if self._times is None or len(self._times) == 0:
            return float(t)
        finite_mask = np.isfinite(self._times)
        finite_times = self._times[finite_mask]
        if len(finite_times) == 0:
            return float(t)
        idx = int(np.searchsorted(finite_times, t))
        # Choose the closer of finite_times[idx-1] and finite_times[idx].
        if idx <= 0:
            return float(finite_times[0])
        if idx >= len(finite_times):
            return float(finite_times[-1])
        before = finite_times[idx - 1]
        after = finite_times[idx]
        return float(before if (t - before) <= (after - t) else after)

    def _on_region_drag_finished(self, region: SectionRegion) -> None:
        """Emit ``sigSectionEdited`` with the region's CURRENT label + bounds.

        We read ``region.section_label`` rather than a captured value so
        a rename in between drags still emits under the correct label.
        """
        if not self._section_edit_mode:
            return
        lo, hi = region.getRegion()
        self.sigSectionEdited.emit(region.section_label, float(lo), float(hi))

    def add_event_marker(
        self, meta: "EventMeta", color: QColor | None = None
    ) -> EventMarker:
        """Add a vertical event line at ``meta.t``. Returns the created item."""
        if color is None:
            # Round 30 — theme-neutral fallback (text_secondary dark value);
            # reads on BOTH light and dark theme backgrounds at >=4.5:1.
            # Previous #444444 was invisible on the dark bg_surface (#232830).
            color = QColor("#a8adb5")
        marker = EventMarker(meta.t, meta.label, color)
        self.addItem(marker)
        self._event_markers.append(marker)
        self._label_timer.start()
        return marker

    def _stagger_event_labels(self) -> None:
        """Move event labels that would cover each other to a lower row."""
        height = self.getViewBox().height()
        x_lo, x_hi = self.getViewBox().viewRange()[0]
        shown = [m for m in self._event_markers if x_lo <= m.value() <= x_hi]
        if height <= 0 or not shown:
            return
        row_ends: list[float] = []  # right edge of the last label in each row
        for marker in sorted(shown, key=lambda m: m.value()):
            box = marker.label.sceneBoundingRect()
            for row, end in enumerate(row_ends):
                if box.left() > end:
                    break
            else:
                row = len(row_ends)
                row_ends.append(0.0)
            row_ends[row] = box.right()
            step = (box.height() + 2) / height
            marker.label.setPosition(max(0.05, 0.95 - row * step))

    def set_sections_visible(self, visible: bool) -> None:
        """Show or hide every SectionRegion band without dropping them."""
        for r in self._section_regions:
            r.setVisible(visible)

    def set_events_visible(self, visible: bool) -> None:
        """Show or hide every EventMarker line without dropping them."""
        for m in self._event_markers:
            m.setVisible(visible)

    def set_grid_visible(self, visible: bool) -> None:
        """Toggle the X+Y gridlines."""
        self.showGrid(x=visible, y=visible, alpha=0.25 if visible else 0)

    def set_artifacts(self, indices: np.ndarray) -> None:
        """Mark the supplied array indices as artifacts on the plot.

        Reads the (t, v) of each index from the data cache; pass an
        empty array to clear the overlay (or use ``clear_artifacts``).
        """
        # Keep a Python-set cache so click handler can answer "is this
        # index an algorithm artifact?" in O(1).
        self._algorithm_indices = {int(i) for i in indices} if len(indices) else set()
        if self._times is None or len(indices) == 0:
            self._artifact_overlay.clear_points()
            return
        self._artifact_overlay.setVisible(True)
        # Draws the detected beats too, without those the user unmarked.
        self._refresh_manual_overlays()

    def clear_artifacts(self) -> None:
        self._artifact_overlay.clear_points()
        self._artifact_overlay.setVisible(False)
        self._algorithm_indices = set()
        self._manual_added_indices.clear()
        self._manual_removed_indices.clear()
        self._refresh_manual_overlays()

    def set_artifacts_visible(self, visible: bool) -> None:
        """Toggle visibility of artifact overlay without dropping points."""
        self._artifact_overlay.setVisible(visible)
        # The manual + excluded overlays follow the same toggle — they
        # belong to the same "artifact markers" concept from the user's
        # perspective. Keeping one master switch keeps the UI simple.
        self._manual_overlay.setVisible(visible and bool(self._manual_added_indices))
        self._excluded_overlay.setVisible(
            visible and bool(self._manual_removed_indices)
        )

    # ------------------------------------------------------------------
    # Manual artifact marking (MNE-LAB-style)
    # ------------------------------------------------------------------
    def set_manual_mark_mode(self, enabled: bool) -> None:
        """Enable/disable click-to-mark interaction on the plot.

        When enabled, the ViewBox's default left-click "set range" is
        suppressed so a single click adds (or toggles) an artifact at
        the nearest beat. When disabled, left-click behaves normally.
        """
        self._manual_mark_mode = bool(enabled)

    def manual_mark_mode(self) -> bool:
        return self._manual_mark_mode

    def set_manual_artifact_indices(
        self,
        added: set[int] | list[int] | None = None,
        removed: set[int] | list[int] | None = None,
    ) -> None:
        """Programmatic API used by the panel for restore / undo / redo.

        Replaces the manual-added / excluded sets wholesale and refreshes
        the overlays. Does NOT emit ``manual_artifact_changed`` — callers
        already know what they did.
        """
        if added is not None:
            self._manual_added_indices = {int(i) for i in added}
        if removed is not None:
            self._manual_removed_indices = {int(i) for i in removed}
        self._refresh_manual_overlays()

    def manual_added_indices(self) -> set[int]:
        return set(self._manual_added_indices)

    def manual_removed_indices(self) -> set[int]:
        return set(self._manual_removed_indices)

    def _refresh_manual_overlays(self) -> None:
        """Re-paint the artifact, manual and excluded overlays from the sets."""
        if self._times is None:
            self._manual_overlay.clear_points()
            self._excluded_overlay.clear_points()
            return

        n = len(self._times)
        added_valid = sorted(i for i in self._manual_added_indices if 0 <= i < n)
        removed_valid = sorted(i for i in self._manual_removed_indices if 0 <= i < n)
        # An unmarked beat shows only the hollow grey ring; the filled dot
        # beneath would shine through and look as if nothing had happened.
        detected = sorted(
            i
            for i in self._algorithm_indices - self._manual_removed_indices
            if 0 <= i < n
        )
        self._artifact_overlay.set_points(
            self._times[detected].tolist(), self._values[detected].tolist()
        )
        if added_valid:
            ts = self._times[added_valid].tolist()
            vs = self._values[added_valid].tolist()
            self._manual_overlay.set_points(ts, vs)
            self._manual_overlay.setVisible(self._artifact_overlay.isVisible())
        else:
            self._manual_overlay.clear_points()
            self._manual_overlay.setVisible(False)

        if removed_valid:
            ts = self._times[removed_valid].tolist()
            vs = self._values[removed_valid].tolist()
            self._excluded_overlay.set_points(ts, vs)
            self._excluded_overlay.setVisible(self._artifact_overlay.isVisible())
        else:
            self._excluded_overlay.clear_points()
            self._excluded_overlay.setVisible(False)

    def _nearest_finite_beat(self, t_click: float) -> int | None:
        """Return the index of the finite beat closest to ``t_click``.

        ``None`` if the click is further than ``_click_tolerance_s`` from
        every finite beat (i.e. landed in a NaN gap or off the data
        range entirely).
        """
        if self._times is None or len(self._times) == 0:
            return None
        finite_mask = np.isfinite(self._times) & np.isfinite(self._values)
        if not np.any(finite_mask):
            return None
        finite_positions = np.nonzero(finite_mask)[0]
        finite_times = self._times[finite_positions]
        # Binary search for the bracketing beats and compare distances.
        ins = int(np.searchsorted(finite_times, t_click))
        candidates = []
        if ins < len(finite_times):
            candidates.append(int(finite_positions[ins]))
        if ins > 0:
            candidates.append(int(finite_positions[ins - 1]))
        if not candidates:
            return None
        best = min(candidates, key=lambda idx: abs(self._times[idx] - t_click))
        if abs(self._times[best] - t_click) > self._click_tolerance_s:
            return None
        return best

    def _beat_at_click(self, t_click: float, v_click: float) -> int | None:
        """Return the beat the user pointed at with a click at (time, RR).

        A beat drawn within ``CLICK_RADIUS_PX`` of the pointer wins. Time
        alone cannot decide this: zoomed out, many beats share one pixel
        column, and HRV Logger stores whole seconds, so two short beats often
        carry the same time. Away from every beat the nearest one in time is
        taken, and RR decides between beats with the same time.
        """
        nearest = self._nearest_finite_beat(t_click)
        if nearest is None:
            return None
        px_t, px_v = self.getViewBox().viewPixelSize()
        if px_t > 0 and px_v > 0:
            dist = np.hypot(
                (self._times - t_click) / px_t, (self._values - v_click) / px_v
            )
            dist[~np.isfinite(dist)] = np.inf
            hit = int(np.argmin(dist))
            if dist[hit] <= CLICK_RADIUS_PX:
                return hit
        same_time = np.nonzero(
            (self._times == self._times[nearest]) & np.isfinite(self._values)
        )[0]
        return int(same_time[np.argmin(np.abs(self._values[same_time] - v_click))])

    def _on_scene_mouse_clicked(self, ev) -> None:
        """Route scene clicks into manual-mark or annotation handlers.

        Left-click in manual-mark mode toggles an artifact at the
        nearest beat. Left-click in annotation mode emits
        ``plot_clicked(t)`` so the panel can open the new-annotation
        dialog; right-click on an existing AnnotationMarker emits
        ``annotation_context(marker, screen_pos)`` for an edit / delete
        menu. Outside both modes the default ViewBox behaviour (pan,
        right-click context menu) is left untouched.
        """
        if self._times is None:
            return
        vb = self.getViewBox()
        scene_pos = ev.scenePos()
        if not self.sceneBoundingRect().contains(scene_pos):
            return
        data_pos = vb.mapSceneToView(scene_pos)
        t_click = float(data_pos.x())

        # Right-click on an annotation marker fires the context signal
        # so the panel can pop edit / delete options.
        if ev.button() == Qt.RightButton:
            marker = self._marker_under(t_click)
            if marker is not None:
                ev.accept()
                screen_pos = ev.screenPos() if hasattr(ev, "screenPos") else None
                self.annotation_context.emit(marker, screen_pos)
            return

        if ev.button() != Qt.LeftButton:
            return

        # Manual-mark mode click → toggle artifact at nearest beat.
        if self._manual_mark_mode:
            idx = self._beat_at_click(t_click, float(data_pos.y()))
            if idx is None:
                return
            # Eating the event prevents the ViewBox from also interpreting
            # this click as the start of a rubber-band rectangle select.
            ev.accept()
            action = self._toggle_manual_at(idx)
            if action is not None:
                self.manual_artifact_changed.emit(int(idx), action)
            return

        # Annotation-mode click → emit plot_clicked for the panel.
        if self._annotation_mode:
            ev.accept()
            self.plot_clicked.emit(t_click)

    def _toggle_manual_at(self, idx: int) -> str | None:
        """State-machine for a click on beat ``idx``. Returns the action tag.

        Rules (in order):
        1. Click on a manual-added → REMOVE it from added (undo a prior add)
        2. Click on a manual-removed (excluded algo) → REINSTATE algo
        3. Click on an algorithm artifact → EXCLUDE it
        4. Click on a free beat → ADD as manual artifact
        """
        if idx in self._manual_added_indices:
            self._manual_added_indices.discard(idx)
            self._refresh_manual_overlays()
            return "remove_manual"
        if idx in self._manual_removed_indices:
            self._manual_removed_indices.discard(idx)
            self._refresh_manual_overlays()
            return "include_algo"
        if idx in self._algorithm_indices:
            self._manual_removed_indices.add(idx)
            self._refresh_manual_overlays()
            return "exclude_algo"
        self._manual_added_indices.add(idx)
        self._refresh_manual_overlays()
        return "add"

    # ------------------------------------------------------------------
    # Exclusion zones API
    # ------------------------------------------------------------------
    def set_exclusion_mode(self, enabled: bool) -> None:
        """Toggle drag-to-create exclusion mode on the underlying ViewBox.

        When ON, the next left-click-drag becomes a new ``ExclusionRegion``;
        when OFF, default pan behaviour is restored.
        """
        vb = self.getViewBox()
        if hasattr(vb, "set_exclusion_mode"):
            vb.set_exclusion_mode(enabled)

    def add_exclusion_zone(
        self, zone: ExclusionZone, *, emit: bool = True
    ) -> ExclusionRegion:
        """Materialise ``zone`` as an on-plot region and stash both.

        ``emit`` toggles the ``exclusion_zones_changed`` notification —
        callers loading from disk use ``emit=False`` so auto-restore
        doesn't immediately re-fire an auto-save loop.
        """
        region = ExclusionRegion(
            zone.start_t, zone.end_t, zone.reason, self._exclusion_color
        )
        # Keep the model in sync as the user drags the region edges; this
        # also doubles as selection (last-interacted region is "selected"
        # for the Delete shortcut). PyQtGraph's LinearRegionItem does not
        # expose a click signal, so we hijack the interaction signals.
        region.sigRegionChangeFinished.connect(
            lambda _r, z=zone, reg=region: self._on_region_edited(z, reg)
        )
        region.sigRegionChanged.connect(
            lambda _r, reg=region: self._on_region_clicked(reg)
        )
        self.addItem(region)
        self._exclusion_zones.append(zone)
        self._exclusion_regions.append(region)
        if emit:
            self.exclusion_zones_changed.emit()
        return region

    def remove_exclusion_zone(self, index: int) -> None:
        """Delete the zone at ``index`` (model + view + selection)."""
        if not (0 <= index < len(self._exclusion_zones)):
            return
        region = self._exclusion_regions.pop(index)
        self._exclusion_zones.pop(index)
        self.removeItem(region)
        if self._selected_exclusion_idx == index:
            self._selected_exclusion_idx = None
        elif (
            self._selected_exclusion_idx is not None
            and self._selected_exclusion_idx > index
        ):
            self._selected_exclusion_idx -= 1
        self.exclusion_zones_changed.emit()

    def clear_exclusion_zones(self) -> None:
        """Drop every zone (used on dataset switch before auto-restore)."""
        for region in self._exclusion_regions:
            self.removeItem(region)
        self._exclusion_zones.clear()
        self._exclusion_regions.clear()
        self._selected_exclusion_idx = None
        # No emit on clear — switching datasets is internal bookkeeping.

    def update_exclusion_reason(self, index: int, reason: str) -> None:
        """Edit the ``reason`` of the zone at ``index`` (auto-save will fire)."""
        if not (0 <= index < len(self._exclusion_zones)):
            return
        self._exclusion_zones[index].reason = str(reason or "")
        self._exclusion_regions[index].reason = self._exclusion_zones[index].reason
        self.exclusion_zones_changed.emit()

    def _on_exclusion_drag_finished(self, t0: float, t1: float) -> None:
        """Handle a finished left-button drag in exclusion mode."""
        if abs(t1 - t0) < MIN_EXCLUSION_WIDTH_S:
            return
        zone = ExclusionZone(
            start_t=float(t0),
            end_t=float(t1),
            start_beat_idx=self._beat_idx_for_time(t0),
            end_beat_idx=self._beat_idx_for_time(t1),
        )
        self.add_exclusion_zone(zone)

    def _on_annotation_drag_finished(self, t0: float, t1: float) -> None:
        """Re-emit a meaningful annotation drag as ``plot_range_selected``.

        Microscopic drags (jitter from a near-click) are dropped so the
        scene-level click handler can still fire ``plot_clicked`` for the
        original point-annotation flow.
        """
        if abs(t1 - t0) < MIN_ANNOTATION_DRAG_WIDTH_S:
            return
        self.plot_range_selected.emit(float(t0), float(t1))

    def _on_region_edited(self, zone: ExclusionZone, region: ExclusionRegion) -> None:
        """Sync model.start_t/end_t after a drag-edit of an existing region."""
        lo, hi = region.getRegion()
        zone.start_t = float(min(lo, hi))
        zone.end_t = float(max(lo, hi))
        zone.start_beat_idx = self._beat_idx_for_time(zone.start_t)
        zone.end_beat_idx = self._beat_idx_for_time(zone.end_t)
        self.exclusion_zones_changed.emit()

    def _on_region_clicked(self, region: ExclusionRegion) -> None:
        """Click-to-select bookkeeping for Delete-key / context-menu ops."""
        try:
            self._selected_exclusion_idx = self._exclusion_regions.index(region)
        except ValueError:
            self._selected_exclusion_idx = None

    def _delete_selected_exclusion(self) -> None:
        """Bound to the Delete shortcut — drops the currently-selected zone."""
        if self._selected_exclusion_idx is None:
            return
        self.remove_exclusion_zone(self._selected_exclusion_idx)

    def _beat_idx_for_time(self, t: float) -> int | None:
        """Return the nearest beat index to ``t`` for provenance, or None.

        Best-effort: when no data is loaded or ``t`` falls outside the
        recording, returns None so persistence stores None rather than
        a misleading clamped value.
        """
        if self._times is None or len(self._times) == 0:
            return None
        finite = np.isfinite(self._times)
        if not np.any(finite):
            return None
        ts = self._times
        if t < ts[finite][0] or t > ts[finite][-1]:
            return None
        return int(np.searchsorted(ts, t))

    # ------------------------------------------------------------------
    # Free-text annotations
    # ------------------------------------------------------------------
    def set_annotation_mode(self, enabled: bool) -> None:
        """Toggle whether left-clicks / drags on the plot fire annotation signals.

        A click still emits ``plot_clicked(t)`` (existing point-annotation
        flow); a drag wider than ``MIN_ANNOTATION_DRAG_WIDTH_S`` emits
        ``plot_range_selected(t0, t1)`` instead so the panel can pin the
        annotation at the midpoint of the dragged range.
        """
        self._annotation_mode = bool(enabled)
        vb = self.getViewBox()
        if hasattr(vb, "set_annotation_mode"):
            vb.set_annotation_mode(enabled)

    def is_annotation_mode(self) -> bool:
        return self._annotation_mode

    def add_annotation_marker(self, t: float, text: str) -> AnnotationMarker:
        """Render one annotation as a vertical line + label. Returns the item."""
        marker = AnnotationMarker(t=t, text=text)
        self.addItem(marker)
        self._annotation_markers.append(marker)
        return marker

    def remove_annotation_marker(self, marker: AnnotationMarker) -> None:
        """Pop a marker from the overlay container + scene."""
        if marker in self._annotation_markers:
            self._annotation_markers.remove(marker)
        try:
            self.removeItem(marker)
        except (RuntimeError, ValueError):  # pragma: no cover - defensive
            pass

    def clear_annotation_markers(self) -> None:
        """Drop every annotation overlay (e.g. on dataset switch)."""
        for m in list(self._annotation_markers):
            try:
                self.removeItem(m)
            except (RuntimeError, ValueError):  # pragma: no cover - defensive
                pass
        self._annotation_markers.clear()

    def annotation_markers(self) -> list[AnnotationMarker]:
        return list(self._annotation_markers)

    def _marker_under(self, t_click: float) -> AnnotationMarker | None:
        """Return the nearest annotation marker within 1% of viewport width."""
        if not self._annotation_markers:
            return None
        x_lo, x_hi, _ = self._x_window()
        tolerance = max(1e-6, (x_hi - x_lo) * 0.01)
        best: tuple[float, AnnotationMarker] | None = None
        for m in self._annotation_markers:
            d = abs(m.annotation_t - t_click)
            if d <= tolerance and (best is None or d < best[0]):
                best = (d, m)
        return best[1] if best is not None else None

    def set_crosshair_visible(self, visible: bool) -> None:
        """Enable / disable the cursor-tracking crosshair."""
        self._crosshair_enabled = visible
        self._crosshair.setVisible(False)  # hidden until next mouse move

    def set_hud_visible(self, visible: bool) -> None:
        """Enable / disable the HUD readout (Cluster A2)."""
        self._hud_enabled = bool(visible)
        if not self._hud_enabled:
            self._hud.setVisible(False)

    def _toggle_zen_mode(self) -> None:
        """Distraction-free toggle (Cluster A7).

        Z-key shortcut. When either HUD or crosshair is on, turns both
        off. When both are off, turns both back on. Mirrors the
        mne_qt_browser "z = clean view" mental model.
        """
        zen = self._hud_enabled or self._crosshair_enabled
        self.set_hud_visible(not zen)
        self.set_crosshair_visible(not zen)

    def _on_scene_mouse_moved(self, scene_pos) -> None:
        """Map cursor scene pos → data coords, update crosshair + HUD + signal."""
        if self._times is None:
            return
        vb = self.getViewBox()
        if not self.sceneBoundingRect().contains(scene_pos):
            self._crosshair.setVisible(False)
            self._hud.setVisible(False)
            self.cursor_left.emit()
            return
        data_pos = vb.mapSceneToView(scene_pos)
        t_cursor = data_pos.x()
        v_cursor = self._value_at(t_cursor)
        if self._crosshair_enabled:
            self._crosshair.setPos(t_cursor)
            self._crosshair.setVisible(True)
        if self._hud_enabled:
            self._update_hud(t_cursor, v_cursor)
        self.cursor_moved.emit(t_cursor, v_cursor)

    def _update_hud(self, t_cursor: float, v_cursor: float) -> None:
        """Reposition + refresh the HUD top-right of the visible ViewBox.

        Anchored to the upper-right of the current view range (not the
        widget) so it tracks pan/zoom without overlaying axis ticks.
        """
        import math
        from datetime import datetime as _dt

        try:
            t_label = _dt.fromtimestamp(t_cursor).strftime("%H:%M:%S")
        except (ValueError, OSError, OverflowError):
            t_label = f"{t_cursor:.1f}s"
        if math.isnan(v_cursor):
            rr_label, hr_label = "—", "—"
        else:
            rr_label = f"{v_cursor:.0f}"
            hr_label = f"{60000.0 / v_cursor:.1f}" if v_cursor > 0 else "—"

        self._hud.setHtml(
            self._hud_html_template.format(t=t_label, rr=rr_label, hr=hr_label)
        )
        (x_lo, x_hi), (y_lo, y_hi) = self.getViewBox().viewRange()
        # Slight inset (1% of range) keeps the HUD off the very edge.
        self._hud.setPos(x_hi - (x_hi - x_lo) * 0.01, y_hi - (y_hi - y_lo) * 0.01)
        self._hud.setVisible(True)

    def _value_at(self, t_cursor: float) -> float:
        """Linearly-interpolated RR value at ``t_cursor``.

        Returns NaN if the cursor sits in a between-section gap (where
        the NaN sample placed by ``data_loader`` lives) or outside the
        loaded range. The MainWindow status-bar formatter uses NaN as
        the "show a dash" sentinel.
        """
        t = self._times
        if t is None or len(t) == 0:
            return float("nan")
        if t_cursor < t[0] or t_cursor > t[-1]:
            return float("nan")
        # np.interp ignores NaN in the y array — propagate NaN ourselves
        # so the readout honestly shows "no data here" over a gap.
        finite = np.isfinite(self._values)
        if not np.any(finite):
            return float("nan")
        # Find the nearest finite samples on either side; if the cursor
        # lies between two NaN samples, the closest samples themselves
        # will be NaN and we want to report NaN.
        idx = int(np.searchsorted(t, t_cursor))
        # Check the neighbours we'd use for interpolation
        lo = max(0, idx - 1)
        hi = min(len(t) - 1, idx)
        if not (finite[lo] and finite[hi]):
            return float("nan")
        return float(
            np.interp(t_cursor, [t[lo], t[hi]], [self._values[lo], self._values[hi]])
        )

    def clear_overlays(self) -> None:
        """Remove every section region, event marker, and artifact dot."""
        for r in self._section_regions:
            self.removeItem(r)
        for m in self._event_markers:
            self.removeItem(m)
        self._section_regions.clear()
        self._event_markers.clear()
        self._sections_by_label.clear()
        self.clear_artifacts()
        # Dataset switch must also drop the previous file's exclusion
        # zones; the PreprocessingPanel is responsible for re-loading the
        # next dataset's zones from disk.
        self.clear_exclusion_zones()
        # Annotations are per-dataset; dropping overlays on dataset
        # switch wipes the old ones so the panel can re-add the new
        # dataset's markers from disk without dupes.
        self.clear_annotation_markers()

    def highlight_section(self, label: str | None) -> None:
        """Boost the band alpha for one section, dim the rest.

        Passing ``None`` clears all highlighting. Called by MainWindow
        when the user picks a different section in the sidebar.
        """
        for name, region in self._sections_by_label.items():
            region.set_highlighted(name == label)

    def apply_theme_mode(self, mode: str) -> None:
        """Round 33 (S2) — re-skin this LIVE plot's canvas + axes to ``mode``.

        ``app.set_plot_theme`` only updates PyQtGraph's GLOBAL default, which
        applies to newly-created plots — an already-constructed widget keeps
        its dark canvas under a light UI on a runtime theme switch. This
        updates the live widget so the canvas + axes follow the theme. The RR
        line, artifact dots and section bands are ColorScheme-driven (see
        :meth:`set_color_scheme`) and already read on both backgrounds, so we
        only touch the canvas + axis pens here.
        """
        bg, fg = ("#f8f6f1", "#1f2228") if mode == "light" else ("#1a1d22", "#eaecef")
        self.setBackground(bg)
        plot_item = self.getPlotItem()
        if plot_item is not None:
            for ax_name in ("left", "bottom", "top", "right"):
                ax = plot_item.getAxis(ax_name)
                if ax is not None:
                    ax.setPen(fg)
                    ax.setTextPen(fg)

    def set_color_scheme(self, scheme) -> None:
        """Re-skin every existing plot element from ``scheme``.

        Iterates the live curve, artifact overlay, section regions and
        event markers and asks each to re-paint with the matching colour
        from the :class:`~rrational.gui.color_scheme.ColorScheme`.
        Items added AFTER this call still use their own constructor
        colours — :meth:`add_section_region` / :meth:`add_event_marker`
        callers should stash the current scheme and re-apply if needed.
        """
        from rrational.gui.color_scheme import ColorScheme  # noqa: F401

        # RR curve pen
        self._curve.setPen(pg.mkPen(scheme.rr_line, width=1))
        # Artifact dots
        self._artifact_overlay.apply_color(QColor(scheme.artifact))
        # Manual + excluded overlays share the artifact colour
        self._manual_overlay.apply_color(QColor(scheme.artifact))
        self._excluded_overlay.apply_color(QColor(scheme.artifact))
        # Section bands
        fill = QColor(scheme.section_border)
        border = QColor(scheme.section_border)
        for region in self._section_regions:
            region.apply_colors(fill, border)
        # Event markers
        evt_color = QColor(scheme.event_marker)
        for marker in self._event_markers:
            marker.apply_color(evt_color)
        # Exclusion zones — store the colour so future zones inherit it,
        # then re-skin every existing region.
        excl_color = QColor(getattr(scheme, "exclusion", EXCLUSION_COLOR))
        self._exclusion_color = excl_color
        for region in self._exclusion_regions:
            region.apply_color(excl_color)

    def zoom_to_range(
        self, t_start: float, t_end: float, padding_frac: float = 0.05
    ) -> None:
        """Zoom the X-axis to ``[t_start, t_end]`` with a small margin."""
        pad = (t_end - t_start) * padding_frac
        self.getViewBox().setXRange(t_start - pad, t_end + pad, padding=0)

    @staticmethod
    def _color_for_index(idx: int) -> QColor:
        return QColor(_SECTION_PALETTE[idx % len(_SECTION_PALETTE)])

    # ------------------------------------------------------------------
    # Pan / zoom / jump — public so MainWindow's toolbar buttons and the
    # global eventFilter can invoke them.
    # ------------------------------------------------------------------
    def pan_left(self) -> None:
        x_lo, x_hi, width = self._x_window()
        shift = width * PAN_FRACTION
        self.getViewBox().setXRange(x_lo - shift, x_hi - shift, padding=0)

    def pan_right(self) -> None:
        x_lo, x_hi, width = self._x_window()
        shift = width * PAN_FRACTION
        self.getViewBox().setXRange(x_lo + shift, x_hi + shift, padding=0)

    def zoom_out(self) -> None:
        x_lo, x_hi, width = self._x_window()
        extra = width * (ZOOM_FACTOR - 1) / 2
        self.getViewBox().setXRange(x_lo - extra, x_hi + extra, padding=0)

    def zoom_in(self) -> None:
        x_lo, x_hi, width = self._x_window()
        shrink = width * (1 - 1 / ZOOM_FACTOR) / 2
        self.getViewBox().setXRange(x_lo + shrink, x_hi - shrink, padding=0)

    def jump_start(self) -> None:
        """Jump viewport to the first ``JUMP_WINDOW_S`` seconds.

        Fixed-window semantics — not "preserve current width" — so the
        action is visibly distinct from "show everything", which would
        otherwise be a no-op when the user is already fully zoomed out.
        """
        if self._times is None:
            return
        # First non-NaN timestamp (NaN samples mark inter-section gaps).
        finite = np.isfinite(self._times)
        t = self._times[finite]
        end = min(t[0] + JUMP_WINDOW_S, t[-1])
        self.getViewBox().setXRange(t[0], end, padding=0)

    def jump_end(self) -> None:
        """Jump viewport to the last ``JUMP_WINDOW_S`` seconds."""
        if self._times is None:
            return
        finite = np.isfinite(self._times)
        t = self._times[finite]
        start = max(t[-1] - JUMP_WINDOW_S, t[0])
        self.getViewBox().setXRange(start, t[-1], padding=0)

    def reset_view(self) -> None:
        """Zoom out to the full data range on X (Y is left to autorange).

        Bound to the ``R`` and ``3`` shortcuts. No-op when no data is
        loaded — the status-bar message keeps the user informed instead
        of silently doing nothing.
        """
        if self._times is None or len(self._times) == 0:
            self.status_message_requested.emit("Reset view: no file loaded", 2000)
            return
        finite = np.isfinite(self._times)
        t = self._times[finite]
        if len(t) == 0:
            return
        self.getViewBox().setXRange(float(t[0]), float(t[-1]), padding=0.02)
        self.enableAutoRange(axis="y")
        self.status_message_requested.emit("View reset to full recording", 1500)

    def zoom_last_seconds(self, seconds: float) -> None:
        """Show the last ``seconds`` of the recording as the viewport.

        Bound to the ``1`` / ``2`` shortcuts (60 s and 600 s). Anchored
        to the end of the recording — matches the MNE convention where
        the most recent data is what the user typically wants to review.
        """
        if self._times is None or len(self._times) == 0:
            self.status_message_requested.emit("Zoom preset: no file loaded", 2000)
            return
        finite = np.isfinite(self._times)
        t = self._times[finite]
        if len(t) == 0:
            return
        end = float(t[-1])
        start = max(float(t[0]), end - float(seconds))
        self.getViewBox().setXRange(start, end, padding=0)
        self.status_message_requested.emit(f"Zoomed to last {int(seconds)} s", 1500)
