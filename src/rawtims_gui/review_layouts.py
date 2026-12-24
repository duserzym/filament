"""The default Review wall; edits remain on MainWindow's shared Analysis path."""
from __future__ import annotations

import os
from dataclasses import dataclass, replace

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.plots import PlotWall, format_number
from rawtims_gui.studio.naming import natural_sort_key
from rawtims_gui.studio.review_toolbar import ReviewToolbar
from rawtims_gui.header_controls import HeaderIconButton
from rawtims_gui.studio.splitters import StudioSplitter, _SplitterHandle
from rawtims_gui.studio.theme import NeumorphicFrame, active_theme, theme_color
from rawtims_gui.studio.widgets import (
    ElidedLabel,
    SegmentButton,
    SegmentedBar,
    set_style,
)


@dataclass(frozen=True)
class PanelSize:
    """Logical pixels; splitter users may resize between these limits."""
    default: QtCore.QSize
    minimum: QtCore.QSize
    maximum: QtCore.QSize


WORK_SIZE = PanelSize(QtCore.QSize(940, 680), QtCore.QSize(420, 180), QtCore.QSize(16777215, 16777215))
CARD_SIZE = PanelSize(QtCore.QSize(440, 280), QtCore.QSize(420, 260), QtCore.QSize(16777215, 900))
INSPECTOR_SIZE = PanelSize(QtCore.QSize(300, 680), QtCore.QSize(240, 180), QtCore.QSize(430, 16777215))


class ReviewToolButton(QtWidgets.QToolButton):
    """Remember the activation source; keyboard paths never animate."""
    mouse_activated = False

    def mousePressEvent(self, event):
        self.mouse_activated = True
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.mouse_activated = False

    def keyPressEvent(self, event):
        self.mouse_activated = False
        super().keyPressEvent(event)


class PanelHeader(QtWidgets.QFrame):
    doubleClicked = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)

    def mouseDoubleClickEvent(self, event):
        self.doubleClicked.emit()
        event.accept()


def tool(text, tip, slot):
    button = ReviewToolButton()
    button.setText(text)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    button.clicked.connect(slot)
    return button


class RunPicker(QtWidgets.QComboBox):
    """Keep the element suffix visible while shortening only the sample name."""

    def visible_text(self, width):
        name, separator, element = self.currentText().rpartition(' · ')
        if not separator:
            return self.fontMetrics().elidedText(self.currentText(), QtCore.Qt.TextElideMode.ElideMiddle, width)
        suffix = separator + element
        return self.fontMetrics().elidedText(name, QtCore.Qt.TextElideMode.ElideMiddle,
                                            max(0, width - self.fontMetrics().horizontalAdvance(suffix))) + suffix

    def paintEvent(self, event):
        option = QtWidgets.QStyleOptionComboBox()
        self.initStyleOption(option)
        field = self.style().subControlRect(QtWidgets.QStyle.ComplexControl.CC_ComboBox, option,
                                          QtWidgets.QStyle.SubControl.SC_ComboBoxEditField, self)
        option.currentText = self.visible_text(max(0, field.width() - 4))
        painter = QtWidgets.QStylePainter(self)
        painter.drawComplexControl(QtWidgets.QStyle.ComplexControl.CC_ComboBox, option)
        painter.drawControl(QtWidgets.QStyle.ControlElement.CE_ComboBoxLabel, option)


def control_divider():
    line = QtWidgets.QFrame()
    line.setObjectName('ControlBarDivider')
    line.setFixedSize(1, 16)
    return line


class ResetHandle(_SplitterHandle):
    def mouseDoubleClickEvent(self, event):
        self.splitter().reset_sizes()
        event.accept()


class ReviewSplitter(StudioSplitter):
    def __init__(self, settings):
        super().__init__(QtCore.Qt.Orientation.Horizontal)
        self.settings = settings
        self.key = 'review/wall/splitter_v2'
        self.defaults = [940, 300]
        self.transient = False
        self.setHandleWidth(10)
        self.setChildrenCollapsible(False)
        self.splitterMoved.connect(self.save)

    def createHandle(self):
        return ResetHandle(self.orientation(), self)

    def save(self, *_args):
        if not self.transient:
            self.settings.setValue(self.key, self.saveState())

    def reset_sizes(self):
        self.reset_panels()
        self.setSizes(self.defaults)
        self.save()

    def restore(self):
        state = self.settings.value(self.key)
        if not isinstance(state, QtCore.QByteArray) or not self.restoreState(state):
            self.setSizes(self.defaults)


class BlockCell(ReviewToolButton):
    """Focusable segments; all mouse edits commit only on release."""

    def keyPressEvent(self, event):
        cells = list(self.parentWidget().cells.values())
        direction = {QtCore.Qt.Key.Key_Left: -1, QtCore.Qt.Key.Key_Right: 1,
                     QtCore.Qt.Key.Key_Home: -10000, QtCore.Qt.Key.Key_End: 10000}.get(event.key())
        if direction is not None:
            cells[max(0, min(len(cells)-1, cells.index(self)+direction))].setFocus()
            event.accept()
        elif event.key() in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter):
            self.click()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self.setFocus()
            self.parentWidget().begin(self.block, event.modifiers())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        self.parentWidget().drag_to(self.mapToParent(event.position().toPoint()))
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            strip = self.parentWidget()
            strip.drag_to(self.mapToParent(event.position().toPoint()))
            strip.finish()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class SharedBlocks(QtWidgets.QWidget):
    """An 18 px cycle-axis strip, shared or per card and synced by Analysis.

    Segment edges use the linked ViewBox transform, including while zoomed.
    A drag only updates a border; it never recalculates or replots the data.
    """
    blockClicked = QtCore.Signal(int)
    rangeRequested = QtCore.Signal(list)

    def __init__(self, plot=None, *, shared_bar=False):
        super().__init__()
        self.plot = plot
        self.shared_bar = shared_bar
        self.setObjectName('SharedBlocks')
        self.setFixedHeight(18)
        self.setMinimumWidth(0)
        self.cells = {}
        self.analysis = None
        self.anchor = None
        self.drag = None
        self._left_edge = 0.0
        self._block_included = {}
        self._base_tips = {}
        self._base_names = {}
        if plot is not None:
            plot.view_box.sigRangeChanged.connect(self.align_axis)
            plot.view_box.sigResized.connect(self.align_axis)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        palette = plot_palette()
        if self.shared_bar:
            painter.fillRect(self.rect(), theme_color(palette.surfaceSubtle))
            painter.setPen(theme_color(palette.axisLine))
            painter.drawLine(0, 0, self.width(), 0)
        gutter = int(self._left_edge) - 6
        if gutter >= 32:
            font = QtGui.QFont(painter.font())
            font.setPointSizeF(7.5)
            font.setWeight(QtGui.QFont.Weight.DemiBold if self.shared_bar else QtGui.QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(theme_color(palette.muted))
            label = 'Shared' if self.shared_bar else 'Blocks'
            painter.drawText(QtCore.QRect(2, 0, gutter, self.height()),
                             QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, label)
        painter.end()

    def align_axis(self, *_args):
        if self.analysis is None or self.plot is None:
            return
        vb = self.plot.view_box
        offset = self.mapFromGlobal(self.plot.viewport().mapToGlobal(QtCore.QPoint())).x()
        left = offset + vb.mapViewToScene(QtCore.QPointF(vb.viewRange()[0][0], 0)).x()
        right = left + vb.width()
        self._left_edge = left
        for block, cell in self.cells.items():
            cycles = self.plot._cycles[self.analysis.run.block == block]
            x0 = offset + vb.mapViewToScene(QtCore.QPointF(float(cycles.min())-.5, 0)).x()
            x1 = offset + vb.mapViewToScene(QtCore.QPointF(float(cycles.max())+.5, 0)).x()
            start, end = round(max(left, x0)), round(min(right, x1))
            span = end - start
            gap = (1 if span >= 10 else 0) if self.shared_bar else (2 if span >= 14 else 1 if span >= 8 else 0)
            cell.setGeometry(start, 0, max(0, span - gap), 18)
            cell.setVisible(end > start)
        self.update()

    def _cell_style(self, included, flagged=False):
        theme = active_theme()
        palette = plot_palette(theme)
        radius = 3 if self.shared_bar else 4
        if not included:
            fg, bg, border, weight = palette.excluded, palette.blockOff, palette.axisLine, 'normal'
        elif flagged and not self.shared_bar:
            fg, bg, border, weight = palette.preview, palette.previewSoft, palette.previewBorder, '600'
        elif self.shared_bar:
            fg, bg, border, weight = palette.axisText, palette.background, palette.axisLine, 'normal'
        else:
            fg, bg, border, weight = palette.text, palette.chipBg, palette.axisLine, '500'
        return (f'QToolButton {{ padding: 0; min-width: 0; min-height: 0; font-size: 9.5px; font-weight: {weight}; '
                f'color: {fg}; background: {bg}; border: 1px solid {border}; border-radius: {radius}px; }} '
                f'QToolButton:hover {{ border-color: {theme.accent}; }} '
                f'QToolButton:pressed, QToolButton:focus {{ background: {theme.accent_soft}; border-color: {theme.accent}; }}')

    def set_diagnostics(self, result):
        from rawtims_gui.distribution_views import flag_glyph, flag_text
        for block, cell in self.cells.items():
            stats = result.blocks.get(block) if result else None
            glyph = flag_glyph(stats)
            cell.setText(f'{block} {glyph}' if glyph else str(block))
            base_tip = self._base_tips.get(block, cell.toolTip())
            base_name = self._base_names.get(block, cell.accessibleName())
            if stats:
                cell.setToolTip(base_tip + '\n' + flag_text(stats) + '\nFlags are diagnostic only; never automatic block rejection.')
                cell.setAccessibleName(base_name + '; ' + flag_text(stats))
            else:
                cell.setToolTip(base_tip)
                cell.setAccessibleName(base_name)
            included = self._block_included.get(block, True)
            cell._diagnostic_flag = bool(stats and stats.flags)
            set_style(cell, self._cell_style(included, flagged=cell._diagnostic_flag))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.align_axis()

    def begin(self, block, modifiers):
        start = self.anchor if modifiers & QtCore.Qt.KeyboardModifier.ShiftModifier and self.anchor in self.cells else block
        self.drag = (start, block)
        self.anchor = start
        self._highlight()

    def drag_to(self, point):
        if self.drag is None:
            return
        visible = [c for c in self.cells.values() if not c.isHidden()]
        if visible:
            cell = min(visible, key=lambda c: abs(c.geometry().center().x()-point.x()))
            self.drag = (self.drag[0], cell.block)
            self._highlight()

    def _highlight(self):
        for block, cell in self.cells.items():
            active = self.drag is not None and min(self.drag) <= block <= max(self.drag)
            cell.setDown(active)

    def finish(self):
        if self.drag is None:
            return
        start, end = self.drag
        self.drag = None
        self._highlight()
        blocks = [b for b in self.cells if min(start, end) <= b <= max(start, end)]
        if len(blocks) == 1:
            self.blockClicked.emit(blocks[0])
        else:
            self.rangeRequested.emit(blocks)

    def refresh(self, analysis):
        self.analysis = analysis
        blocks = list(map(int, analysis.blocks)) if analysis is not None else []
        if list(self.cells) != blocks:
            for cell in self.cells.values():
                cell.hide()
                cell.deleteLater()
            self.cells = {}
            self.anchor = None
            for block in blocks:
                cell = BlockCell(self)
                cell.block = block
                cell.setCheckable(True)
                cell.setText(str(block))
                cell.setMinimumSize(0, 0)
                cell.clicked.connect(lambda _checked=False, b=block: self.blockClicked.emit(b))
                self.cells[block] = cell
        if analysis is None:
            return
        columns = [analysis.index(k) for k in analysis.group_keys]
        effective = analysis.effective[:, columns].all(axis=1) if columns else np.ones(analysis.n_cycles, dtype=bool)
        for block, included in zip(blocks, analysis.block_included):
            rows = analysis.run.block == block
            used, total = int(effective[rows].sum()), int(rows.sum())
            cell = self.cells[block]
            self._block_included[block] = bool(included)
            cell.setChecked(bool(included))
            base_name = f'Block {block}: {used}/{total} cycles used'
            self._base_names[block] = base_name
            cell.setAccessibleName(base_name)
            cycles = ', '.join(str(int(c)) for c in analysis.run.cycle[rows])
            base_tip = (f'Block {block} · cycles {cycles}\n{used}/{total} used across shared ratios. '
                        'Click / Space: toggle · Shift-click / drag: block range · ← →: move')
            self._base_tips[block] = base_tip
            cell.setToolTip(base_tip)
            set_style(cell, self._cell_style(bool(included), flagged=getattr(cell, "_diagnostic_flag", False)))
        self.align_axis()


class RatioCard(QtWidgets.QFrame):
    panel_size = CARD_SIZE

    def __init__(self, plot, maximise):
        super().__init__(plot.parentWidget())
        self.plot = plot
        self.setMinimumWidth(self.panel_size.minimum.width())
        self.setMaximumHeight(self.panel_size.maximum.height())
        self.setObjectName('RatioCard')
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(0)
        self.header = PanelHeader()
        self.header.setFixedHeight(36)
        plot.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        header = QtWidgets.QGridLayout(self.header)
        header.setContentsMargins(6, 1, 2, 1)
        header.setHorizontalSpacing(4)
        header.setVerticalSpacing(0)
        self.name = ElidedLabel(plot.key)
        self.name.setMinimumWidth(0)
        self.name.setToolTip(plot.key)
        self.name.setStyleSheet('font-size: 12.5px; font-weight: 600;')
        self.status_chip = QtWidgets.QLabel()
        self.status_chip.setFixedHeight(17)
        self.status_chip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.status_chip.hide()
        self.summary = ElidedLabel('')
        self.summary.setMinimumWidth(0)
        self.summary.setStyleSheet('font-size: 10.5px;')
        self.log_button = tool('ln', f'Log scale for {plot.key}', self.toggle_log)
        self.log_button.setToolTip(f'Tripoli: Toggle ratio / logRatio for {plot.key} (display only)')
        self.log_button.setCheckable(True)
        self.fit_button = tool('↕', f'Fit y axis for {plot.key}', plot.fit_y)
        self.restore_button = tool('↺', f'Restore plot view for {plot.key} (Tripoli: Restore plot; keeps rejections)', plot.reset_view)
        self.sculpt_button = tool('✎', f'Sculpt cycles for {plot.key} (Tripoli: sculpting; off selects Pan)',
                                  lambda checked: self.set_navigation_mode('review' if checked else 'pan'))
        self.sculpt_button.setCheckable(True)
        self.sculpt_button.setChecked(plot.view_box.navigation_mode == 'review')
        self.chauvenet_button = tool('Ch', f'Tripoli: Chauvenet evaluated on {plot.key}; rejections stay shared. Preview then Apply in Rules',
                                     lambda: self.window().review_shell.show_ratio_chauvenet(plot.key))
        self.max_button = tool('⤢', f'Maximise / restore {plot.key}', lambda: maximise(self))
        for button in (self.log_button, self.fit_button, self.restore_button,
                       self.sculpt_button, self.chauvenet_button, self.max_button):
            button.setProperty('quietIcon', True)
            button.setFixedSize(20, 19)
            button.setStyleSheet('QToolButton { font-size: 11px; }')
        self.max_button.setStyleSheet('QToolButton { font-size: 13px; }')
        self.header.doubleClicked.connect(lambda: maximise(self))
        layout.addWidget(self.header)
        layout.addWidget(plot, 1)
        from rawtims_gui.distribution_views import BlockDistributions
        self.distribution_row = BlockDistributions(plot, self)
        layout.addWidget(self.distribution_row)
        self.distributions_button = tool('Dist', f'Open Distributions workspace for {plot.key}',
                                         lambda: self.window().open_distributions(plot.key))
        self.distributions_button.setProperty('chipToggle', True)
        self.distributions_button.setFixedSize(36, 19)
        self.row_button = tool('▾', f'Expand / collapse block distributions for {plot.key}', self.toggle_distribution_row)
        self.row_button.setProperty('chipToggle', True)
        self.row_button.setCheckable(True)
        self.row_button.setFixedSize(20, 19)
        for button in (self.distributions_button, self.row_button):
            button.setParent(self.header)
            button.setStyleSheet('QToolButton { font-size: 10px; }')
        self.header_buttons = (self.log_button, self.fit_button, self.restore_button,
                               self.sculpt_button, self.chauvenet_button,
                               self.distributions_button, self.row_button, self.max_button)
        settings = getattr(self.window(), 'settings', None)
        expanded = settings.value(f'distributions/rows/{plot.key}',
                                  settings.value('distributions/rows/all', True, type=bool), type=bool) if settings else True
        self.row_button.setChecked(expanded)
        self.row_button.setText('▾' if expanded else '▸')
        self.distribution_row.setVisible(expanded)
        self.blocks = SharedBlocks(plot)
        layout.addWidget(self.blocks)
        self.set_stacked(True)
        self.blocks.blockClicked.connect(lambda block: self.window().toggle_block(block))
        self.blocks.rangeRequested.connect(lambda blocks: self.window().toggle_block_range(blocks))
        from rawtims_gui.studio.plot_tools import PlotTools
        self.tools = PlotTools(plot)
        self.tools.modeChanged.connect(self.set_navigation_mode)
        self.tools.resetRequested.connect(plot.reset_view)
        self.tools.moved.connect(lambda point: self.window().settings.setValue(f'plots/tools/{plot.key}', point))
        settings = getattr(self.window(), 'settings', None)
        if settings:
            point = settings.value(f'plots/tools/{plot.key}')
            if isinstance(point, QtCore.QPoint):
                self.tools.move(point)
                self.tools._has_place = True
        self.tools.place()
        self.tools.hide()
        plot.installEventFilter(self)

    def toggle_distribution_row(self, checked):
        self.distribution_row.setVisible(checked)
        self.row_button.setText('▾' if checked else '▸')
        self.window().settings.setValue(f'distributions/rows/{self.plot.key}', checked)
        self.window().plot_wall._relayout()

    def set_stacked(self, stacked):
        """Reposition the existing header widgets without rebuilding the plot."""
        header = self.header.layout()
        for widget in (self.name, self.status_chip, self.summary, *self.header_buttons):
            header.removeWidget(widget)
        self.header.setFixedHeight(36)
        header.addWidget(self.name, 0, 0)
        header.addWidget(self.status_chip, 0, 1)
        for column, button in enumerate(self.header_buttons, 2):
            header.addWidget(button, 0, column)
        header.addWidget(self.summary, 1, 0, 1, len(self.header_buttons) + 2)
        header.setColumnStretch(0, 1)
        header.setColumnStretch(1, 0)
        header.setColumnStretch(2, 0)
        self.blocks.setVisible(True)

    def eventFilter(self, watched, event):
        if watched is self.plot:
            if event.type() == QtCore.QEvent.Type.Enter:
                self.tools.show()
                self.tools.place()
            elif event.type() == QtCore.QEvent.Type.Leave and not self.tools.underMouse():
                self.tools.hide()
        return super().eventFilter(watched, event)

    def set_navigation_mode(self, mode):
        import pyqtgraph as pg
        self.plot.view_box.navigation_mode = mode
        self.plot.view_box.setMouseMode(pg.ViewBox.RectMode if mode == 'zoom' else pg.ViewBox.PanMode)
        self.tools.buttons[mode].setChecked(True)
        self.sculpt_button.setChecked(mode == 'review')

    def toggle_log(self, checked):
        self.plot.log_override = checked
        self.plot.update_state(self.window().plot_wall.state)
        self.refresh(self.window().plot_wall.state)

    def refresh(self, state, *, defer_diagnostics=False):
        stats = self.plot.display_stats()
        name = f'ln({self.plot.key})' if self.plot._log else self.plot.key
        if self.plot._inverted:
            name = f'1/({self.plot.key}) [display inverse]' + (' · ln' if self.plot._log else '')
        mean = format_number(stats.mean)
        se = format_number(stats.se_pct, 3)
        self.name.setText(name)
        mswd = format_number(state.analysis.block_weighted_mean(self.plot.key, convention="standard").mswd, 3)
        mswd_label = 'source MSWD' if self.plot._inverted else 'MSWD'
        self.summary.setText(f'{mean} ± {se}% SE    n {stats.n_used}/{stats.n_total}    {mswd_label} {mswd}')
        self.summary.setVisible(state.display.stats)
        if state.display.frozen:
            self.name.setText(name + ' — Frozen statistics')
            self.summary.setText(f'{mean} ± {se}% SE    n {stats.n_used}/{stats.n_total}    Frozen; inspector/export stay current')
        detail = f'{name}: mean {mean}, {se}% SE (1σ), n {stats.n_used}/{stats.n_total}'
        self.summary.setToolTip(detail + ('; Frozen statistics; inspector/export stay current' if state.display.frozen
                                         else f'; {mswd_label} of block means {mswd}'))
        self.log_button.setVisible(self.plot._ratio_scale)
        self.log_button.setChecked(self.plot._log)
        self.chauvenet_button.setVisible(self.plot.key in state.analysis.group_keys)
        self.blocks.refresh(state.analysis)
        ratio = self.plot.key in state.analysis.ratio_keys or self.plot.key in state.analysis.group_keys
        self.distributions_button.setVisible(ratio)
        self.row_button.setVisible(ratio)
        self.distribution_row.setVisible(ratio and self.row_button.isChecked())
        palette = plot_palette()
        if ratio:
            from rawtims_gui.distribution_views import diagnostics, status_chip_style, verdict_metric, verdict_state
            identity = (id(state.analysis), id(state.analysis.values), id(state.analysis.expected_sigma()))
            mask = state.analysis.included_for(self.plot.key).tobytes()
            pending = (defer_diagnostics and getattr(self, '_diagnostic_identity', None) == identity
                       and getattr(self, '_diagnostic_mask', None) != mask)
            if pending:
                result, reason = self.distribution_row.result, self.distribution_row.reason
            else:
                result, reason = diagnostics(state.analysis, self.plot.key)
                self._diagnostic_identity, self._diagnostic_mask = identity, mask
            self.distribution_row.pending = pending
            self.distribution_row.refresh(state, result, reason)
            if pending:
                expected = 'updating expected diagnostics…'
                self.status_chip.setText('Updating…')
                set_style(self.status_chip, status_chip_style('neutral', palette))
                self.status_chip.setVisible(not state.display.frozen)
            elif result:
                expected = verdict_metric(result.run)
                chip_state, chip_label = verdict_state(result.run)
                self.status_chip.setText(('✓ ' if chip_state == 'ok' else '⚠ ' if chip_state == 'warn' else '') + chip_label)
                set_style(self.status_chip, status_chip_style(chip_state, palette))
                self.status_chip.setVisible(not state.display.frozen)
            else:
                expected = 'expected unavailable — ' + reason
                self.status_chip.setText('Unavailable')
                set_style(self.status_chip, status_chip_style('neutral', palette))
                self.status_chip.setVisible(not state.display.frozen)
            if not state.display.frozen:
                source = f'    source MSWD {mswd}' if self.plot._inverted else ''
                self.summary.setText(f'{mean} ± {se}% SE    n {stats.n_used}/{stats.n_total}    {expected}{source}')
                self.summary.setToolTip(detail + '\n' + expected + f'\n{mswd_label} of block means {mswd}')
            if not pending:
                self.blocks.set_diagnostics(result)
        else:
            self.status_chip.hide()
        if not getattr(self.plot, 'external_title', False):
            self.plot.external_title = True
            self.plot.getPlotItem().setTitle(None)
        set_style(self.name, f'font-size: 12.5px; font-weight: 600; color: {palette.text};')
        set_style(self.summary, f'font-size: 10.5px; color: {palette.muted};')
        set_style(self, f'#RatioCard {{ background: {palette.background}; border: 1px solid {palette.axisLine}; border-radius: 8px; }}')


class ReviewPlotWall(PlotWall):
    panel_size = WORK_SIZE
    layoutChanged = QtCore.Signal(str)
    framePresented = QtCore.Signal()
    layout_key = 'review/wall/plot_layout_v1'

    def __init__(self, parent=None):
        self.cards = []
        self.plot_layout = 'stacked'
        self.shared_blocks = None
        self.maximised = None
        self.maximise_card = self._toggle_card
        super().__init__(parent)
        self.grid.setSpacing(6)
        self.shared_blocks = SharedBlocks(shared_bar=True)
        self.shared_blocks.setParent(self)
        self.shared_blocks.hide()
        self.shared_blocks.blockClicked.connect(lambda block: self.window().toggle_block(block))
        self.shared_blocks.rangeRequested.connect(lambda blocks: self.window().toggle_block_range(blocks))
        self.diagnostic_timer = QtCore.QTimer(self)
        self.diagnostic_timer.setSingleShot(True)
        self.diagnostic_timer.setInterval(80)
        self.diagnostic_timer.timeout.connect(self.refresh_diagnostics)
        self.verticalScrollBar().valueChanged.connect(self.refresh_visible)

    def set_plot_layout(self, layout):
        if layout not in ('stacked', 'auto-fit'):
            layout = 'stacked'
        self.plot_layout = layout
        self.settings.setValue(self.layout_key, layout)
        for card in self.cards:
            card.set_stacked(layout == 'stacked')
        self._relayout()
        self.layoutChanged.emit(layout)

    def _bind_shared_blocks(self, plot):
        strip = self.shared_blocks
        if strip.plot is not None:
            strip.plot.view_box.sigRangeChanged.disconnect(strip.align_axis)
            strip.plot.view_box.sigResized.disconnect(strip.align_axis)
        strip.plot = plot
        if plot is not None:
            plot.view_box.sigRangeChanged.connect(strip.align_axis)
            plot.view_box.sigResized.connect(strip.align_axis)

    def set_plots(self, keys, state):
        self._bind_shared_blocks(None)
        if self.maximised and hasattr(self.window(), 'review_shell'):
            self.window().review_shell.restore_all()
        self.maximised = None
        for card in self.cards:
            card.removeEventFilter(self)
            card.header.removeEventFilter(self)
            card.plot.removeEventFilter(self)
        for card in self.cards:
            self.grid.removeWidget(card)
            card.hide()
            card.deleteLater()
        self.cards = []
        super().set_plots(keys, state)
        for plot in self.plots:
            self.grid.removeWidget(plot)
            plot.setMinimumHeight(152)
            card = RatioCard(plot, self.toggle_card)
            self.cards.append(card)
            card.installEventFilter(self)
            card.header.installEventFilter(self)
            card.refresh(state)
            card.set_stacked(self.plot_layout == 'stacked')
        self.tools.hide()
        self.shared_blocks.refresh(state.analysis if state else None)
        self._relayout()
        for card in self.cards:
            point = self.window().settings.value(f'plots/tools/{card.plot.key}')
            if isinstance(point, QtCore.QPoint):
                card.tools._has_place = True
                card.tools.move(point)
                card.tools.place()

    def set_navigation_mode(self, mode):
        super().set_navigation_mode(mode)
        for card in self.cards:
            card.set_navigation_mode(mode)
        shell = getattr(self.window(), 'review_shell', None)
        if shell:
            shell.navigation_actions[mode].setChecked(True)

    def set_distribution_rows(self, expanded):
        self.settings.setValue('distributions/rows/all', expanded)
        for card in self.cards:
            card.row_button.setChecked(expanded)
            card.toggle_distribution_row(expanded)

    def begin_resize_preview(self):
        for card in self.cards:
            card.tools.finish()
            card.tools.hide()
        super().begin_resize_preview()

    def refresh(self, state, *, rebuild=False):
        self.state = state
        for index, card in enumerate(self.cards):
            plot = card.plot
            plot.setXLink(None if state.display.rejected == 'HIDE' or index == 0 else self.plots[0])
            if rebuild or not plot._ratio_scale or self.in_view(card):
                previous_ranges = plot.view_box.viewRange()
                plot.update_state(state, rebuild=rebuild)
                plot._frame_range_changed = previous_ranges != plot.view_box.viewRange()
                card.refresh(state, defer_diagnostics=not rebuild)
                card._pending_state = None
            else:
                # Hidden cards retain current mask/selection metadata. Their graphics
                # catch up before scrolling into view, or in the coalesced quiet phase.
                card._pending_state = state
                card._pending_ranges = plot.view_box.viewRange()
                plot._state = state
                plot._effective = state.analysis.included_for(plot.key)[plot.rows_shown].copy()
                plot.set_preview(frozenset(state.preview.get(plot.key, ())))
                plot.selected_rows = state.selection
        self.shared_blocks.refresh(state.analysis)
        self.diagnostic_timer.start()
        # Present the changed wall before rebuilding the inactive inspector and
        # export summaries. This also gives the latency check an actual paint
        # completion boundary, rather than timing only queued update() calls.
        stack = getattr(self.window(), 'view_stack', None)
        if self.isVisibleTo(self.window()) and stack is not None and stack.currentWidget() is self:
            self.viewport().repaint()
            for card in self.cards:
                if self.in_view(card):
                    plot = card.plot
                    if getattr(plot, '_frame_range_changed', True):
                        plot.viewport().repaint()
                    else:
                        # Axis labels are unchanged for an ordinary interior edit.
                        rect = plot.mapFromScene(plot.view_box.sceneBoundingRect()).boundingRect()
                        plot.viewport().repaint(rect)
            self.framePresented.emit()
        for card in self.cards:
            if getattr(card, '_pending_state', None) is not None:
                card.blocks.refresh(state.analysis)

    def refresh_diagnostics(self):
        self.diagnostic_timer.stop()
        if self.state:
            for card in self.cards:
                if getattr(card, '_pending_state', None) is not None:
                    self._flush_pending(card)
                if getattr(card.distribution_row, 'pending', False):
                    card.refresh(self.state)
            if self.cards:
                self.shared_blocks.refresh(self.state.analysis)

    def set_selection(self, rows):
        super().set_selection(rows)
        # A delayed redraw must keep the selection already shown by the wall.
        for card in self.cards:
            state = getattr(card, '_pending_state', None)
            if state is not None:
                card._pending_state = replace(state, selection=frozenset(rows))

    def in_view(self, card):
        area = QtCore.QRect(QtCore.QPoint(), self.viewport().size())
        bounds = QtCore.QRect(card.mapTo(self.viewport(), QtCore.QPoint()), card.size())
        return card.isVisibleTo(self) and area.intersects(bounds)

    def _flush_pending(self, card):
        # A user can zoom while a hidden card awaits its quiet refresh. That
        # delayed mask redraw must not reset the linked wall's newer view.
        ranges = card.plot.view_box.viewRange()
        preserve = ranges != getattr(card, '_pending_ranges', ranges)
        state = card._pending_state
        card.plot.update_state(state)
        card.refresh(state)
        card._pending_state = None
        if preserve:
            card.plot.view_box.setRange(xRange=ranges[0], yRange=ranges[1], padding=0)

    def refresh_visible(self, *_args):
        for card in self.cards:
            if getattr(card, '_pending_state', None) is not None and self.in_view(card):
                self._flush_pending(card)

    def plot(self, key):
        for card in self.cards:
            if card.plot.key == key and getattr(card, '_pending_state', None) is not None:
                self._flush_pending(card)
        return super().plot(key)

    def navigation_widget(self, plot):
        return next((card for card in self.cards if card.plot is plot), plot)

    def focus_plot(self, key, companion=None):
        if self.maximised is not None and (self.maximised.plot.key != key or companion not in (None, key)):
            shell = getattr(self.window(), 'review_shell', None)
            if shell is not None:
                shell.restore_all()
            # Also cover card maximisation without an outer shell snapshot.
            if self.maximised is not None:
                self._toggle_card(self.maximised)
        super().focus_plot(key, companion)

    def apply_theme(self):
        super().apply_theme()
        if self.state:
            for card in self.cards:
                card.refresh(self.state)
            self.shared_blocks.refresh(self.state.analysis)

    def column_count(self):
        if self.plot_layout == 'stacked':
            return 1
        return max(1, min(4, len(self.cards) or 1,
                         (self.viewport().width() - self.grid.contentsMargins().right() + self.grid.spacing()) //
                         (CARD_SIZE.minimum.width() + self.grid.spacing())))

    def toggle_card(self, card):
        self.maximise_card(card)

    def _toggle_card(self, card):
        self.maximised = None if self.maximised is card else card
        self._relayout()

    def _relayout(self):
        if self.shared_blocks is None:
            return
        stacked = self.plot_layout == 'stacked'
        self.setViewportMargins(0, 0, 0, 22 if stacked and self.cards else 0)
        self.shared_blocks.setVisible(stacked and bool(self.cards))
        self.shared_blocks.setGeometry(self.viewport().x(), self.viewport().geometry().bottom() + 4,
                                       self.viewport().width(), 18)
        if not self.cards:
            self.window().block_header = None
            return
        columns = self.column_count() if self.maximised is None else 1
        for card in self.cards:
            self.grid.removeWidget(card)
        for row in range(self.grid.rowCount() + 1):
            self.grid.setRowStretch(row, 0)
        visible = [self.maximised] if self.maximised else self.cards
        for card in self.cards:
            card.setVisible(card in visible)
        rows = max(1, (len(visible) + columns - 1) // columns)
        spacing = self.grid.spacing()
        available = self.viewport().height()
        compact = self.window().height() < 800
        distribution_height = 88 if compact else 120
        for card in visible:
            card.distribution_row.setFixedHeight(distribution_height)
        base_height = 216 if stacked or compact else CARD_SIZE.minimum.height()
        minimum_height = base_height + (distribution_height if any(c.row_button.isChecked() and not c.row_button.isHidden() for c in visible) else 0)
        bottom = visible[-1].plot
        if self.shared_blocks.plot is not bottom:
            self._bind_shared_blocks(bottom)
        self.window().block_header = self.shared_blocks if stacked else visible[0].blocks
        for card in self.cards:
            card.setMinimumWidth(160 if stacked else CARD_SIZE.minimum.width())
            card.plot.getPlotItem().showAxis('bottom', not stacked or card is visible[-1])
        # When scrolling is needed, fill an integral number of complete rows.
        visible_rows = min(rows, max(1, (available + spacing) // (minimum_height + spacing)))
        height = max(minimum_height, min(CARD_SIZE.maximum.height(),
                     (available - spacing * (visible_rows - 1)) // visible_rows))
        for index, card in enumerate(visible):
            card.setFixedHeight(height)
            self.grid.addWidget(card, index // columns, index % columns)
        for column in range(max(self.grid.columnCount(), columns)):
            self.grid.setColumnStretch(column, 1 if column < columns else 0)
        self.grid.setRowStretch(rows, 1)
        self.shared_blocks.align_axis()


def reduced_motion(widget):
    """Suite overrides, Qt accessibility, and the platform style preference."""
    disabled = any(os.environ.get(name, '').lower() not in ('', '0', 'false') for name in
                   ('UPBRPY_REDUCE_MOTION', 'UPBLAB_REDUCE_MOTION'))
    hints = QtWidgets.QApplication.styleHints()
    if hasattr(hints, 'accessibility'):
        disabled = disabled or hints.accessibility().motionPreference().name == 'ReducedMotion'
    return disabled or not widget.style().styleHint(QtWidgets.QStyle.StyleHint.SH_Widget_Animate, None, widget)


class CollapsiblePanel(NeumorphicFrame):
    panel_size = INSPECTOR_SIZE

    def __init__(self, content, settings, owner):
        super().__init__()
        self.owner = owner
        self.content, self.settings = content, settings
        self.default = self.panel_size.default.width()
        self.maximum = self.panel_size.maximum.width()
        self.key = 'review/wall/inspector_collapsed_v2'
        self.width_key = 'review/wall/inspector_width_v2'
        self.expanded_width = settings.value(self.width_key, self.default, type=int)
        self.collapsed = settings.value(self.key, False, type=bool)
        self.setMinimumWidth(40)
        self.setMaximumWidth(40 if self.collapsed else self.maximum)
        box = QtWidgets.QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        self.header = QtWidgets.QFrame()
        self.header.setObjectName('InspectorCardHeader')
        self.header.setProperty('cardHeader', True)
        self.header.setFixedHeight(40)
        self.header_row = QtWidgets.QHBoxLayout(self.header)
        self.header_row.setContentsMargins(6, 5, 6, 5)
        self.header_row.setSpacing(0)
        self.button = HeaderIconButton('expand-right' if self.collapsed else 'collapse-right',
                                       'Collapse / expand inspector (⌘/Ctrl+Shift+I)', self.toggle)
        self.header_row.addWidget(self.button)
        self.button.installEventFilter(self)
        self._mouse_activated = False
        self.header_row.addStretch(1)
        box.addWidget(self.header)
        self.compact_controls = QtWidgets.QWidget()
        compact_row = QtWidgets.QVBoxLayout(self.compact_controls)
        compact_row.setContentsMargins(0, 0, 0, 0)
        compact_row.setSpacing(6)
        box.addWidget(self.compact_controls)
        box.addWidget(content, 1)
        self.tabs = QtWidgets.QWidget()
        tabs = QtWidgets.QVBoxLayout(self.tabs)
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(6)
        for index, name in enumerate(('Stats', 'Rules', 'Corrections', 'Export')):
            button = tool(name[0], name, lambda _checked=False, i=index: self.window().review_shell.show_inspector_tab(i))
            button.setFixedSize(28, 28)
            button.setProperty('collapsedTab', True)
            tabs.addWidget(button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        tabs.addStretch()
        box.addWidget(self.tabs, 1)
        self.animation = QtCore.QVariantAnimation(self)
        self.animation.setDuration(180)
        self.animation.setEasingCurve(QtCore.QEasingCurve.Type.OutCubic)
        self.animation.valueChanged.connect(self._resize)
        self.animation.finished.connect(self._finished)
        self.content.setVisible(not self.collapsed)
        self.tabs.setVisible(self.collapsed)
        self.place_header_controls()

    def _sync_margins(self):
        # Match the ordinary QFrame strip: one-pixel border and the seven
        # vertical shadow pixels reserved by the neighbouring work card.
        self.setContentsMargins(*((1, 8, 1, 8) if self.collapsed else (7, 7, 7, 7)))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QtCore.QEvent.Type.StyleChange and hasattr(self, 'collapsed'):
            QtCore.QTimer.singleShot(0, self, self._sync_margins)

    def place_header_controls(self):
        self.setObjectName('InspectorCollapsedStrip' if self.collapsed else '')
        self.setContentsMargins(*((0, 0, 0, 0) if self.collapsed else (7, 7, 7, 7)))
        self.style().unpolish(self)
        self.style().polish(self)
        self._sync_margins()
        self.update()
        self.layout().setContentsMargins(*((5, 6, 5, 6) if self.collapsed else (0, 0, 0, 0)))
        self.layout().setSpacing(6 if self.collapsed else 0)
        self.header.setFixedHeight(28 if self.collapsed else 40)
        self.header_row.setContentsMargins(*((0, 0, 0, 0) if self.collapsed else (6, 5, 6, 5)))
        self.header.setObjectName("InspectorStripHeader" if self.collapsed else "InspectorCardHeader")
        self.header.setProperty("cardHeader", not self.collapsed)
        self.header.style().unpolish(self.header)
        self.header.style().polish(self.header)
        self.header_row.invalidate()
        self.compact_controls.setVisible(self.collapsed)
        self.owner.place_header_controls(self.compact_controls.layout() if self.collapsed
                                         else self.header_row, compact=self.collapsed)
        if self.collapsed:
            self.button.setFixedSize(28, 28)

    def paintEvent(self, event):
        if self.collapsed:
            # Let the shared strip hook paint the full 40 px surface rather
            # than the expanded card's inset neumorphic frame.
            QtWidgets.QFrame.paintEvent(self, event)
        else:
            super().paintEvent(event)

    def _resize(self, width):
        splitter = self.parentWidget()
        if not isinstance(splitter, ReviewSplitter):
            return
        sizes = splitter.sizes()
        difference = int(width) - sizes[1]
        splitter.setSizes([sizes[0] - difference, int(width)])

    def _finished(self):
        self.content.setVisible(not self.collapsed)
        self.tabs.setVisible(self.collapsed)
        self.setMinimumWidth(40 if self.collapsed else self.panel_size.minimum.width())
        self.setMaximumWidth(40 if self.collapsed else self.maximum)
        if isinstance(self.parentWidget(), ReviewSplitter):
            self.parentWidget().save()

    def toggle(self):
        self.set_collapsed(not self.collapsed, animate=self._mouse_activated)
        self._mouse_activated = False

    def eventFilter(self, watched, event):
        if watched is self.button:
            if event.type() == QtCore.QEvent.Type.MouseButtonPress:
                self._mouse_activated = True
            elif event.type() == QtCore.QEvent.Type.KeyPress:
                self._mouse_activated = False
        return super().eventFilter(watched, event)

    def set_collapsed(self, collapsed, *, animate=True, persist=True):
        self.animation.stop()
        persist = persist and not getattr(getattr(self.window(), "review_shell", None), "focused", False)
        if collapsed and not self.collapsed:
            self.expanded_width = self.width()
            if persist:
                self.settings.setValue(self.width_key, self.expanded_width)
        self.collapsed = collapsed
        if persist:
            self.settings.setValue(self.key, collapsed)
        self.button.set_kind('expand-right' if collapsed else 'collapse-right')
        shell = getattr(self.owner, 'review_shell', None)
        if shell is None or not shell.outer_maximised:
            self.place_header_controls()
        self.content.setVisible(not collapsed)
        self.tabs.setVisible(False)
        self.setMinimumWidth(40)
        self.setMaximumWidth(self.maximum)
        target = 40 if collapsed else min(self.maximum, max(self.panel_size.minimum.width(), self.expanded_width))
        if animate and not reduced_motion(self):
            self.animation.setStartValue(self.width())
            self.animation.setEndValue(target)
            self.animation.start()
        else:
            self._resize(target)
            self._finished()


class ReviewShell(QtWidgets.QWidget):
    panel_size = WORK_SIZE

    def __init__(self, window, old_rail, centre, inspector):
        super().__init__()
        self.owner = window
        self.outer_maximised = False
        self._restore_stack = []
        self.setObjectName('ReviewShell')
        box = QtWidgets.QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(4)
        self.toolbar = ReviewToolbar()
        self.toolbar.setFixedHeight(28)
        self.rail = old_rail
        self.rail_button = tool('« Collapse', 'Collapse workflow and fractions', self.toggle_rail)
        self.rail_button.setObjectName('RailCollapseButton')
        self.rail_button.setProperty('quietCollapse', True)
        old_rail.layout().addWidget(self.rail_button)
        old_rail.layout().setContentsMargins(14, 4, 14, 6)
        old_rail.layout().itemAt(0).layout().setContentsMargins(0, 4, 0, 4)
        self.picker = RunPicker()
        self.picker.setObjectName('RunPicker')
        self.picker.setProperty('cardTitlePicker', True)
        self.picker.setMinimumWidth(110)
        self.picker.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.picker.setMinimumContentsLength(14)
        self.picker.setMaximumWidth(260)
        self.picker.setProperty('flexibleTitle', True)
        self.picker.setProperty('toolbarPinned', True)
        self.picker.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.picker.activated.connect(self.select_run)
        self.toolbar.add_control(self.picker, 'Run / fraction', -100)
        window.mode_bar.setFixedHeight(28)
        window.mode_bar.layout().setContentsMargins(1, 1, 1, 1)
        for button in window.mode_buttons.values():
            button.setMinimumWidth(0)
            button.setFixedHeight(24)
            button.setProperty("headerSegment", True)
            button.style().unpolish(button)
            button.style().polish(button)
            button.updateGeometry()
        window.mode_bar.setProperty('toolbarPinned', True)
        self.toolbar.add_control(window.mode_bar, 'View', -8)
        window.function_button.setProperty('modeToggle', False)
        self.toolbar.add_control(window.function_button, 'Functions', 4)
        self.options_button = tool('Options', 'Scale, fit and shared selection', lambda: None)
        self.options_menu = QtWidgets.QMenu(self.options_button)
        self.options_menu.addActions([window.log_action, window.fit_all_action, window.synch_action])
        self.options_menu.addSeparator()
        self.options_menu.addMenu(window.diagnostics_menu)
        navigation = self.options_menu.addMenu('Mouse mode for all plots')
        group = QtGui.QActionGroup(navigation)
        self.navigation_actions = {}
        for mode, label in (('review', 'Review / select cycles'), ('pan', 'Pan'), ('zoom', 'Box zoom')):
            action = navigation.addAction(label)
            action.setCheckable(True)
            action.setChecked(mode == 'review')
            group.addAction(action)
            action.triggered.connect(lambda _checked=False, m=mode: window.plot_wall.set_navigation_mode(m))
            self.navigation_actions[mode] = action
        self.options_menu.addSeparator()
        self.options_menu.addAction('Expand all block distributions', lambda: window.plot_wall.set_distribution_rows(True))
        self.options_menu.addAction('Collapse all block distributions', lambda: window.plot_wall.set_distribution_rows(False))
        self.options_menu.addAction('Why shared selection?', window.show_shared_selection_help)
        self.options_button.setMenu(self.options_menu)
        self.options_button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
        self.toolbar.add_control(self.options_button, 'Options', 5)
        window.undo_button = HeaderIconButton('undo', 'Undo', action=window.undo_action)
        window.redo_button = HeaderIconButton('redo', 'Redo', action=window.redo_action)
        self.undo_button, self.redo_button = window.undo_button, window.redo_button
        self.toolbar.add_stretch()
        self.toolbar.add_control(window.undo_button, 'Undo', 2)
        self.toolbar.add_control(window.redo_button, 'Redo', 3)
        self.focus_action = window._action('Focus on the plot', self.set_focus, 'Ctrl+Shift+F', checkable=True)
        self.focus_button = HeaderIconButton('focus', 'Focus on the plot', action=self.focus_action)
        self.info_button = HeaderIconButton('info', 'Run information and warnings',
                                             lambda: window.show_correction_page('Run info'))
        self.toolbar.add_control(self.info_button, 'Run information', 1)
        self.toolbar.add_control(self.focus_button, 'Focus', -5)
        self.restore_button = HeaderIconButton('restore', 'Restore side panels', self.restore_all)
        self.restore_button.setCheckable(True)
        self.restore_button.setChecked(True)
        self.restore_button.setProperty('toolbarAvailable', False)
        self.toolbar.add_control(self.restore_button, 'Restore side panels', -6)
        self.restore_button.hide()
        self.more_menu = self.toolbar.menu
        self.more_menu.addSeparator()
        self.more_menu.addActions([window.open_files_action, window.open_folder_action, window.save_action])
        self.more_menu.addSeparator()
        self.more_menu.addAction(window.reset_analysis_action)
        self.more_menu.addAction('Maximise / restore plots', self.toggle_outer)
        self.toolbar.always_overflow = True
        self.header = PanelHeader()
        self.header.setObjectName('CentreCardHeader')
        self.header.setProperty('cardHeader', True)
        self.header.setAttribute(QtCore.Qt.WidgetAttribute.WA_StyledBackground, True)
        self.header.setFixedHeight(40)
        self.header.doubleClicked.connect(self.toggle_outer)
        toolbar_row = QtWidgets.QHBoxLayout(self.header)
        toolbar_row.setContentsMargins(8, 5, 8, 5)
        toolbar_row.setSpacing(6)
        self.context_title = QtWidgets.QLabel('Import')
        self.context_title.setObjectName('WorkflowContextTitle')
        toolbar_row.addWidget(self.context_title)
        toolbar_row.addWidget(self.toolbar, 1)
        self.status_divider = control_divider()
        toolbar_row.addWidget(self.status_divider)
        self.status_divider.hide()
        window.centre_stack.currentChanged.connect(self.sync_context)
        centre.layout().insertWidget(0, self.header)
        # Old controls remain as classic fixtures; all wall commands above share
        # their actions, so shortcuts, enablement and history have one source.
        window.wall_header.hide()
        self.state = ElidedLabel('No fraction selected')
        self.state.setFixedHeight(18)
        self.state.setMinimumWidth(0)
        window.legend.hide()
        window.review_page.layout().setSpacing(2)
        centre.layout().setSpacing(2)
        window.warning_chip.hide()
        self.sync_context()
        self.focused = False
        self._focus_saved = None
        self.splitter = ReviewSplitter(window.settings)
        self.splitter.dragStarted.connect(window.plot_wall.begin_resize_preview)
        self.splitter.dragFinished.connect(window.plot_wall.finish_resize_preview)
        old_rail.setParent(self)
        # v1 cannot distinguish an intentional hide from the old hidden default.
        # Start visible once; only explicit toggles and Reset Layout write v2.
        old_rail.setVisible(window.settings.value('review/wall/rail_visible_v2', True, type=bool))
        # The outer inspector card owns its header and surface. Keep the tabs
        # in a plain content widget rather than nesting a second painted card.
        inspector.hide()
        inspector.setParent(self)
        inspector_content = QtWidgets.QWidget()
        inspector_box = QtWidgets.QVBoxLayout(inspector_content)
        inspector_box.setContentsMargins(6, 0, 6, 4)
        inspector_box.addWidget(window.inspector_tabs)
        centre.panel_size = WORK_SIZE
        centre.setMinimumWidth(WORK_SIZE.minimum.width())
        centre.setMaximumWidth(WORK_SIZE.maximum.width())
        centre.layout().setContentsMargins(0, 0, 0, 0)
        self.splitter.addWidget(centre)
        self.inspector = CollapsiblePanel(inspector_content, window.settings, window)
        window.inspector_panel = self.inspector
        self.splitter.addWidget(self.inspector)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.restore()
        self.splitter.reset_panels = self.reset_panels
        self.work_row = QtWidgets.QHBoxLayout()
        self.work_row.setContentsMargins(0, 0, 0, 0)
        self.work_row.setSpacing(10)
        self.rail_strip = QtWidgets.QFrame()
        self.rail_strip.setObjectName('RailCollapsedStrip')
        self.rail_strip.setProperty('collapsedStrip', True)
        self.rail_strip.setFixedWidth(40)
        strip_row = QtWidgets.QVBoxLayout(self.rail_strip)
        strip_row.setContentsMargins(5, 6, 5, 6)
        strip_row.setSpacing(6)
        self.rail_expand_button = HeaderIconButton('expand-left', 'Unfold workflow and fractions', self.toggle_rail)
        self.rail_expand_button.setFixedSize(28, 28)
        strip_row.addWidget(self.rail_expand_button, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        from rawtims_gui.brand_mark import BrandMark
        strip_row.addWidget(BrandMark(28), 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        strip_row.addStretch(1)
        self.rail_strip.setVisible(old_rail.isHidden())
        self.work_row.addWidget(self.rail_strip)
        self.work_row.addWidget(old_rail)
        self.work_row.addWidget(self.splitter, 1)
        box.addLayout(self.work_row, 1)
        self.layout_bar = SegmentedBar()
        self.layout_bar.setObjectName('StageSegmentBar')
        self.layout_bar.setAccessibleName('Plot layout')
        row = QtWidgets.QHBoxLayout(self.layout_bar)
        row.setContentsMargins(1, 1, 1, 1)
        row.setSpacing(1)
        buttons = QtWidgets.QButtonGroup(self.layout_bar)
        self.layout_buttons = {}
        self.layout_actions = {}
        actions = QtGui.QActionGroup(self)
        actions.setExclusive(True)
        window.view_menu.addSeparator()
        for mode, label, tip in (
            ('stacked', 'Stacked', 'Full-width plots with one shared cycle axis and block strip'),
            ('auto-fit', 'Auto-fit', 'Fit plot columns to the available width with a block strip per card'),
        ):
            button = SegmentButton()
            button.setText(label)
            button.setToolTip(tip)
            button.setAccessibleName(f'{label} plot layout')
            button.setCheckable(True)
            button.setProperty('modeToggle', True)
            buttons.addButton(button)
            row.addWidget(button)
            self.layout_bar.add_segment(button)
            button.clicked.connect(lambda _checked=False, m=mode: window.plot_wall.set_plot_layout(m))
            action = window.view_menu.addAction(f'{label} plots')
            action.setCheckable(True)
            action.setToolTip(tip)
            actions.addAction(action)
            action.triggered.connect(lambda _checked=False, m=mode: window.plot_wall.set_plot_layout(m))
            self.layout_buttons[mode] = button
            self.layout_actions[mode] = action
        window.plot_wall.layoutChanged.connect(self.sync_plot_layout)
        self.wall_actions = QtWidgets.QWidget()
        self.wall_actions.setObjectName('TripoliControls')
        self.wall_actions.setAccessibleName('Tripoli plot wall controls')
        controls = QtWidgets.QHBoxLayout(self.wall_actions)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(2)
        controls.addWidget(self.layout_bar)
        self.control_buttons = {}

        def add_control(key, label, tip, slot=None, action=None, menu=None):
            button = QtWidgets.QToolButton()
            if action is not None:
                button.setDefaultAction(action)
            elif slot is not None:
                button.clicked.connect(slot)
            if menu is not None:
                button.setMenu(menu)
                button.setPopupMode(QtWidgets.QToolButton.ToolButtonPopupMode.InstantPopup)
            button.setText(label)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            if action is not None:
                # QAction owns enablement/check state; retain the compact label
                # when its menu text or context-sensitive tooltip changes.
                def presentation():
                    button.setText(label)
                    button.setToolTip(tip + '\n' + action.toolTip())
                action.changed.connect(presentation)
                presentation()
            button.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
            button.setStyleSheet('QToolButton { padding: 2px 4px; min-width: 0; min-height: 0; font-size: 11px; }')
            controls.addWidget(button)
            self.control_buttons[key] = button
            return button

        add_control('synch', 'SYNCH', 'Tripoli: SYNCH — shared contract cycles are locked; free functions can be synced',
                    action=window.synch_action)
        add_control('chauvenet', 'Chauvenet…', 'Tripoli: Chauvenet — open Rules; choose scope, Preview, then Apply',
                    self.show_chauvenet)
        add_control('preview', 'Preview', 'Preview the selected rule in Rules (no rejections applied)',
                    window.rules_panel.preview_button.click)
        add_control('apply', 'Apply', 'Apply exactly the rule preview (undoable)', window.rules_panel.apply_button.click)
        add_control('restore', 'Restore', 'Tripoli: Restore plots — reset all plot views; keep rejections',
                    window.plot_wall.reset_views)
        add_control('reset', 'Reset data…', 'Tripoli: Reset all data — include every cycle and block of this run (undoable)',
                    action=window.reset_analysis_action)
        add_control('log', 'Log', 'Tripoli: Log — plot ln(ratio) for all ratio plots (display only)', action=window.log_action)
        add_control('fit', 'Fit all', 'Fit all points (Tripoli: Ignore Rejects off); turn off to fit accepted valid cycles (display only)',
                    action=window.fit_all_action)
        for mode, label, tip in (
            ('review', 'Sculpt', 'Tripoli: Toggle ALL Sculpting — Review / select cycles in all plots'),
            ('pan', 'Pan', 'Pan all plots (leave sculpting)'),
            ('zoom', 'Zoom', 'Box zoom in all plots'),
        ):
            add_control(mode, label, tip, action=self.navigation_actions[mode])
        add_control('plots', 'Plots', 'Choose plots (Tripoli: plot selection); uses the Functions menu',
                    menu=window.function_menu)
        add_control('stats', 'Stats', 'Open Stats to read block means, uncertainties and accepted counts',
                    lambda: self.show_inspector_tab(0))
        controls.addStretch(1)
        window.review_page.layout().insertWidget(window.review_page.layout().indexOf(window.view_stack), self.wall_actions)
        window.plot_wall.settings = window.settings
        window.plot_wall.set_plot_layout(window.settings.value(window.plot_wall.layout_key, 'stacked', type=str))
        self.centre = centre
        window.plot_wall.maximise_card = self.toggle_card
        self.max_action = window._action('Maximise Work Panel', self.maximise_focused, 'Ctrl+Shift+Return')
        self.inspector_action = window._action('Toggle Inspector', lambda: self.inspector.set_collapsed(
            not self.inspector.collapsed, animate=False), 'Ctrl+Shift+I')
        for action in (self.focus_action, self.inspector_action, self.max_action):
            window.view_menu.addAction(action)
        if window.settings.value('review/wall/focus_v1', False, type=bool):
            QtCore.QTimer.singleShot(0, self, lambda: self.set_focus(True))
        self.sync_wall_controls()

    def sync_plot_layout(self, mode):
        self.layout_buttons[mode].setChecked(True)
        self.layout_actions[mode].setChecked(True)
        self.layout_bar.select_checked()

    def show_chauvenet(self):
        self.show_inspector_tab(1)
        self.owner.rules_panel.set_rule('chauvenet')
        self.owner.rules_panel.rule_combo.setFocus()

    def show_ratio_chauvenet(self, key):
        self.show_chauvenet()
        panel = self.owner.rules_panel
        panel.function_combo.setCurrentIndex(panel.function_combo.findData('one'))
        panel.ratio_combo.setCurrentIndex(panel.ratio_combo.findData(key))

    def sync_wall_controls(self):
        window = self.owner
        for key in ('chauvenet', 'restore', 'review', 'pan', 'zoom', 'plots', 'stats'):
            self.control_buttons[key].setEnabled(window.analysis is not None)
        self.control_buttons['preview'].setEnabled(window.rules_panel.preview_button.isEnabled())
        self.control_buttons['apply'].setEnabled(window.rules_panel.apply_button.isEnabled())

    def reset_panels(self):
        self.set_focus(False)
        self.restore_all()
        self.rail.show()
        self.rail_strip.hide()
        self.owner.settings.setValue('review/wall/rail_visible_v2', True)
        self.inspector.expanded_width = self.inspector.default
        self.inspector.set_collapsed(False, animate=False)

    def fit_width(self):
        self.inspector.maximum = min(INSPECTOR_SIZE.maximum.width(), int(self.owner.width() * .30))
        if not self.inspector.collapsed and self.inspector.animation.state() != QtCore.QAbstractAnimation.State.Running:
            self.inspector.setMinimumWidth(INSPECTOR_SIZE.minimum.width())
            self.inspector.setMaximumWidth(self.inspector.maximum)

    def sync_context(self, *_):
        importing = self.owner.centre_stack.currentWidget() is self.owner.import_page
        self.context_title.setVisible(importing)
        for widget in (self.picker, self.owner.mode_bar, self.owner.function_button, self.options_button,
                       self.undo_button, self.redo_button, self.info_button):
            widget.setProperty("toolbarAvailable", not importing)
            widget.setVisible(not importing)
        self.toolbar.reflow()

    def fit_controls(self):
        self.toolbar.reflow()

    def toggle_rail(self):
        self.rail.setVisible(self.rail.isHidden())
        self.rail_strip.setVisible(self.rail.isHidden())
        if not self.focused:
            self.owner.settings.setValue('review/wall/rail_visible_v2', not self.rail.isHidden())

    def set_focus(self, enabled):
        """Studio 780498c / 17c970a: mark folded before changing geometry.

        Keep the saved user widths separate from transient Focus geometry.
        Unfolding either handle affects only its own panel.
        """
        enabled = bool(enabled)
        if enabled == self.focused:
            return
        self.restore_all()
        self.focused = enabled
        self.focus_action.setChecked(enabled)
        if enabled:
            self._focus_saved = (self.splitter.sizes(), self.inspector.collapsed,
                                 self.inspector.expanded_width, not self.rail.isHidden())
            self.splitter.transient = True
            self.rail.hide()
            self.rail_strip.show()
            self.inspector.set_collapsed(True, animate=False, persist=False)
        else:
            sizes, collapsed, expanded, rail_visible = self._focus_saved
            self.rail.setVisible(rail_visible)
            self.rail_strip.setVisible(not rail_visible)
            self.inspector.expanded_width = expanded
            self.inspector.set_collapsed(collapsed, animate=False, persist=False)
            self.splitter.setSizes(sizes)
            self.splitter.transient = False
        self.owner.settings.setValue('review/wall/focus_v1', enabled)

    def show_inspector_tab(self, index):
        self.owner.inspector_tabs.setCurrentIndex(index)
        self.inspector.set_collapsed(False, animate=False)

    def select_run(self, index):
        data = self.picker.itemData(index)
        if data:
            self.restore_all()
            self.owner.select_run(*data)

    def refresh(self, *, statuses=None):
        window = self.owner
        self.sync_wall_controls()
        self.picker.blockSignals(True)
        choices = []
        for fraction in sorted(window.workspace.fractions, key=lambda f: natural_sort_key(f.fraction_id)):
            for element, analysis in (('Pb', fraction.pb), ('U', fraction.u)):
                if analysis is not None:
                    choices.append((f'{fraction.fraction_id} · {element}', (fraction, element), analysis.run.raw.name))
        signature = tuple((label, id(pair[0]), pair[1], tip) for label, pair, tip in choices)
        if getattr(self, '_picker_signature', None) != signature:
            self.picker.clear()
            for label, pair, tip in choices:
                self.picker.addItem(label, pair)
                self.picker.setItemData(self.picker.count()-1, tip, QtCore.Qt.ItemDataRole.ToolTipRole)
            self._picker_signature = signature
        for index, (_label, pair, _tip) in enumerate(choices):
            if window.current == pair:
                self.picker.setCurrentIndex(index)
        self.picker.blockSignals(False)
        if window.current:
            state, reasons = (statuses[id(window.current[0])] if statuses is not None
                              else window.workspace.fraction_status(window.current[0]))
            used, total = window.cycles_used()
            self.state.setText(f'● {state.capitalize()} · {used}/{total} cycles used · History {window.analysis.history_count}'
                               + (' · redo available' if window.analysis.can_redo else '')
                               + '     ■ used   □ excluded   SE · 1σ · 2σ     ⌘-click / ⇧-drag select · Delete reject · B block')
            self.state.setToolTip(('\n'.join(reasons) or 'Fraction ready for export') + '\n' + window.legend.toolTip())
            set_style(self.state, f'font-size: 10px; color: {active_theme().muted};')
        else:
            self.state.setText('No fraction selected')
        locked = window.analysis is not None and not window.synch_action.isEnabled()
        set_style(window.synch_button,
            f'QToolButton {{ background: transparent; border: none; color: {active_theme().muted}; font-weight: normal; }}'
            if locked else '')
        warnings = window.analysis.run.warnings if window.analysis is not None else []
        self.info_button.set_count(len(warnings), warning=bool(warnings))
        self.info_button.setToolTip('\n'.join(warnings) if warnings else 'Run information and method')
        self.toolbar.entries = [(w, menu, content, -4 if warnings else 1) if w is self.info_button
                                else (w, menu, content, priority)
                                for w, menu, content, priority in self.toolbar.entries]
        window.warning_chip.hide()
        self.fit_controls()

    def _snapshot(self):
        self._restore_stack.append((self.outer_maximised, self.owner.plot_wall.maximised, self.splitter.sizes(),
                                    (not self.rail.isHidden(), not self.rail_strip.isHidden())))

    def _apply(self, outer, card, sizes=None, rail_visibility=None):
        self.splitter.transient = outer or self.focused
        self.outer_maximised = outer
        self.restore_button.setProperty('toolbarAvailable', outer)
        self.restore_button.setVisible(outer)
        self.status_divider.setVisible(outer)
        self.inspector.setVisible(not outer)
        self.place_header_controls()
        if outer:
            self.rail.hide()
            self.rail_strip.hide()
        elif rail_visibility is not None:
            self.rail.setVisible(rail_visibility[0])
            self.rail_strip.setVisible(rail_visibility[1])
        self.owner.plot_wall.maximised = card
        if sizes and not outer:
            self.splitter.setSizes(sizes)
        self.owner.plot_wall._relayout()

    def place_header_controls(self):
        if self.outer_maximised:
            self.owner.place_header_controls(self.header.layout())
        else:
            self.inspector.place_header_controls()
        self.toolbar.reflow()

    def toggle_card(self, card):
        if self.owner.plot_wall.maximised is card:
            self.restore()
        else:
            self._snapshot()
            self._apply(True, card)

    def toggle_outer(self):
        if self.outer_maximised and self.owner.plot_wall.maximised is None:
            self.restore()
        else:
            self._snapshot()
            self._apply(True, None)

    def maximise_focused(self):
        widget = QtWidgets.QApplication.focusWidget()
        # Focus in another panel must not prevent a hovered plot from maximising.
        for candidate in (widget, QtWidgets.QApplication.widgetAt(QtGui.QCursor.pos())):
            for card in self.owner.plot_wall.cards:
                if candidate is card or (candidate is not None and card.isAncestorOf(candidate)):
                    self.toggle_card(card)
                    return
            header = self.owner.wall_header
            if candidate is header or (candidate is not None and header.isAncestorOf(candidate)):
                self.toggle_outer()
                return
        self.toggle_outer()

    def restore(self):
        if not self._restore_stack:
            return False
        outer, card, sizes, rail_visibility = self._restore_stack.pop()
        self._apply(outer, card, sizes, rail_visibility)
        return True

    def restore_all(self):
        while self.restore():
            pass
