"""Distribution review surfaces. All edits use MainWindow's existing preview path.

KDEs are display-only; expected widths, residuals and flags come from the engine.
The lightweight block row paints in the cycle ViewBox's coordinates and keeps a
bounded, per-block cache. There is no observed-width fallback for expected noise.
"""
from __future__ import annotations

import math
from statistics import NormalDist

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims.distribution import PrecisionCache, describe
from rawtims.expected_sigma import ExpectedUnavailable
from rawtims.stats import describe as empirical_stats
from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.plots import CyclePlot, format_number, style_plot_axes
from rawtims_gui.rules_panel import describe_op
from rawtims_gui.studio.theme import active_theme, theme_color

EXPECTED_RULES = {"expected_sigma_k": "4 × expected σ (one pass)",
                  "expected_chauvenet": "Chauvenet (expected σ)",
                  "expected_sigma_3": "3 × expected σ (one pass)"}


def diagnostics(analysis, key):
    try:
        return analysis.distribution(key), ""
    except ExpectedUnavailable as error:
        return None, str(error).replace("expected unavailable: ", "")


def verdict(stats):
    if stats.reason:
        return 'Spread unavailable — ' + stats.reason
    lo, hi = stats.spread_interval
    status = "Pass" if lo <= stats.spread <= hi else "Attention"
    return f"{stats.spread:.2f}× expected · {status} (95% {lo:.2f}–{hi:.2f}×)"


def flag_text(stats):
    if stats is None:
        return "Expected unavailable"
    details = []
    if "spread" in stats.flags:
        details.append(f"Spread {stats.spread:.2f}× expected (95% upper {stats.spread_interval[1]:.2f}×)")
    if "drift" in stats.flags:
        details.append(f"Drift {stats.drift_slope:+.4g}/cycle; SE {stats.drift_se:.3g}; p={stats.drift_p:.3g}")
    if "two_clusters" in stats.flags:
        c = stats.clusters
        details.append(f"Two clusters: ΔBIC {c['delta_bic']:.1f}; separation {c['separation']:.2f} SD; smaller weight {c['min_weight']:.2f} (exploratory)")
    return "\n".join(details) or (stats.reason or "Within expected spread; no block flags")


def cut_k(window, n):
    proposal = window.current_proposal()
    if proposal is not None and proposal.rule == "expected_chauvenet":
        return NormalDist().inv_cdf(1 - proposal.params.get("probability", .5) / (2 * max(n, 1)))
    if proposal is not None and proposal.rule == "expected_sigma_k":
        return proposal.params.get("k", 4.)
    rules = getattr(window, "distribution_workspace", None)
    if rules and window.plot_mode == 'distributions':
        if rules.rule.currentData() == 'expected_chauvenet':
            return NormalDist().inv_cdf(1 - .5 / (2 * max(n, 1)))
        if rules.rule.currentData() == 'expected_sigma_3':
            return 3.
    return 4.


def kde(values):
    """A small deterministic Gaussian KDE; no scipy or change to analysis data."""
    y = np.asarray(values)
    y = y[np.isfinite(y)]
    if not len(y):
        return np.array([]), np.array([]), np.array([])
    q = np.quantile(y, [.25, .5, .75])
    sd = float(np.std(y))
    bw = max(.9 * min(sd, (q[2]-q[0])/1.34 or sd) * len(y)**(-.2), abs(float(q[1]))*1e-8, 1e-12)
    grid = np.linspace(y.min()-2*bw, y.max()+2*bw, 64)
    density = np.exp(-.5*((grid[:, None]-y)/bw)**2).mean(axis=1)/(bw*math.sqrt(2*math.pi))
    return grid, density, q


class BlockDistributions(QtWidgets.QWidget):
    """120 logical pixels, exact scatter x alignment and shared display y range."""
    def __init__(self, plot, parent=None):
        super().__init__(parent)
        self.plot = plot
        self.setFixedHeight(120)
        self.setMinimumWidth(0)
        self.setAccessibleName(f"Per-block distributions for {plot.key}")
        self.setToolTip("Block KDE and interquartile box · same x and y ranges as cycle plot.\nExpected ±1σ / ±2σ bands; dashed objective cut. Flags never reject cycles.")
        self.cache = {}
        self.recomputed = 0
        self.state = None
        self.result = None
        self.reason = ""
        plot.view_box.sigRangeChanged.connect(self.update)
        plot.view_box.sigResized.connect(self.update)

    def refresh(self, state, result=None, reason=""):
        self.state, self.result, self.reason = state, result, reason
        analysis = state.analysis
        identity = (id(analysis), id(analysis.values))
        if getattr(self, '_identity', None) != identity:
            self.cache.clear()
            self._identity = identity
        for block in analysis.blocks:
            rows = np.flatnonzero((analysis.run.block == block) & analysis.included_for(self.plot.key))
            values = analysis.column(self.plot.key)[rows]
            signature = (rows.tobytes(), values.tobytes())
            if block not in self.cache or self.cache[block][0] != signature:
                self.cache[block] = (signature, kde(values))
                self.recomputed += 1
        self.prepare_paths()
        self.update()

    def axis_rect(self):
        vb = self.plot.view_box
        offset = self.mapFromGlobal(self.plot.viewport().mapToGlobal(QtCore.QPoint())).x()
        left = offset + vb.mapViewToScene(QtCore.QPointF(vb.viewRange()[0][0], 0)).x()
        return QtCore.QRectF(left, 14, vb.width(), self.height()-18)

    def cycle_x(self, x):
        if hasattr(self, '_paint_geometry'):
            r, x0, x1, _, _ = self._paint_geometry
            return r.left() + (float(x)-x0)/(x1-x0)*r.width()
        offset = self.mapFromGlobal(self.plot.viewport().mapToGlobal(QtCore.QPoint())).x()
        return offset + self.plot.view_box.mapViewToScene(QtCore.QPointF(float(x), 0)).x()

    def display_y(self, value):
        value = self.plot.transform_stat(float(value))
        if hasattr(self, '_paint_geometry'):
            r, _, _, lo, hi = self._paint_geometry
        else:
            lo, hi = self.plot.view_box.viewRange()[1]
            r = self.axis_rect()
        return r.bottom() - (value-lo)/(hi-lo)*r.height() if math.isfinite(value) and hi > lo else math.nan

    def block_span(self, block):
        rows = np.flatnonzero(self.state.analysis.run.block == block)
        cycles = self.plot._cycles[rows]
        return self.cycle_x(cycles.min()-.5), self.cycle_x(cycles.max()+.5)

    def event(self, event):
        if event.type() == QtCore.QEvent.Type.ToolTip and self.state is not None:
            for block in self.state.analysis.blocks:
                left, right = self.block_span(block)
                if left <= event.pos().x() <= right:
                    stats = self.result.blocks.get(block) if self.result else None
                    QtWidgets.QToolTip.showText(event.globalPos(), f'Block {block}\n{flag_text(stats)}\nFlags never reject cycles.', self)
                    return True
        return super().event(event)

    def _polygon(self, xs, ys, close=True):
        path = QtGui.QPainterPath()
        points = []
        for x, y in zip(xs, ys):
            transformed = self.plot.transform_stat(float(y))
            if math.isfinite(transformed):
                points.append(QtCore.QPointF(float(x), transformed))
        if points:
            path.addPolygon(QtGui.QPolygonF(points))
            if close:
                path.closeSubpath()
        return path

    def prepare_paths(self):
        a = self.state.analysis
        mode = (self.plot._log, self.plot._inverted, self.plot._cycles.tobytes())
        if getattr(self, '_path_mode', None) != mode:
            self._paths = {}
            self._expected_signature = None
            self._path_mode = mode
        for block, (signature, (grid, density, q)) in self.cache.items():
            if block in self._paths and self._paths[block][0] == signature:
                continue
            rows = np.flatnonzero(a.run.block == block)
            cycles = self.plot._cycles[rows]
            x0, x1 = cycles.min()-.5, cycles.max()+.5
            mid = (x0+x1)/2
            ds = density/max(density)*(x1-x0)*.42 if len(density) else np.array([])
            shape = self._polygon(np.r_[mid-ds, (mid+ds)[::-1]], np.r_[grid, grid[::-1]])
            self._paths[block] = (signature, shape, mid, x0, x1, q)
        k = cut_k(self.window(), self.result.run.n) if self.result else 4.
        signature = (id(self.result), k, mode)
        if signature != self._expected_signature:
            self._expected_paths, self._cuts = [], []
            if self.result:
                mean = self.result.run.mean
                sigma = a.expected_sigma().sigma(self.plot.key)
                cycles = self.plot._cycles
                for mult in (2, 1):
                    self._expected_paths.append(self._polygon(np.r_[cycles, cycles[::-1]],
                        np.r_[mean-mult*sigma, (mean+mult*sigma)[::-1]]))
                sd = np.sqrt(np.maximum(sigma*sigma-self.result.run.mean_se**2, 0))
                for sign in (-1, 1):
                    self._cuts.append(self._polygon(cycles, mean+sign*k*sd, close=False))
            self._expected_signature = signature

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        pal = plot_palette()
        p.fillRect(self.rect(), theme_color(pal.background))
        p.setPen(theme_color(pal.muted))
        font = p.font()
        font.setPointSizeF(8)
        p.setFont(font)
        caption = ('updating expected diagnostics…' if getattr(self, 'pending', False) else
                   'expected ±1σ / ±2σ' if self.result else 'expected unavailable' if self.reason else 'updating diagnostics…')
        p.drawText(5, 11, 'Blocks · ' + caption)
        if self.state is None:
            p.end()
            return
        rect = self.axis_rect()
        (x0, x1), (y0, y1) = self.plot.view_box.viewRange()
        if x1 <= x0 or y1 <= y0:
            p.end()
            return
        sx, sy = rect.width()/(x1-x0), rect.height()/(y1-y0)
        transform = QtGui.QTransform(sx, 0, 0, -sy, rect.left()-x0*sx, rect.bottom()+y0*sy)
        p.save()
        p.setClipRect(rect)
        p.setWorldTransform(transform)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        for path, color in zip(self._expected_paths, (pal.band2sigma, pal.band1sigma)):
            p.fillPath(path, theme_color(color))
        pen = QtGui.QPen(theme_color(pal.preview), 1, QtCore.Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        p.setPen(pen)
        for path in self._cuts:
            p.drawPath(path)
        for block, (_, path, mid, start, end, q) in self._paths.items():
            stats = self.result.blocks.get(block) if self.result else None
            flagged = stats is not None and bool(stats.flags)
            color = pal.preview if flagged else pal.axisText
            shade = theme_color(color)
            shade.setAlpha(40)
            if flagged:
                tint = theme_color(pal.preview)
                tint.setAlpha(18)
                p.fillRect(QtCore.QRectF(start, y0, end-start, y1-y0), tint)
            pen = QtGui.QPen(theme_color(color), 1)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.fillPath(path, shade)
            p.drawPath(path)
            if len(q):
                low, med, high = sorted(self.plot.transform_stat(float(v)) for v in q)
                if all(math.isfinite(v) for v in (low, med, high)):
                    box = QtCore.QRectF(mid-3/sx, low, 6/sx, max(1/sy, high-low))
                    p.fillRect(box, theme_color(pal.background))
                    p.drawRect(box)
                    p.drawLine(QtCore.QPointF(mid-5/sx, med), QtCore.QPointF(mid+5/sx, med))
            separator = QtGui.QPen(theme_color(pal.axisLine), 1, QtCore.Qt.PenStyle.DashLine)
            separator.setCosmetic(True)
            p.setPen(separator)
            p.drawLine(QtCore.QPointF(start, y0), QtCore.QPointF(start, y1))
        pen = QtGui.QPen(theme_color(pal.preview), 1.6)
        pen.setCosmetic(True)
        p.setPen(pen)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        a = self.state.analysis
        for row in self.state.preview.get(self.plot.key, ()):
            y = self.plot.transform_stat(float(a.column(self.plot.key)[row]))
            if math.isfinite(y):
                p.drawRect(QtCore.QRectF(self.plot._cycles[row]-3/sx, y-3/sy, 6/sx, 6/sy))
        p.restore()
        p.setPen(theme_color(pal.axisLine))
        p.drawRect(rect)
        p.end()


class DistributionSpark(QtWidgets.QStyledItemDelegate):
    """Paint inside the table's cell rectangle, without deferred child geometry."""
    def paint(self, p, option, index):
        super().paint(p, option, index)
        data = index.data(QtCore.Qt.ItemDataRole.UserRole)
        if not data or not data[0]:
            return
        density, flagged = data
        rect = option.rect.adjusted(3, 3, -3, -3)
        p.save()
        p.setClipRect(option.rect)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = plot_palette()
        color = pal.preview if flagged else pal.axisText
        points = [QtCore.QPointF(rect.left()+i/(len(density)-1)*rect.width(), rect.bottom()-d/max(density)*rect.height())
                  for i, d in enumerate(density)]
        p.setPen(QtGui.QPen(theme_color(color), 1))
        fill = theme_color(color)
        fill.setAlpha(35)
        p.setBrush(fill)
        p.drawPolygon(QtGui.QPolygonF([rect.bottomLeft(), *points, rect.bottomRight()]))
        p.restore()


class DistributionsWorkspace(QtWidgets.QWidget):
    """One-ratio workspace with a shared, fingerprint-bound objective preview."""
    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.key = None
        self.plot = None
        self._comparison = None
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        nav = QtWidgets.QHBoxLayout()
        self.back = QtWidgets.QPushButton("← Ratios wall")
        self.back.clicked.connect(lambda: window.set_plot_mode('ratios'))
        self.previous = QtWidgets.QPushButton("‹")
        self.next = QtWidgets.QPushButton("›")
        self.previous.setFixedWidth(32)
        self.next.setFixedWidth(32)
        for button in (self.previous, self.next):
            button.setFixedHeight(32)
            button.setStyleSheet('QPushButton { padding: 0; min-width: 30px; }')
        self.previous.clicked.connect(lambda: self.step(-1))
        self.next.clicked.connect(lambda: self.step(1))
        self.ratio = QtWidgets.QComboBox()
        self.ratio.setMinimumWidth(140)
        self.ratio.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        self.ratio.setFixedWidth(180)
        self.ratio.activated.connect(lambda: self.open(self.ratio.currentData()))
        for widget, name in ((self.back, 'Back to ratios wall'), (self.previous, 'Previous distribution ratio'),
                             (self.next, 'Next distribution ratio'), (self.ratio, 'Distribution ratio')):
            widget.setAccessibleName(name)
        for widget in (self.back, self.previous, self.ratio, self.next):
            nav.addWidget(widget)
        nav.addStretch()
        outer.addLayout(nav)
        self.split = QtWidgets.QSplitter()
        outer.addWidget(self.split, 1)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.content = QtWidgets.QWidget()
        self.content.setMinimumWidth(320)
        self.content_layout = QtWidgets.QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(4, 4, 4, 4)
        self.summary = QtWidgets.QLabel()
        self.summary.setWordWrap(True)
        self.content_layout.addWidget(self.summary)
        self.top = QtWidgets.QWidget()
        self.top_layout = QtWidgets.QHBoxLayout(self.top)
        self.top_layout.setContentsMargins(0, 0, 0, 0)
        self.top_layout.setSpacing(2)
        self.histogram = pg.PlotWidget(self.top)
        self.histogram.setMinimumWidth(120)
        self.histogram.setMaximumWidth(320)
        self.histogram.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        self.histogram.setMouseEnabled(x=False, y=False)
        self.histogram.setMenuEnabled(False)
        self.histogram.hideButtons()
        self.histogram.getPlotItem().hideAxis('left')
        self.histogram.setLabel('bottom', 'Density')
        self.top.setFixedHeight(280)
        self.content_layout.addWidget(self.top)
        self.legend = QtWidgets.QLabel('Whole-run histogram + KDE · teal: expected counting normal · amber: pending preview')
        self.legend.setWordWrap(True)
        self.content_layout.addWidget(self.legend)
        self.bottom = QtWidgets.QWidget()
        self.bottom_layout = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight, self.bottom)
        self.bottom_layout.setContentsMargins(0, 0, 0, 0)
        self.qq = pg.PlotWidget()
        self.qq.setMinimumSize(260, 280)
        self.qq.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.qq.setLabel('bottom', 'Expected normal quantile (σ)')
        self.qq.setLabel('left', 'Observed residual (σ expected)')
        self.qq.setTitle('Q–Q vs expected normal', size='10pt')
        self.qq.setMouseEnabled(x=False, y=False)
        self.qq.setMenuEnabled(False)
        self.qq.hideButtons()
        self.table = QtWidgets.QTableWidget(0, 7)
        self.table.setAccessibleName('Per-block expected-noise diagnostics')
        self.table.setHorizontalHeaderLabels(['Block', 'n', 'Spread / exp', 'Skew', 'Drift /cyc', 'Distribution', 'Flag'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setMinimumSize(310, 280)
        self.table.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.setItemDelegateForColumn(5, DistributionSpark(self.table))
        self.table.cellClicked.connect(self.highlight_block)
        self.table.cellDoubleClicked.connect(lambda row, col: window.toggle_block(int(self.table.item(row, 0).text())))
        self.table.setToolTip('Click to highlight a block; double-click toggles its shared inclusion. Flags alone never reject.')
        self.bottom_layout.addWidget(self.qq, 1)
        self.bottom_layout.addWidget(self.table, 2)
        self.content_layout.addWidget(self.bottom)
        scroll.setWidget(self.content)
        self.split.addWidget(scroll)
        panel_scroll = QtWidgets.QScrollArea()
        panel_scroll.setWidgetResizable(True)
        panel_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        panel_scroll.setMinimumWidth(280)
        panel_scroll.setMaximumWidth(390)
        self.panel = QtWidgets.QWidget()
        self.panel.setObjectName('DistributionObjectivePanel')
        panel = QtWidgets.QVBoxLayout(self.panel)
        panel.setContentsMargins(10, 6, 10, 6)
        title = QtWidgets.QLabel('Objective filter')
        title.setStyleSheet('font-size: 16px; font-weight: 600')
        panel.addWidget(title)
        caption = QtWidgets.QLabel('Expected counting noise · one pass\nWhole run · block flags are review only')
        caption.setWordWrap(True)
        panel.addWidget(caption)
        self.rule = QtWidgets.QComboBox()
        for key, label in EXPECTED_RULES.items():
            self.rule.addItem(label, key)
        self.rule.setAccessibleName('Objective rejection rule')
        self.rule.setMinimumWidth(0)
        self.rule.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.rule.currentIndexChanged.connect(window.discard_preview)
        self.rule.currentIndexChanged.connect(lambda: self.timer.start())
        panel.addWidget(self.rule)
        self.expected = QtWidgets.QLabel()
        self.expected.setWordWrap(True)
        panel.addWidget(self.expected)
        buttons = QtWidgets.QHBoxLayout()
        self.preview = QtWidgets.QPushButton('Preview')
        self.apply = QtWidgets.QPushButton('Apply')
        self.apply.setProperty('accent', True)
        self.discard = QtWidgets.QPushButton('Discard')
        for button in (self.preview, self.apply, self.discard):
            button.setMinimumWidth(62)
            button.setAccessibleName('Objective filter ' + button.text())
            buttons.addWidget(button)
        panel.addLayout(buttons)
        self.preview.clicked.connect(lambda: window.preview_objective(self.rule.currentData()))
        self.apply.clicked.connect(window.apply_preview)
        self.discard.clicked.connect(window.discard_preview)
        self.preview_info = QtWidgets.QLabel()
        self.preview_info.setWordWrap(True)
        self.preview_info.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        panel.addWidget(self.preview_info)
        self.comparison = QtWidgets.QLabel()
        self.comparison.setWordWrap(True)
        self.comparison.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.comparison.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        panel.addWidget(self.comparison)
        panel.addWidget(QtWidgets.QLabel('History · Undo / Redo in toolbar'))
        self.history = QtWidgets.QLabel()
        self.history.setWordWrap(True)
        self.history.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        panel.addWidget(self.history)
        panel.addStretch()
        panel_scroll.setWidget(self.panel)
        self.split.addWidget(panel_scroll)
        self.split.setSizes([850, 330])
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.refresh_heavy)

    def keys(self):
        a = self.owner.analysis
        return list(dict.fromkeys([*a.group_keys, *a.ratio_keys])) if a else []

    def open(self, key=None):
        keys = self.keys()
        if not keys:
            self.key = None
            for control in (self.preview, self.apply, self.discard, self.rule, self.ratio, self.previous, self.next):
                control.setEnabled(False)
            if self.plot is not None:
                self.top_layout.removeWidget(self.plot)
                self.plot.hide()
                self.plot.deleteLater()
                self.plot = None
            self._cut_lines = []
            self.histogram.clear()
            self.qq.clear()
            self.table.setRowCount(0)
            self.ratio.clear()
            self.summary.setText('No ratio selected · open a run')
            self.expected.setText('Expected noise unavailable · no run selected')
            self.comparison.clear()
            self.preview_info.clear()
            self.history.clear()
            return
        for control in (self.ratio, self.previous, self.next):
            control.setEnabled(True)
        key = key if key in keys else keys[0]
        self.ratio.blockSignals(True)
        self.ratio.clear()
        for k in keys:
            self.ratio.addItem(k, k)
        self.ratio.setCurrentIndex(keys.index(key))
        self.ratio.blockSignals(False)
        if self.key != key or self.plot is None:
            if self.plot:
                self.top_layout.removeWidget(self.plot)
                self.plot.hide()
                self.plot.deleteLater()
            self.key = key
            self._cut_lines = []
            self.plot = CyclePlot(key)
            self.plot.external_title = True
            self.plot.log_override = False
            self.plot.invert_override = False
            self.plot.getPlotItem().setTitle(None)
            self.plot.setMinimumHeight(240)
            self.plot.toggleRequested.connect(self.owner.request_toggle)
            self.plot.selectRequested.connect(self.owner.request_select)
            self.plot.blockToggleRequested.connect(self.owner.request_block_toggle)
            self.top_layout.insertWidget(0, self.plot, 3)
            self.top_layout.addWidget(self.histogram, 1)
            self.histogram.setYLink(self.plot)
        self.owner.focus_key = key
        self.refresh()
        self.refresh_heavy()

    def step(self, amount):
        keys = self.keys()
        if self.key in keys:
            self.open(keys[(keys.index(self.key)+amount) % len(keys)])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1300
        self.bottom_layout.setDirection(QtWidgets.QBoxLayout.Direction.TopToBottom if narrow else QtWidgets.QBoxLayout.Direction.LeftToRight)
        self.bottom.setFixedHeight(700 if narrow else 350)

    def refresh(self):
        if not self.owner.analysis or not self.key:
            self.open()
            return
        if self.key not in self.keys():
            self.open()
            return
        state = self.owner._state()
        self.plot.update_state(state)
        self.apply.setEnabled(self.owner.current_proposal() is not None and not self.owner.current_proposal().is_empty)
        self.discard.setEnabled(self.owner.current_proposal() is not None)
        self.timer.start()

    def refresh_heavy(self):
        self.timer.stop()
        a = self.owner.analysis
        if a is None or self.key is None:
            return
        result, reason = diagnostics(a, self.key)
        s = a.stats(self.key)
        summary = f'{self.key} · {format_number(s.mean)} ± {format_number(s.se_pct, 3)}% SE · n {s.n_used}/{s.n_total}'
        self.summary.setText(summary + '\n' + (verdict(result.run) if result else 'expected unavailable — ' + reason))
        self.preview.setEnabled(bool(result) and all(k in a.expected_sigma().factors for k in (a.group_keys or [self.key])))
        self.rule.setEnabled(self.preview.isEnabled())
        self.expected.setText(('Expected σ unavailable — ' + reason) if not result else
                              f'Expected 1σ: {format_number(float(np.nanmedian(a.expected_sigma().sigma(self.key))))} (median cycle noise)\n95% spread range is a null acceptance interval, not a confidence interval.\nSYNCH locked · evaluated union across mapped ratios.')
        if result and not self.preview.isEnabled():
            self.expected.setText(self.expected.text() + '\nGroup filter unavailable: ' + '; '.join(a.expected_sigma().reasons.get(k, k) for k in a.group_keys if k not in a.expected_sigma().factors))
        self.draw_distribution(result)
        self.legend.setText('Whole-run histogram + KDE · teal: expected counting normal · amber: pending preview' if result else
                            'Whole-run histogram + KDE · expected normal unavailable · ' + reason)
        self.draw_qq(result)
        self.fill_blocks(result)
        self.fill_preview()
        history = list(a._history_view())
        self.history.setText('Opened · every valid cycle included\n' + '\n'.join(f'{i+1}. {describe_op(a, op)}' for i, op in enumerate(history)))
        pal = plot_palette()
        self.panel.setStyleSheet(f'#DistributionObjectivePanel {{ background: {pal.background}; }}')
        self.preview_info.setStyleSheet(f'color: {pal.preview}; border: 1px solid {pal.preview}; border-radius: 6px; padding: 6px;'
                                       if self.owner.current_proposal() else '')

    def draw_distribution(self, result):
        a = self.owner.analysis
        pal = plot_palette()
        self.histogram.clear()
        self.histogram.setBackground(pal.background)
        style_plot_axes(self.histogram)
        for old in getattr(self, '_cut_lines', []):
            self.plot.removeItem(old)
        self._cut_lines = []
        values = a.column(self.key)[a.included_for(self.key)]
        values = values[np.isfinite(values)]
        if not len(values):
            return
        grid, density, _ = kde(values)
        counts, edges = np.histogram(values, bins=min(24, max(5, round(math.sqrt(len(values))))), density=True)
        bars = pg.BarGraphItem(x0=np.zeros(len(counts)), x1=counts, y0=edges[:-1], y1=edges[1:],
                               brush=pg.mkBrush(theme_color(pal.hoverGuide)), pen=pg.mkPen(pal.axisText, width=1))
        self.histogram.addItem(bars)
        self.histogram.plot(density, grid, pen=pg.mkPen(pal.axisText, width=1.5))
        if result:
            # A mixture of the engine's pointwise expected normals handles heteroscedasticity.
            rows = result.run.rows
            sd = a.expected_sigma().sigma(self.key)[rows]
            lo, hi = self.plot.view_box.viewRange()[1]
            y = np.linspace(lo, hi, 256)
            normal = (np.exp(-.5*((y[:, None]-result.run.mean)/sd)**2)/(sd*math.sqrt(2*math.pi))).mean(axis=1)
            self.histogram.plot(normal, y, pen=pg.mkPen('#00877f' if active_theme().name == 'light' else '#54d9c5', width=2))
        if result:
            sd = a.expected_sigma().sigma(self.key)
            residual_sd = np.sqrt(np.maximum(sd*sd-result.run.mean_se**2, 0))
            k = cut_k(self.owner, result.run.n)
            for sign in (-1, 1):
                line = pg.PlotCurveItem(a.run.cycle, result.run.mean+sign*k*residual_sd,
                                       pen=pg.mkPen(pal.preview, style=QtCore.Qt.PenStyle.DashLine))
                self.plot.addItem(line, ignoreBounds=True)
                self._cut_lines.append(line)
        proposal = self.owner.current_proposal()
        if proposal:
            targets = self.owner.preview_rows().get(self.key, ())
            y = a.column(self.key)[list(targets)]
            self.histogram.plot(np.zeros(len(y)), y, pen=None, symbol='s', symbolSize=7,
                                symbolPen=pg.mkPen(pal.preview, width=1.6), symbolBrush=pg.mkBrush(None))
        self.histogram.enableAutoRange(axis='x')

    def draw_qq(self, result):
        pal = plot_palette()
        self.qq.clear()
        self.qq.setBackground(pal.background)
        style_plot_axes(self.qq)
        if result is None:
            self.qq.setTitle('Q–Q unavailable · expected noise required', size='9pt', color=pal.text)
            return
        self.qq.setTitle('Q–Q vs expected normal · tails are review evidence', size='9pt', color=pal.text)
        z = result.run.standardized_residuals
        order = np.argsort(z)
        y = z[order]
        x = np.array([NormalDist().inv_cdf((i+.5)/len(z)) for i in range(len(z))])
        bound = max(4, float(np.max(abs(z))) if len(z) else 4)
        self.qq.plot([-bound, bound], [-bound, bound], pen=pg.mkPen('#00877f' if active_theme().name == 'light' else '#54d9c5', width=2))
        self.qq.plot(x, y, pen=None, symbol='s', symbolSize=3, symbolBrush=pal.included, symbolPen=None)
        targets = self.owner.preview_rows().get(self.key, ())
        mask = np.isin(result.run.rows[order], list(targets))
        self.qq.plot(x[mask], y[mask], pen=None, symbol='s', symbolSize=9, symbolBrush=None, symbolPen=pg.mkPen(pal.preview, width=1.5))
        k = cut_k(self.owner, len(z))
        for sign in (-1, 1):
            self.qq.addItem(pg.InfiniteLine(sign*k, angle=0, pen=pg.mkPen(pal.preview, style=QtCore.Qt.PenStyle.DashLine)))
        xbound = max(3.5, float(np.max(abs(x)))+.15 if len(x) else 3.5)
        self.qq.setXRange(-xbound, xbound)
        self.qq.setYRange(-bound, bound)

    def fill_blocks(self, result):
        a = self.owner.analysis
        self.table.setRowCount(len(a.blocks))
        for row, block in enumerate(a.blocks):
            stats = result.blocks[block] if result else None
            rows = np.flatnonzero((a.run.block == block) & a.included_for(self.key))
            cells = [str(int(block)), str(len(rows)), format_number(stats.spread, 3) + '×' if stats else '—',
                     format_number(stats.skew, 3) if stats else '—', format_number(stats.drift_slope, 3) if stats else '—', '',
                     ', '.join(f.replace('_', ' ') for f in stats.flags) if stats and stats.flags else 'OK' if stats else 'unavailable']
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                item.setToolTip(flag_text(stats))
                if stats and stats.flags:
                    item.setForeground(theme_color(plot_palette().preview))
                self.table.setItem(row, col, item)
            _, density, _ = kde(a.column(self.key)[rows])
            self.table.item(row, 5).setData(QtCore.Qt.ItemDataRole.UserRole, (density.tolist(), bool(stats and stats.flags)))

    def highlight_block(self, row, col):
        block = int(self.table.item(row, 0).text())
        rows = np.flatnonzero(self.owner.analysis.run.block == block)
        self.owner.request_select(self.key, rows.tolist(), False)

    def fill_preview(self):
        proposal = self.owner.current_proposal()
        a = self.owner.analysis
        if proposal is None:
            self.preview_info.setText('Preview first. Apply records exactly the staged cycles; Undo restores them.')
            self.comparison.clear()
            self._comparison = None
            return
        cycles = ', '.join(str(int(a.run.cycle[r])) for r in proposal.cycles)
        self.preview_info.setText(f'Preview · {proposal.describe()}\nWould reject {len(proposal.cycles)} cycles\n{cycles or "None"}\nShared union · flags never reject blocks')
        if self._comparison is not proposal:
            parts = []
            targets = a.rule_targets(proposal)
            for key in dict.fromkeys([*proposal.before_after, *targets]):
                s = a.stats(key)
                change = proposal.before_after.get(key, {})
                b, after = change.get('before', {}), change.get('after', {})
                if not change:
                    retained = a.included_for(key).copy()
                    retained[list(targets.get(key, ()))] = False
                    next_stats = empirical_stats(a.column(key), retained, mode=a.settings.stat_mode)
                    after = {'n': next_stats.n_used, 'se_pct': next_stats.se_pct}
                line = f'{key}\nn {b.get("n", s.n_used)} → {after.get("n", s.n_used)} · %SE {format_number(b.get("se_pct", s.se_pct), 3)} → {format_number(after.get("se_pct", s.se_pct), 3)}'
                result, reason = diagnostics(a, key)
                if result:
                    rows = np.setdiff1d(result.run.rows, list(targets.get(key, ())))
                    cov = a.expected_sigma().covariance(key)
                    precision = PrecisionCache(cov).subset(rows)
                    after_stats = describe(a.column(key)[rows], cov[np.ix_(rows, rows)], a.run.cycle[rows], rows=rows, precision=precision)
                    line += f'\nGLS mean {format_number(result.run.mean)} → {format_number(after_stats.mean)}\nSpread {result.run.spread:.2f}× → {after_stats.spread:.2f}× expected'
                else:
                    line += '\nExpected unavailable — ' + reason
                parts.append(line)
            self.comparison.setText('Before → after · all affected ratios\n\n' + '\n\n'.join(parts))
            self._comparison = proposal
