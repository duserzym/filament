"""The cycle plot wall: one plot per selected function against cycle number (SPEC F6, F8).

Each :class:`CyclePlot` shows one function of the current analysis:

* grey dash-dot block separators, excluded blocks tinted MistyRose;
* the mean line and the SE, 1σ and 2σ bands of the included cycles; for a
  ratio in geometric mode the bands are exp(mean ln r ± k·s), as the
  statistics are taken on ln r;
* used cycles filled, excluded cycles hollow red, invalid cycles grey crosses;
* selected cycles ringed;
* cycles a previewed rule would reject marked with an amber square (the
  preview never changes the analysis; see :mod:`rawtims_gui.rules_panel`).

Mouse (sculpting, as Tripoli's): a click toggles the nearest cycle, a left drag
draws a box that toggles the cycles inside, ⌘/Ctrl-click adds or removes a
cycle from the selection and ⇧-drag selects a box. The right button opens a
menu with the block toggle. In the scrolling wall the wheel scrolls; ⌘/Ctrl +
wheel zooms the plot (UX rule 2, plots inside a scrolling page).

The plots never change the analysis themselves: they emit requests that the
window turns into :class:`rawtims.analysis.Analysis` operations, so every
edit is in the history.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims import stats as _stats
from rawtims.analysis import Analysis
from rawtims.mapping import ElementMapping, MappedRatio, ratio_stats
from rawtims_gui.diagnostic_data import DisplayOptions, reciprocal
from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.studio.theme import ThemeSpec, active_theme, theme_color
from rawtims_gui.studio.widgets import RoundedPlotWidget

PLOT_MIN_HEIGHT = 168
PLOT_MAX_HEIGHT = 340
COLUMN_MIN_WIDTH = 290
CLICK_RADIUS_PX = 10
# Visual size is independent of the sculpting click target.
CYCLE_POINT_SIZE_PX = 4.5
SELECT_MODIFIERS = QtCore.Qt.KeyboardModifier.ControlModifier | QtCore.Qt.KeyboardModifier.MetaModifier


def preview_color(theme: ThemeSpec | None = None) -> str:
    return plot_palette(theme).preview


def style_plot_axes(widget, theme: ThemeSpec | None = None, *, text_color=None) -> None:
    """Share review-plot fonts and pens, including the axis title colour."""
    palette = plot_palette(theme)
    font = QtGui.QFont(widget.font())
    font.setPointSizeF(8.5)
    for name in ('left', 'bottom'):
        axis = widget.getPlotItem().getAxis(name)
        axis.setPen(pg.mkPen(palette.axisLine))
        axis.setTextPen(pg.mkPen(text_color or palette.axisText))
        axis.setTickFont(font)
        axis.setLabel(text=axis.labelText, units=axis.labelUnits, unitPrefix=axis.labelUnitPrefix,
                      unitPower=axis.unitPower, siPrefixEnableRanges=axis.getSIPrefixEnableRanges(),
                      **{**axis.labelStyle, 'color': text_color or palette.axisText})


def direct_mapping(mapping: ElementMapping | None, key: str) -> MappedRatio | None:
    """The contract ratio a function supplies directly (not inverted), if any."""
    if mapping is None:
        return None
    for mapped in mapping.ratios.values():
        if mapped.key == key and not mapped.inverted:
            return mapped
    return None


def plot_stats(analysis: Analysis, mapping: ElementMapping | None, key: str) -> _stats.Stats:
    """Statistics shown for a plotted function: ratio statistics for a mapped one, else the function's own."""
    mapped = direct_mapping(mapping, key)
    if mapped is not None:
        return ratio_stats(analysis, mapped)
    return analysis.stats(key)


def is_ratio_scale(analysis: Analysis, mapping: ElementMapping | None, key: str) -> bool:
    return analysis.function(key).is_ratio or direct_mapping(mapping, key) is not None


def format_number(value: float, digits: int = 7) -> str:
    if value is None or not math.isfinite(value):
        return "–"
    return f"{value:.{digits}g}"


class SculptViewBox(pg.ViewBox):
    """A view box whose left button sculpts (click, box) instead of panning."""

    navigation_mode = "review"

    resetRequested = QtCore.Signal()
    sigPointClicked = QtCore.Signal(object, object)  # view QPointF, modifiers
    sigBoxDrawn = QtCore.Signal(object, object)  # view QRectF, modifiers
    sigContextRequested = QtCore.Signal(object, object)  # view QPointF, screen QPoint

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._drag_box = None
        self._drag_timer = QtCore.QTimer(self)
        self._drag_timer.setSingleShot(True)
        self._drag_timer.setInterval(16)
        self._drag_timer.timeout.connect(self._flush_drag_box)

    def _flush_drag_box(self):
        if self._drag_box is not None:
            self.updateScaleBox(*self._drag_box)
            self._drag_box = None

    def mouseClickEvent(self, ev):
        if ev.double() and ev.button() == QtCore.Qt.MouseButton.LeftButton:
            self.resetRequested.emit()
            ev.accept()
            return
        if self.navigation_mode != "review":
            super().mouseClickEvent(ev)
            return
        if ev.button() == QtCore.Qt.MouseButton.LeftButton:
            ev.accept()
            self.sigPointClicked.emit(self.mapSceneToView(ev.scenePos()), ev.modifiers())
        elif ev.button() == QtCore.Qt.MouseButton.RightButton:
            ev.accept()
            self.sigContextRequested.emit(self.mapSceneToView(ev.scenePos()), ev.screenPos().toPoint())
        else:
            super().mouseClickEvent(ev)

    def mouseDragEvent(self, ev, axis=None):
        if self.navigation_mode != "review" or ev.button() != QtCore.Qt.MouseButton.LeftButton or axis is not None:
            super().mouseDragEvent(ev, axis)
            return
        ev.accept()
        start = ev.buttonDownPos(ev.button())
        if ev.isFinish():
            self._drag_timer.stop()
            self._drag_box = None
            self.rbScaleBox.hide()
            rect = self.childGroup.mapRectFromParent(QtCore.QRectF(pg.Point(start), pg.Point(ev.pos())))
            self.sigBoxDrawn.emit(rect.normalized(), ev.modifiers())
        else:
            self._drag_box = (pg.Point(start), pg.Point(ev.pos()))
            if not self._drag_timer.isActive():
                self._drag_timer.start()


def _quiet(item: QtWidgets.QGraphicsItem) -> None:
    """Make a decoration ignore the mouse so clicks reach the view box."""
    item.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
    item.setAcceptHoverEvents(False)
    for line in getattr(item, "lines", ()):
        line.setAcceptedMouseButtons(QtCore.Qt.MouseButton.NoButton)
        line.setAcceptHoverEvents(False)


@dataclass
class PlotState:
    """What a plot draws; the window builds it and the plot only reads it."""

    analysis: Analysis
    mapping: ElementMapping | None
    log_ratio: bool
    selection: frozenset[int]
    preview: Mapping[str, frozenset[int]] = field(default_factory=dict)  # function key -> rows a rule would reject
    fit_all: bool = False
    display: DisplayOptions = field(default_factory=DisplayOptions)


class CyclePlot(RoundedPlotWidget):
    """One function against cycle number."""

    toggleRequested = QtCore.Signal(str, list)  # key, rows
    selectRequested = QtCore.Signal(str, list, bool)  # key, rows, additive
    blockToggleRequested = QtCore.Signal(str, int)  # key, row in the block
    focused = QtCore.Signal(str)
    cycleHovered = QtCore.Signal(object)

    def __init__(self, key: str, parent: QtWidgets.QWidget | None = None) -> None:
        self.view_box = SculptViewBox()
        super().__init__(parent, viewBox=self.view_box)
        self.key = key
        self.rows_shown = np.zeros(0, dtype=int)
        self.x_shown = np.zeros(0)
        self.y_shown = np.zeros(0)
        self.y_display = np.zeros(0)
        self._effective = np.zeros(0, dtype=bool)
        self._invalid = np.zeros(0, dtype=bool)
        self._values = np.zeros(0)
        self._fit_all = False
        self.selected_rows: frozenset[int] = frozenset()
        self.preview_rows: frozenset[int] = frozenset()
        self.title_text = ""
        self._log = False
        self.log_override = None
        self.invert_override = None
        self.point_color = None
        self.point_size = CYCLE_POINT_SIZE_PX
        self._frozen_stats = None
        self._frozen_inverse_stats = None
        self._freeze_active = False
        self._ratio_scale = False
        self._decorations: list[QtWidgets.QGraphicsItem] = []
        self._block = np.zeros(0, dtype=int)
        self._cycles = np.zeros(0)
        self.setMinimumHeight(PLOT_MIN_HEIGHT)
        self.setMinimumWidth(160)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        item = self.getPlotItem()
        item.titleLabel.setAttr("justify", "left")
        item.hideButtons()
        item.setMenuEnabled(False)
        item.getAxis("left").setWidth(62)
        # Qt invalidates this raster cache on tick, theme or geometry changes.
        # Replaying long vector tick labels otherwise dominates a mask edit.
        for name in ('left', 'bottom'):
            item.getAxis(name).setCacheMode(QtWidgets.QGraphicsItem.CacheMode.DeviceCoordinateCache)
        self.points = pg.ScatterPlotItem(pxMode=True)
        self.points.setZValue(10)
        self.pinned_points = pg.ScatterPlotItem(pxMode=True, size=CYCLE_POINT_SIZE_PX * (10 / 6), hoverable=True,
                                               tip=lambda x, y, data: data)
        self.pinned_points.setZValue(13)
        self.ring = pg.ScatterPlotItem(pxMode=True, symbol="s", size=13)
        self.ring.setZValue(11)
        self.preview_points = pg.ScatterPlotItem(pxMode=True, symbol="s", size=12)
        self.preview_points.setZValue(12)
        item.addItem(self.points)
        item.addItem(self.pinned_points, ignoreBounds=True)
        item.addItem(self.ring)
        item.addItem(self.preview_points)
        for scatter in (self.points, self.pinned_points):
            scatter.sigClicked.connect(lambda _item, _points, ev: self._on_click(
                self.view_box.mapSceneToView(ev.scenePos()), ev.modifiers()))
        _quiet(self.ring)
        _quiet(self.preview_points)
        self.view_box.resetRequested.connect(self.reset_view)
        self.view_box.sigPointClicked.connect(self._on_click)
        self.view_box.sigBoxDrawn.connect(self._on_box)
        self.view_box.sigContextRequested.connect(self._on_context)
        self.view_box.sigRangeChanged.connect(self._update_pins)
        self.hover_guide = pg.InfiniteLine(angle=90, movable=False)
        self.hover_guide.setZValue(5)
        _quiet(self.hover_guide)
        item.addItem(self.hover_guide, ignoreBounds=True)
        self.hover_guide.hide()
        self.scene().sigMouseMoved.connect(self._hover_cycle)
        self.apply_theme()
        from rawtims_gui.studio.splitters import RasterResizePreview
        self.resize_preview = RasterResizePreview(self)

    def _hover_cycle(self, scene_pos):
        cycle = None
        if self.rows_shown.size and self.view_box.sceneBoundingRect().contains(scene_pos):
            x = self.view_box.mapSceneToView(scene_pos).x()
            row = self.rows_shown[np.argmin(abs(self.x_shown - x))]
            cycle = float(self._state.analysis.run.cycle[row])
        self.cycleHovered.emit(cycle)

    def leaveEvent(self, event):
        self.cycleHovered.emit(None)
        super().leaveEvent(event)

    def set_hover_cycle(self, cycle):
        self.hover_guide.setVisible(cycle is not None)
        if cycle is not None:
            rows = np.flatnonzero(self._state.analysis.run.cycle == cycle)
            if rows.size and rows[0] not in self.rows_shown:
                self.hover_guide.hide()
                return
            self.hover_guide.setValue(self._cycles[rows[0]] if rows.size else cycle)

    # -------------------------------------------------------------- style
    def apply_theme(self, theme: ThemeSpec | None = None) -> None:
        theme = theme or active_theme()
        plot = plot_palette(theme)
        self.setBackground(plot.background)
        self.view_box.setBorder(pg.mkPen(plot.frame, width=1))
        self.view_box.rbScaleBox.setBrush(pg.mkBrush(theme_color(plot.blockSelecting)))
        self.view_box.rbScaleBox.setPen(pg.mkPen(plot.selection))
        self.hover_guide.setPen(pg.mkPen(theme_color(plot.hoverGuide), width=1))
        item = self.getPlotItem()
        style_plot_axes(self, theme)
        item.showGrid(x=False, y=True, alpha=0.25)
        self.ring.setPen(pg.mkPen(plot.selection, width=2))
        self.ring.setBrush(pg.mkBrush(None))
        self.preview_points.setPen(pg.mkPen(preview_color(theme), width=2))
        self.preview_points.setBrush(pg.mkBrush(None))
        self.pinned_points.setPen(pg.mkPen(plot.excluded, width=1.2))
        self.pinned_points.setBrush(pg.mkBrush(None))

    # --------------------------------------------------------------- data
    def update_state(self, state: PlotState, *, rebuild: bool = False) -> None:
        """Redraw points, bands and title from the analysis (``rebuild`` also resets the axes)."""
        theme = active_theme()
        plot = plot_palette(theme)
        analysis = state.analysis
        column = analysis.index(self.key)
        run = analysis.run
        self._state = state
        self._inverted = state.display.inverted if self.invert_override is None else self.invert_override
        values = reciprocal(analysis.values[:, column]) if self._inverted else analysis.values[:, column]
        self._inverse_stats = None
        if self._inverted or state.display.frozen:
            self._inverse_stats = _stats.function_stats(
                reciprocal(analysis.values[:, column]), analysis.included_for(self.key),
                is_ratio=is_ratio_scale(analysis, state.mapping, self.key), ratio_mode=analysis.settings.stat_mode)
        if not state.display.frozen:
            self._frozen_stats = None
            self._frozen_inverse_stats = None
        if state.display.frozen and not self._freeze_active:
            self._frozen_stats = plot_stats(analysis, state.mapping, self.key)
            self._frozen_inverse_stats = self._inverse_stats
        self._freeze_active = state.display.frozen
        self._block = run.block
        effective_all = analysis.included_for(self.key)
        visible = effective_all | analysis.invalid[:, column] if state.display.rejected == "HIDE" else np.ones(run.n_cycles, dtype=bool)
        self._cycles = np.cumsum(visible).astype(float) if state.display.rejected == "HIDE" else run.cycle.astype(float)
        self._ratio_scale = is_ratio_scale(analysis, state.mapping, self.key)
        log = (state.log_ratio if self.log_override is None else self.log_override) and self._ratio_scale
        rebuild = rebuild or log != self._log
        self._log = log
        if log:
            with np.errstate(divide="ignore", invalid="ignore"):
                y = np.where(values > 0, np.log(np.where(values > 0, values, 1.0)), np.nan)
        else:
            y = values.astype(float)
        shown = np.isfinite(y) & visible
        effective = analysis.included_for(self.key)[shown]
        invalid = analysis.invalid[:, column][shown]
        same_points = (not rebuild and getattr(self, '_point_theme', None) == theme.name
                       and np.array_equal(y[shown], self.y_shown)
                       and np.array_equal(self._cycles[shown], self.x_shown))
        drawn = getattr(self, '_drawn_effective', self._effective)
        changed = np.flatnonzero((effective != drawn) | (invalid != self._invalid)) if same_points else None
        # Preview, selection and theme redraws must preserve a user's wheel zoom.
        fit_all = state.display.rejected == "INCLUDE" or (state.display.rejected == "Pinned" and state.fit_all)
        refit = (rebuild or fit_all != self._fit_all
                 or not np.array_equal(y[shown], self.y_shown)
                 or not np.array_equal(self._cycles[shown], self.x_shown)
                 or getattr(self, '_rejected_mode', None) != state.display.rejected
                 or not np.array_equal(effective, drawn)
                 or not np.array_equal(invalid, self._invalid))
        self.rows_shown = np.flatnonzero(shown)
        self.x_shown = self._cycles[shown]
        self.y_shown = y[shown]
        self.y_display = self.y_shown.copy()
        self._values = values[shown].copy()
        self._effective = effective.copy()
        self._drawn_effective = effective.copy()
        self._invalid = invalid.copy()
        self._fit_all = fit_all
        self._rejected_mode = state.display.rejected
        style_signature = (theme.name, self.point_color, self.point_size)
        if getattr(self, '_style_signature', None) != style_signature:
            same_points = False
            indices = None
            # Opaque hollow centres hide the bands beneath excluded squares.
            self._point_styles = (pg.mkBrush(self.point_color or plot.included), pg.mkBrush(plot.background), pg.mkBrush(None),
                                  pg.mkPen(plot.excluded, width=1.2), pg.mkPen(plot.invalid, width=1.4),
                                  pg.mkPen(plot.pointHalo, width=1))
            self._style_signature = style_signature
            self._point_theme = theme.name
        used_brush, hollow_brush, empty_brush, bad_pen, grey, halo_pen = self._point_styles
        brushes, pens, symbols, sizes = [], [], [], []
        indices = changed if same_points else range(len(effective))
        for index in indices:
            used, bad = effective[index], invalid[index]
            if bad:
                brushes.append(empty_brush)
                pens.append(grey)
                symbols.append("x")
                sizes.append(7)
            elif used:
                brushes.append(used_brush)
                pens.append(halo_pen)
                symbols.append("s")
                sizes.append(self.point_size)
            else:
                brushes.append(hollow_brush)
                pens.append(bad_pen)
                symbols.append("s")
                sizes.append(self.point_size)
        if same_points:
            if len(indices):
                spots = self.points.points()
                for index, brush, pen, symbol, size in zip(indices, brushes, pens, symbols, sizes):
                    spot = spots[index]
                    spot.setBrush(brush)
                    spot.setPen(pen)
                    if spot.symbol() != symbol:
                        spot.setSymbol(symbol)
                    if spot.size() != size:
                        spot.setSize(size)
        else:
            self.points.setData(x=self.x_shown, y=self.y_shown, brush=brushes, pen=pens, symbol=symbols, size=sizes)
            self._point_theme = theme.name
        self._draw_decorations(state, theme, log)
        self.set_selection(state.selection)
        self.set_preview(state.preview.get(self.key, frozenset()))
        stats = self.display_stats()
        name = analysis.function(self.key).name
        name = f"1/({name}) [display inverse]" if self._inverted else name
        label = f"ln({name})" if log else name
        if math.isfinite(stats.mean):
            detail = f"{format_number(stats.mean)} ± {format_number(stats.se_pct, 3)} %"
        else:
            detail = "no usable cycles"
        if not state.display.stats:
            detail = ""
        if state.display.frozen:
            detail = "Frozen statistics · " + detail
        self.title_text = f"{label}   {detail}"
        self.setToolTip(f"{label}: mean {detail} (1σ SE of the mean), {stats.n_used} of {stats.n_total} cycles used")
        if not getattr(self, 'external_title', False):
            self.getPlotItem().setTitle(
                f"<span style='color:{plot.text}; font-weight:600'>{_html(label)}</span>"
                f"<span style='color:{plot.muted}'>&nbsp;&nbsp;&nbsp;{_html(detail)}</span>",
                size="9pt",
            )
        # A long title must not widen the plot past its widget: let it clip at the right.
        title = self.getPlotItem().titleLabel
        title.setMinimumWidth(0)
        title.setMaximumWidth(max(10, self.width() - 20))
        if refit:
            self.reset_view()
        self._update_pins()

    def display_stats(self):
        if self._inverted:
            return self._frozen_inverse_stats or self._inverse_stats
        return self._frozen_stats or plot_stats(self._state.analysis, self._state.mapping, self.key)

    def transform_stat(self, value):
        if self._inverted:
            value = 1 / value if value else float('nan')
        return self.stat_position(value)

    def stat_position(self, value):
        return math.log(value) if self._log and value > 0 else (float('nan') if self._log else value)

    def zoom_block(self, block):
        rows = np.isin(self.rows_shown, np.flatnonzero(self._block == block))
        if rows.any():
            self.setXRange(float(self.x_shown[rows].min()) - 1, float(self.x_shown[rows].max()) + 1, padding=0)
            values = self.y_shown[rows]
            values = values[values != 0]
            if values.size:
                lo, hi = float(values.min()), float(values.max())
                margin = (hi-lo)*.05 if hi > lo else max(abs(lo)*.05, .01)
                self.setYRange(lo-margin, hi+margin, padding=0)

    def toggle_inverse(self):
        self.invert_override = not self._inverted
        self.update_state(self._state, rebuild=True)
        wall = getattr(self.window(), 'plot_wall', None)
        if wall:
            for card in getattr(wall, 'cards', []):
                if card.plot is self:
                    card.refresh(self._state)

    def reset_view(self) -> None:
        item = self.getPlotItem()
        item.disableAutoRange()
        positions = self.x_shown if self._state.display.rejected == 'HIDE' else self._cycles
        if positions.size:
            item.setXRange(float(positions.min()) - 0.5, float(positions.max()) + 0.5, padding=0)
        self.fit_y()

    def fit_y(self) -> None:
        """Fit the vertical scale, preserving the linked cycle zoom."""
        item = self.getPlotItem()
        values = self.y_shown if self._fit_all else self.y_shown[self._effective]
        if values.size:
            lo, hi = float(values.min()), float(values.max())
            padding = (hi - lo) * 0.08 if hi > lo else max(abs(lo) * 0.08, 0.01)
            item.setYRange(lo - padding, hi + padding, padding=0)
        else:
            item.setYRange(0, 1, padding=0)

    def _update_pins(self, *_args) -> None:
        """Pin excluded outliers just inside the current edges, including while zooming."""
        self.y_display = self.y_shown.copy()
        lo, hi = self.view_box.viewRange()[1]
        outside = (~self._effective & ~self._invalid
                   & ((self.y_shown < lo) | (self.y_shown > hi)))
        if self._fit_all:
            outside[:] = False
        if getattr(self, '_rejected_mode', 'Pinned') != 'Pinned':
            outside[:] = False
        # Leave room for the entire triangle and its click target inside the view.
        inset = min((hi - lo) / 4, abs(self.view_box.viewPixelSize()[1]) * 7)
        self.y_display[outside] = np.clip(self.y_shown[outside], lo + inset, hi - inset)
        pin_signature = (self.x_shown[outside].tobytes(), self.y_display[outside].tobytes(),
                         (self.y_shown[outside] > hi).tobytes(), self._values[outside].tobytes())
        if getattr(self, '_pin_signature', None) != pin_signature:
            self.pinned_points.setData(
                x=self.x_shown[outside], y=self.y_display[outside],
                symbol=["t1" if value > hi else "t" for value in self.y_shown[outside]],
                data=[f"Cycle {cycle:g}: {value:.12g} (excluded)"
                      for cycle, value in zip(self.x_shown[outside], self._values[outside])],
            )
            self._pin_signature = pin_signature
        self.set_selection(self.selected_rows)
        self.set_preview(self.preview_rows)

    def _draw_decorations(self, state: PlotState, theme: ThemeSpec, log: bool) -> None:
        item = self.getPlotItem()
        analysis = state.analysis
        run = analysis.run
        transparent = pg.mkPen(None)
        plot = plot_palette(theme)
        block_signature = (id(run), analysis.block_included.tobytes(), theme.name, state.display.rejected)
        if getattr(self, "_block_signature", None) != block_signature:
            for old in getattr(self, "_block_decorations", []):
                item.removeItem(old)
            self._block_decorations = []
            for position, block in enumerate(analysis.blocks):
                if state.display.rejected == 'HIDE':
                    continue  # C# suppresses block separators on the compressed axis.
                rows = run.block == block
                lo, hi = float(run.cycle[rows].min()) - 0.5, float(run.cycle[rows].max()) + 0.5
                if not analysis.block_included[position]:
                    region = pg.LinearRegionItem((lo, hi), orientation="vertical", movable=False,
                                                 brush=pg.mkBrush(theme_color(plot.blockOff)), pen=transparent)
                    region.setZValue(-6)
                    _quiet(region)
                    item.addItem(region, ignoreBounds=True)
                    self._block_decorations.append(region)
                if position:
                    separator = pg.InfiniteLine(pos=lo, angle=90, movable=False,
                        pen=pg.mkPen(plot.blockSeparator, width=1, style=QtCore.Qt.PenStyle.DashDotLine))
                    separator.setZValue(-3)
                    _quiet(separator)
                    item.addItem(separator, ignoreBounds=True)
                    self._block_decorations.append(separator)
            self._block_signature = block_signature
        if not hasattr(self, "_bands"):
            self._bands = []
            for z in range(3):
                band = pg.LinearRegionItem((0, 0), orientation="horizontal", movable=False, pen=transparent)
                band.setZValue(-10 + z)
                _quiet(band)
                item.addItem(band, ignoreBounds=True)
                self._bands.append(band)
            self._mean_line = pg.InfiniteLine(pos=0, angle=0, movable=False)
            self._mean_line.setZValue(-5)
            _quiet(self._mean_line)
            item.addItem(self._mean_line, ignoreBounds=True)
        self._decorations = [*self._block_decorations, *self._bands, self._mean_line]
        for old in getattr(self, '_block_mean_lines', []):
            item.removeItem(old)
        self._block_mean_lines = []
        if state.display.block_means:
            for block, block_stats in analysis.block_stats(self.key).items():
                rows = np.isin(self.rows_shown, np.flatnonzero(run.block == block))
                mean = self.transform_stat(block_stats.mean)
                if rows.any() and math.isfinite(mean):
                    line = pg.PlotCurveItem([self.x_shown[rows].min()-.4, self.x_shown[rows].max()+.4], [mean, mean], pen=pg.mkPen(plot.mean, width=2))
                    _quiet(line)
                    item.addItem(line, ignoreBounds=True)
                    self._block_mean_lines.append(line)
        stats = self.display_stats()
        for band in self._bands:
            band.setVisible(state.display.stats and math.isfinite(stats.center))
        self._mean_line.setVisible(state.display.stats and math.isfinite(stats.center))
        if not math.isfinite(stats.center):
            return
        center = stats.center
        if stats.mode == "geometric":
            def bound(k: float, s: float) -> tuple[float, float]:
                lo, hi = center - k * s, center + k * s
                return tuple(sorted((self.stat_position(math.exp(lo)), self.stat_position(math.exp(hi)))))
            mean = self.stat_position(stats.mean)
        else:
            def bound(k: float, s: float) -> tuple[float, float]:
                return tuple(sorted((self.stat_position(center - k * s), self.stat_position(center + k * s))))
            mean = self.stat_position(center)
        bands = [(2.0, stats.sd, plot.band2sigma), (1.0, stats.sd, plot.band1sigma), (1.0, stats.se, plot.bandSE)]
        count = {'2σ, σ, SE': 3, 'σ, SE': 2, 'SE': 1}[state.display.bands]
        for index, (band, (k, spread, color)) in enumerate(zip(self._bands, bands)):
            if math.isfinite(spread):
                limits = bound(k, spread)
                band.setVisible(state.display.stats and index >= 3-count and all(math.isfinite(v) for v in limits))
                if all(math.isfinite(v) for v in limits):
                    band.setRegion(limits)
                band.setBrush(pg.mkBrush(theme_color(color)))
            else:
                band.hide()
        self._mean_line.setValue(mean)
        self._mean_line.setPen(pg.mkPen(plot.mean, width=1))

    def set_selection(self, rows: frozenset[int] | set[int]) -> None:
        if not rows and not getattr(self, '_drawn_selection', self.selected_rows):
            return
        self.selected_rows = frozenset(rows)
        self._drawn_selection = self.selected_rows
        if not self.selected_rows or not self.rows_shown.size:
            self.ring.setData(x=[], y=[])
            return
        mask = np.isin(self.rows_shown, list(self.selected_rows))
        self.ring.setData(x=self.x_shown[mask], y=self.y_display[mask])

    def set_preview(self, rows: frozenset[int] | set[int]) -> None:
        if not rows and not getattr(self, '_drawn_preview', self.preview_rows):
            return
        self.preview_rows = frozenset(rows)
        self._drawn_preview = self.preview_rows
        if not self.preview_rows or not self.rows_shown.size:
            self.preview_points.setData(x=[], y=[])
            return
        mask = np.isin(self.rows_shown, list(self.preview_rows))
        self.preview_points.setData(x=self.x_shown[mask], y=self.y_display[mask])

    # ------------------------------------------------------- interaction
    def row_near(self, view_point: QtCore.QPointF) -> int | None:
        """The cycle row whose point is nearest to a view position, within the click radius."""
        if not self.rows_shown.size:
            return None
        px, py = self.view_box.viewPixelSize()
        if not px or not py:
            return None
        dx = (self.x_shown - view_point.x()) / px
        dy = (self.y_display - view_point.y()) / py
        distance = np.hypot(dx, dy)
        best = int(np.argmin(distance))
        return int(self.rows_shown[best]) if distance[best] <= CLICK_RADIUS_PX else None

    def rows_in(self, rect: QtCore.QRectF) -> list[int]:
        inside = ((self.x_shown >= rect.left()) & (self.x_shown <= rect.right())
                  & (self.y_display >= rect.top()) & (self.y_display <= rect.bottom()))
        return [int(row) for row in self.rows_shown[inside]]

    def point_of(self, row: int) -> QtCore.QPointF:
        """The view position of a cycle's point (for tests and keyboard tools)."""
        index = int(np.flatnonzero(self.rows_shown == row)[0])
        return QtCore.QPointF(float(self.x_shown[index]), float(self.y_display[index]))

    def _on_click(self, view_point, modifiers) -> None:
        if self.view_box.navigation_mode != "review":
            return
        self.focused.emit(self.key)
        row = self.row_near(view_point)
        if modifiers & SELECT_MODIFIERS:
            if row is not None:
                self.selectRequested.emit(self.key, [row], True)
            return
        if row is not None:
            self.toggleRequested.emit(self.key, [row])

    def _on_box(self, rect, modifiers) -> None:
        self.focused.emit(self.key)
        rows = self.rows_in(rect)
        if modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier:
            self.selectRequested.emit(self.key, rows, bool(modifiers & SELECT_MODIFIERS))
        elif rows:
            self.toggleRequested.emit(self.key, rows)

    def _on_context(self, view_point, screen_point) -> None:
        self.focused.emit(self.key)
        menu = QtWidgets.QMenu(self)
        row = self.row_near(view_point)
        if row is None and self.rows_shown.size:
            # Anywhere over a block: the nearest cycle by x names the block.
            row = int(self.rows_shown[int(np.argmin(np.abs(self.x_shown - view_point.x())))])
        if row is not None:
            block = int(self._block[row])
            menu.addAction(f"Zoom to block {block}", lambda: self.zoom_block(block))
            action = menu.addAction(f"Toggle block {block}")
            action.triggered.connect(lambda: self.blockToggleRequested.emit(self.key, row))
        menu.addAction("Reset zoom").triggered.connect(self.reset_view)
        menu.addAction("Invert display" if not self._inverted else "Restore display direction", self.toggle_inverse)
        menu.addAction("Point color…", self.choose_point_color)
        menu.addAction("Point size…", self.choose_point_size)
        menu.popup(screen_point)

    def choose_point_color(self):
        color = QtWidgets.QColorDialog.getColor(QtGui.QColor(self.point_color or plot_palette().included), self)
        if color.isValid():
            self.point_color = color.name()
            self.remember_style()

    def choose_point_size(self):
        size, ok = QtWidgets.QInputDialog.getDouble(self, 'Point size', 'Diameter (px)', self.point_size, 1, 20, 1)
        if ok:
            self.point_size = size
            self.remember_style()

    def remember_style(self):
        settings = getattr(self.window(), 'settings', None)
        if settings:
            settings.setValue('plots/style/' + self.key, {'color': self.point_color, 'size': self.point_size})
        self.update_state(self._state)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        if event.modifiers() & SELECT_MODIFIERS:
            super().wheelEvent(event)
        else:
            event.ignore()  # the wall scrolls


def _html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class PlotWall(QtWidgets.QScrollArea):
    """Plots tiled in one or two columns (three on wide screens), scrolling vertically only."""

    toggleRequested = QtCore.Signal(str, list)
    selectRequested = QtCore.Signal(str, list, bool)
    blockToggleRequested = QtCore.Signal(str, int)
    focused = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("PlotWall")
        self.setWidgetResizable(True)
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.container = QtWidgets.QWidget()
        self.container.setObjectName("PlotWallContainer")
        self.container.setAutoFillBackground(False)
        self.grid = QtWidgets.QGridLayout(self.container)
        self.grid.setContentsMargins(0, 0, 4, 0)
        self.grid.setSpacing(8)
        self.setWidget(self.container)
        self.viewport().setAutoFillBackground(False)
        self.container.setStyleSheet("#PlotWallContainer { background: transparent; }")
        self.plots: list[CyclePlot] = []
        self._navigation_target = None
        self.verticalScrollBar().rangeChanged.connect(self._scroll_to_focused)
        self.state: PlotState | None = None
        self._columns = 0
        self.navigation_mode = "review"
        from rawtims_gui.studio.plot_tools import PlotTools
        self.tools = PlotTools(self.viewport())
        self.tools.modeChanged.connect(self.set_navigation_mode)
        self.tools.resetRequested.connect(self.reset_views)
        self.tools.hide()
        self.tools.moved.connect(self.remember_tools)
        self.restore_tools()

    def restore_tools(self):
        settings = getattr(self.window(), "settings", None)
        point = settings.value("plots/tools_position") if settings else None
        if isinstance(point, QtCore.QPoint):
            self.tools._has_place = True
            self.tools.move(point)
            self.tools.place()

    def remember_tools(self, point):
        settings = getattr(self.window(), "settings", None)
        if settings:
            settings.setValue("plots/tools_position", point)

    def set_navigation_mode(self, mode):
        self.navigation_mode = mode
        for plot in self.plots:
            plot.view_box.navigation_mode = mode
            plot.view_box.setMouseMode(pg.ViewBox.RectMode if mode == "zoom" else pg.ViewBox.PanMode)
        self.tools.buttons[mode].setChecked(True)

    def reset_views(self):
        for plot in self.plots:
            plot.reset_view()

    def begin_resize_preview(self):
        self.tools.finish()
        for plot in self.plots:
            plot.resize_preview.begin()

    def finish_resize_preview(self):
        for plot in self.plots:
            plot.resize_preview.finish()
            plot._update_pins()

    def set_plots(self, keys: Sequence[str], state: PlotState | None) -> None:
        self._navigation_target = None
        # Hiding a focused plot can move native focus to another retiring plot.
        for plot in self.plots:
            plot.removeEventFilter(self)
        for plot in self.plots:
            self.grid.removeWidget(plot)
            plot.hide()
            plot.deleteLater()
        self.plots = []
        self.state = state
        if state is not None:
            for key in keys:
                plot = CyclePlot(key, self.container)
                settings = getattr(self.window(), 'settings', None)
                style = settings.value('plots/style/' + key, {}) if settings else {}
                if isinstance(style, dict):
                    color = style.get('color')
                    plot.point_color = color if isinstance(color, str) and QtGui.QColor(color).isValid() else None
                    size = style.get('size', CYCLE_POINT_SIZE_PX)
                    if isinstance(size, (float, int)) and 1 <= size <= 20:
                        plot.point_size = size
                plot.toggleRequested.connect(self.toggleRequested)
                plot.selectRequested.connect(self.selectRequested)
                plot.blockToggleRequested.connect(self.blockToggleRequested)
                plot.focused.connect(self.focused)
                plot.installEventFilter(self)
                plot.cycleHovered.connect(self.set_hover_cycle)
                if self.plots and state.display.rejected != 'HIDE':
                    plot.setXLink(self.plots[0])
                plot.update_state(state, rebuild=True)
                self.plots.append(plot)
        self._columns = 0
        self._relayout()
        self.tools.setVisible(bool(self.plots))
        self.set_navigation_mode(self.navigation_mode)
        self.tools.place()

    def refresh(self, state: PlotState, *, rebuild: bool = False) -> None:
        self.state = state
        for index, plot in enumerate(self.plots):
            plot.setXLink(None if state.display.rejected == 'HIDE' or index == 0 else self.plots[0])
            plot.update_state(state, rebuild=rebuild)

    def set_hover_cycle(self, cycle) -> None:
        for plot in self.plots:
            plot.set_hover_cycle(cycle)

    def set_selection(self, rows: set[int] | frozenset[int]) -> None:
        if self.state is not None:
            self.state = replace(self.state, selection=frozenset(rows))
        for plot in self.plots:
            plot.set_selection(rows)

    def plot(self, key: str) -> CyclePlot:
        for plot in self.plots:
            if plot.key == key:
                return plot
        raise KeyError(key)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.Type.FocusIn:
            for plot in self.plots:
                target = self.navigation_widget(plot)
                if watched is plot or watched is target or target.isAncestorOf(watched):
                    self.focused.emit(plot.key)
                    break
        return super().eventFilter(watched, event)

    def navigation_widget(self, plot):
        return plot

    def focus_plot(self, key: str, companion: str | None = None) -> None:
        """Focus one plot and scroll both into view when their cards fit."""
        plot = self.plot(key)
        target = self.navigation_widget(plot)
        self._navigation_target = (key, companion)
        target.setFocus(QtCore.Qt.FocusReason.ShortcutFocusReason)
        self._scroll_to_plots(key, companion)

    def _scroll_to_focused(self, *_args):
        # View changes can deliver several layout/range updates. Follow those
        # while this navigation target holds focus; ordinary scrolling is free.
        if self._navigation_target is not None:
            key, companion = self._navigation_target
            plot = next((plot for plot in self.plots if plot.key == key), None)
            if plot is not None and self.navigation_widget(plot).hasFocus():
                self._scroll_to_plots(key, companion)

    def _scroll_to_plots(self, key, companion):
        target = self.navigation_widget(self.plot(key))
        self.grid.activate()
        rect = QtCore.QRect(target.mapTo(self.container, QtCore.QPoint()), target.size())
        if companion is not None and any(plot.key == companion for plot in self.plots):
            other = self.navigation_widget(self.plot(companion))
            pair = rect.united(QtCore.QRect(other.mapTo(self.container, QtCore.QPoint()), other.size()))
            if pair.height() <= self.viewport().height() and pair.width() <= self.viewport().width():
                rect = pair
        bar = self.verticalScrollBar()
        if rect.top() < bar.value() or rect.height() > self.viewport().height():
            bar.setValue(rect.top())
        elif rect.bottom() >= bar.value() + self.viewport().height():
            bar.setValue(rect.bottom() - self.viewport().height() + 1)

    def apply_theme(self) -> None:
        theme = active_theme()
        for plot in self.plots:
            plot.apply_theme(theme)
            if self.state is not None:
                plot.update_state(self.state)

    def column_count(self) -> int:
        width = self.viewport().width()
        if width >= 3 * COLUMN_MIN_WIDTH + 400:
            return 3
        return 2 if width >= 2 * COLUMN_MIN_WIDTH else 1

    def _relayout(self) -> None:
        columns = max(1, min(self.column_count(), len(self.plots) or 1))
        rows = max(1, math.ceil(len(self.plots) / columns))
        spacing = self.grid.spacing()
        height = int((self.viewport().height() - spacing * (rows - 1)) / rows)
        height = max(PLOT_MIN_HEIGHT, min(PLOT_MAX_HEIGHT, height))
        for plot in self.plots:
            plot.setFixedHeight(height)
        if columns != self._columns:
            self._columns = columns
            for plot in self.plots:
                self.grid.removeWidget(plot)
            for index, plot in enumerate(self.plots):
                self.grid.addWidget(plot, index // columns, index % columns)
            for column in range(3):
                self.grid.setColumnStretch(column, 1 if column < columns else 0)
            for row in range(self.grid.rowCount() + 1):
                self.grid.setRowStretch(row, 0)
            self.grid.setRowStretch(rows, 1)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._relayout()


__all__ = ["CyclePlot", "PlotState", "PlotWall", "SculptViewBox", "direct_mapping", "format_number", "is_ratio_scale", "plot_stats", "preview_color"]
