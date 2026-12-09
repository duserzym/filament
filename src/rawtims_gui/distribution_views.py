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
from rawtims_gui.selection_help import help_button
from rawtims_gui.studio.theme import active_theme, theme_color
from rawtims_gui.studio.widgets import set_style

EXPECTED_RULES = {"expected_sigma_k": "4 × expected σ (one pass)",
                  "expected_chauvenet": "Chauvenet (expected σ)",
                  "expected_sigma_3": "3 × expected σ (one pass)"}


def diagnostics(analysis, key):
    try:
        return analysis.distribution(key), ""
    except ExpectedUnavailable as error:
        return None, str(error).replace("expected unavailable: ", "")


def verdict_state(stats):
    """Return (chip_state, chip_label) for a distribution run summary."""
    if stats is None or stats.reason:
        return "neutral", "Unavailable"
    lo, hi = stats.spread_interval
    if lo <= stats.spread <= hi:
        return "ok", "Pass"
    return "warn", "Attention"


def verdict(stats):
    if stats.reason:
        return 'Spread unavailable — ' + stats.reason
    lo, hi = stats.spread_interval
    status = "Pass" if lo <= stats.spread <= hi else "Attention"
    return f"{stats.spread:.2f}× expected ({status}, 95% {lo:.2f}–{hi:.2f}×)"


def verdict_metric(stats):
    """Compact spread readout paired with a separate status chip."""
    if stats.reason:
        return 'Spread unavailable — ' + stats.reason
    lo, hi = stats.spread_interval
    return f"{stats.spread:.2f}× expected (95% {lo:.2f}–{hi:.2f}×)"


def flag_glyph(stats):
    """Return the single highest-priority flag glyph for a block."""
    if stats is None or not stats.flags:
        return ""
    if "drift" in stats.flags:
        return "↗"
    if "two_clusters" in stats.flags:
        return "⋮"
    return "!"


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


def status_chip_style(state, pal=None):
    pal = pal or plot_palette()
    styles = {
        "ok": (pal.ok, pal.okSoft, pal.okBorder),
        "warn": (pal.preview, pal.previewSoft, pal.previewBorder),
        "expected": (pal.expectedNormal, pal.expectedNormalSoft, pal.expectedNormalBorder),
        "neutral": (pal.muted, pal.chipBg, pal.axisLine),
    }
    fg, bg, border = styles.get(state, styles["neutral"])
    return (f"QLabel {{ color: {fg}; background: {bg}; border: 1px solid {border}; "
            f"border-radius: 6px; padding: 1px 7px; font-size: 11px; font-weight: 600; }}")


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


def _format_cut_k(k):
    return f"{int(round(k))}" if abs(k - round(k)) < 0.05 else f"{k:.2f}"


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
        self.setToolTip("Block KDE and interquartile box; same x and y ranges as cycle plot.\nExpected ±1σ / ±2σ bands; dashed objective cut. Flags never reject cycles.")
        self.cache = {}
        self.recomputed = 0
        self.state = None
        self.result = None
        self.reason = ""
        self._cut_k = 4.0
        self._expected_mean = None
        self._expected_sigma_med = None
        self._mean_path = None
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
        return QtCore.QRectF(left, 18, vb.width(), self.height()-21)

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
            ds = density/max(density)*(x1-x0)*.44 if len(density) else np.array([])
            shape = self._polygon(np.r_[mid-ds, (mid+ds)[::-1]], np.r_[grid, grid[::-1]])
            self._paths[block] = (signature, shape, mid, x0, x1, q)
        k = cut_k(self.window(), self.result.run.n) if self.result else 4.
        self._cut_k = k
        signature = (id(self.result), k, mode)
        if signature != self._expected_signature:
            self._expected_paths, self._cuts = [], []
            self._expected_mean = None
            self._expected_sigma_med = None
            self._mean_path = None
            if self.result:
                mean = self.result.run.mean
                sigma = a.expected_sigma().sigma(self.plot.key)
                cycles = self.plot._cycles
                self._expected_mean = mean
                finite_s = sigma[np.isfinite(sigma)]
                self._expected_sigma_med = float(np.median(finite_s)) if len(finite_s) else None
                for mult in (2, 1):
                    self._expected_paths.append(self._polygon(np.r_[cycles, cycles[::-1]],
                        np.r_[mean-mult*sigma, (mean+mult*sigma)[::-1]]))
                self._mean_path = self._polygon([cycles.min()-.5, cycles.max()+.5], [mean, mean], close=False)
                sd = np.sqrt(np.maximum(sigma*sigma-self.result.run.mean_se**2, 0))
                for sign in (-1, 1):
                    self._cuts.append(self._polygon(cycles, mean+sign*k*sd, close=False))
            self._expected_signature = signature

    def _draw_top_legend(self, p, rect, pal):
        font = QtGui.QFont(p.font())
        font.setPointSizeF(8.0)
        p.setFont(font)
        fm = QtGui.QFontMetricsF(font)
        y_base = 12.5
        x = max(6.0, rect.left())
        if getattr(self, 'pending', False):
            p.setPen(theme_color(pal.muted))
            p.drawText(QtCore.QPointF(x, y_base), "Per-block distributions — updating expected diagnostics…")
            return
        if not self.result:
            p.setPen(theme_color(pal.muted))
            label = "Per-block distributions — expected unavailable" if self.reason else "Per-block distributions — updating…"
            p.drawText(QtCore.QPointF(x, y_base), label)
            return

        # Left legend: expected bands + cut line
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(theme_color(pal.expectedBand2sigma))
        p.drawRoundedRect(QtCore.QRectF(x, 5.0, 9.0, 8.0), 1.5, 1.5)
        p.setBrush(theme_color(pal.expectedBand1sigma))
        p.drawRect(QtCore.QRectF(x + 2.0, 6.5, 5.0, 5.0))
        p.setPen(QtGui.QPen(theme_color(pal.axisLine), 0.8))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QtCore.QRectF(x, 5.0, 9.0, 8.0), 1.5, 1.5)
        x += 13.0
        band_txt = "Expected ±1σ / ±2σ"
        p.setPen(theme_color(pal.muted))
        p.drawText(QtCore.QPointF(x, y_base), band_txt)
        x += fm.horizontalAdvance(band_txt) + 12.0

        cut_pen = QtGui.QPen(theme_color(pal.preview), 1.2, QtCore.Qt.PenStyle.DashLine)
        p.setPen(cut_pen)
        p.drawLine(QtCore.QPointF(x, 9.0), QtCore.QPointF(x + 12.0, 9.0))
        x += 16.0
        cut_txt = f"±{_format_cut_k(self._cut_k)}σ cut"
        p.setPen(theme_color(pal.muted))
        p.drawText(QtCore.QPointF(x, y_base), cut_txt)
        left_end = x + fm.horizontalAdvance(cut_txt) + 14.0

        # Right legend: flag glyph key (shown only when it fits comfortably)
        entries = [("!", "spread"), ("↗", "drift"), ("⋮", "2 clusters")]
        bold = QtGui.QFont(font)
        bold.setWeight(QtGui.QFont.Weight.DemiBold)
        bfm = QtGui.QFontMetricsF(bold)
        total_w = sum(bfm.horizontalAdvance(g) + 3.0 + fm.horizontalAdvance(lbl) + 10.0 for g, lbl in entries) - 10.0
        if rect.right() - total_w >= left_end:
            rx = rect.right() - total_w
            for glyph, lbl in entries:
                p.setFont(bold)
                p.setPen(theme_color(pal.preview))
                p.drawText(QtCore.QPointF(rx, y_base), glyph)
                rx += bfm.horizontalAdvance(glyph) + 3.0
                p.setFont(font)
                p.setPen(theme_color(pal.muted))
                p.drawText(QtCore.QPointF(rx, y_base), lbl)
                rx += fm.horizontalAdvance(lbl) + 10.0

    def _draw_left_gutter(self, p, rect, y0, y1, pal):
        gutter_w = rect.left() - 6.0
        if gutter_w < 26.0:
            return
        font = QtGui.QFont(p.font())
        font.setPointSizeF(7.5)
        p.setFont(font)
        fm = QtGui.QFontMetricsF(font)
        p.setPen(theme_color(pal.axisText))
        drawn_ys = []

        def place_label(y_val, text, color):
            ty = self.plot.transform_stat(float(y_val))
            if not math.isfinite(ty) or y1 <= y0:
                return
            py = rect.bottom() - (ty - y0) / (y1 - y0) * rect.height()
            if py < rect.top() + 7.0 or py > rect.bottom() - 5.0:
                return
            if any(abs(py - prev) < 12.0 for prev in drawn_ys):
                return
            p.setPen(theme_color(color))
            label_rect = QtCore.QRectF(2.0, py - fm.height() / 2.0, gutter_w, fm.height())
            p.drawText(label_rect, QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, text)
            drawn_ys.append(py)

        if self._expected_mean is not None:
            place_label(self._expected_mean, "mean", pal.axisText)
            if self._expected_sigma_med is not None and self._expected_sigma_med > 0:
                place_label(self._expected_mean + 2.0 * self._expected_sigma_med, "+2σ", pal.muted)
                place_label(self._expected_mean - 2.0 * self._expected_sigma_med, "−2σ", pal.muted)
        if not drawn_ys:
            p.setPen(theme_color(pal.muted))
            label_rect = QtCore.QRectF(2.0, rect.top(), gutter_w, rect.height())
            p.drawText(label_rect, QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, "KDE")

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        pal = plot_palette()
        p.fillRect(self.rect(), theme_color(pal.background))
        if self.state is None:
            p.end()
            return
        rect = self.axis_rect()
        self._draw_top_legend(p, rect, pal)
        (x0, x1), (y0, y1) = self.plot.view_box.viewRange()
        if x1 <= x0 or y1 <= y0 or rect.width() <= 0 or rect.height() <= 0:
            p.end()
            return
        self._draw_left_gutter(p, rect, y0, y1, pal)
        sx, sy = rect.width()/(x1-x0), rect.height()/(y1-y0)
        transform = QtGui.QTransform(sx, 0, 0, -sy, rect.left()-x0*sx, rect.bottom()+y0*sy)
        p.save()
        p.setClipRect(rect)
        p.setWorldTransform(transform)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        for path, color in zip(self._expected_paths, (pal.expectedBand2sigma, pal.expectedBand1sigma)):
            p.fillPath(path, theme_color(color))
        if self._mean_path is not None:
            mean_color = theme_color(pal.mean)
            mean_color.setAlpha(125)
            mean_pen = QtGui.QPen(mean_color, 1.0)
            mean_pen.setCosmetic(True)
            p.setPen(mean_pen)
            p.drawPath(self._mean_path)
        pen = QtGui.QPen(theme_color(pal.preview), 1.0, QtCore.Qt.PenStyle.DashLine)
        pen.setDashPattern([4, 3])
        pen.setCosmetic(True)
        p.setPen(pen)
        for path in self._cuts:
            p.drawPath(path)
        flagged_badges = []
        for block, (_, path, mid, start, end, q) in self._paths.items():
            stats = self.result.blocks.get(block) if self.result else None
            flagged = stats is not None and bool(stats.flags)
            if flagged:
                p.fillRect(QtCore.QRectF(start, y0, end-start, y1-y0), theme_color(pal.previewSoft))
                stroke = theme_color(pal.preview)
                fill = theme_color(pal.preview)
                fill.setAlpha(52)
                stroke_width = 1.35
                glyph = flag_glyph(stats)
                badge = f"{glyph} {stats.spread:.2f}×" if math.isfinite(stats.spread) else glyph
                flagged_badges.append((start, end, badge))
            else:
                stroke = theme_color(pal.kdeStroke)
                fill = theme_color(pal.kdeFill)
                stroke_width = 1.15
            pen = QtGui.QPen(stroke, stroke_width)
            pen.setCosmetic(True)
            p.setPen(pen)
            p.fillPath(path, fill)
            p.drawPath(path)
            if len(q):
                low, med, high = sorted(self.plot.transform_stat(float(v)) for v in q)
                if all(math.isfinite(v) for v in (low, med, high)):
                    box = QtCore.QRectF(mid-3/sx, low, 6/sx, max(1.5/sy, high-low))
                    p.fillRect(box, theme_color(pal.background))
                    box_pen = QtGui.QPen(stroke, 1.1)
                    box_pen.setCosmetic(True)
                    p.setPen(box_pen)
                    p.drawRect(box)
                    med_pen = QtGui.QPen(stroke, 1.7)
                    med_pen.setCosmetic(True)
                    p.setPen(med_pen)
                    p.drawLine(QtCore.QPointF(mid-4.5/sx, med), QtCore.QPointF(mid+4.5/sx, med))
            separator = QtGui.QPen(theme_color(pal.axisLine), 1.0, QtCore.Qt.PenStyle.DotLine)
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
        # Compact top-of-column badges on flagged blocks (screen-space pill, never clipped)
        if flagged_badges:
            p.save()
            p.setClipRect(rect)
            p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
            badge_font = QtGui.QFont(p.font())
            badge_font.setPointSizeF(7.5)
            badge_font.setWeight(QtGui.QFont.Weight.DemiBold)
            p.setFont(badge_font)
            fm = QtGui.QFontMetricsF(badge_font)
            pill_bg = theme_color(pal.background)
            pill_bg.setAlpha(232)
            pill_pen = QtGui.QPen(theme_color(pal.previewBorder), 0.9)
            for start, end, badge in flagged_badges:
                px0 = rect.left() + (start - x0) * sx
                px1 = rect.left() + (end - x0) * sx
                col_w = px1 - px0
                text_w = fm.horizontalAdvance(badge)
                pill_w = text_w + 8.0
                if col_w >= pill_w + 4.0:
                    pill_h = fm.height() + 2.0
                    pill_x = px0 + (col_w - pill_w) / 2.0
                    pill = QtCore.QRectF(pill_x, rect.top() + 2.0, pill_w, pill_h)
                    p.setBrush(pill_bg)
                    p.setPen(pill_pen)
                    p.drawRoundedRect(pill, 3.0, 3.0)
                    p.setPen(theme_color(pal.preview))
                    p.drawText(pill, QtCore.Qt.AlignmentFlag.AlignCenter, badge)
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
        rect = option.rect.adjusted(6, 4, -6, -4)
        if rect.width() <= 2 or rect.height() <= 2:
            return
        p.save()
        p.setClipRect(option.rect)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = plot_palette()
        max_d = max(density) or 1.0
        points = [QtCore.QPointF(rect.left() + i / max(1, len(density) - 1) * rect.width(),
                                 rect.bottom() - d / max_d * rect.height())
                  for i, d in enumerate(density)]
        # Subtle baseline rule
        p.setPen(QtGui.QPen(theme_color(pal.axisLine), 1.0))
        p.drawLine(rect.bottomLeft(), rect.bottomRight())
        if flagged:
            stroke = theme_color(pal.preview)
            fill = theme_color(pal.preview)
            fill.setAlpha(48)
        else:
            stroke = theme_color(pal.kdeStroke)
            fill = theme_color(pal.kdeFill)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPolygon(QtGui.QPolygonF([rect.bottomLeft(), *points, rect.bottomRight()]))
        p.setPen(QtGui.QPen(stroke, 1.25))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawPolyline(QtGui.QPolygonF(points))
        p.restore()


class FlagChipDelegate(QtWidgets.QStyledItemDelegate):
    """Paint quiet state chips in the Flag column while preserving plain text data."""

    def _display_label(self, raw):
        if raw == 'OK':
            return 'ok', '✓ OK'
        if raw == 'unavailable':
            return 'neutral', 'Unavailable'
        parts = [p.strip() for p in raw.split(',') if p.strip()]
        glyph = '↗ ' if 'drift' in parts else '⋮ ' if 'two clusters' in parts else '! '
        compact = ', '.join('2 clusters' if p == 'two clusters' else p for p in parts)
        return 'warn', glyph + compact

    def sizeHint(self, option, index):
        raw = str(index.data(QtCore.Qt.ItemDataRole.DisplayRole) or '')
        _, label = self._display_label(raw)
        font = QtGui.QFont(option.font)
        font.setPointSizeF(max(8.5, font.pointSizeF() - 1.0))
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        fm = QtGui.QFontMetrics(font)
        return QtCore.QSize(fm.horizontalAdvance(label) + 28, max(24, fm.height() + 10))

    def paint(self, p, option, index):
        # Paint background/selection via style without drawing raw text underneath
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        raw = opt.text
        opt.text = ''
        style = opt.widget.style() if opt.widget else QtWidgets.QApplication.style()
        style.drawControl(QtWidgets.QStyle.ControlElement.CE_ItemViewItem, opt, p, opt.widget)
        if not raw:
            return
        state, label = self._display_label(raw)
        pal = plot_palette()
        colors = {
            'ok': (pal.ok, pal.okSoft, pal.okBorder),
            'warn': (pal.preview, pal.previewSoft, pal.previewBorder),
            'neutral': (pal.muted, pal.chipBg, pal.axisLine),
        }
        fg, bg, border = colors[state]
        p.save()
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        font = QtGui.QFont(option.font)
        font.setPointSizeF(max(8.5, font.pointSizeF() - 1.0))
        font.setWeight(QtGui.QFont.Weight.DemiBold if state != 'neutral' else QtGui.QFont.Weight.Normal)
        p.setFont(font)
        fm = QtGui.QFontMetricsF(font)
        chip_w = min(option.rect.width() - 8.0, fm.horizontalAdvance(label) + 14.0)
        chip_h = min(option.rect.height() - 6.0, fm.height() + 4.0)
        chip = QtCore.QRectF(option.rect.left() + 4.0,
                             option.rect.center().y() - chip_h / 2.0,
                             max(16.0, chip_w), max(16.0, chip_h))
        p.setBrush(theme_color(bg))
        p.setPen(QtGui.QPen(theme_color(border), 1.0))
        p.drawRoundedRect(chip, 5.0, 5.0)
        p.setPen(theme_color(fg))
        elided = fm.elidedText(label, QtCore.Qt.TextElideMode.ElideRight, max(8.0, chip.width() - 8.0))
        p.drawText(chip, QtCore.Qt.AlignmentFlag.AlignCenter, elided)
        p.restore()


class BeforeAfterComparison(QtWidgets.QWidget):
    """Compact before→after summary table that retains .text() for inspection/tests."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._plain_text = ""
        self._rows = []
        self._theme = None
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)
        head = QtWidgets.QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        self.heading = QtWidgets.QLabel("Before → after")
        self.heading.setObjectName("DistributionSectionHeading")
        self.subtitle = QtWidgets.QLabel("All affected ratios")
        self.subtitle.setObjectName("DistributionSubtleHint")
        head.addWidget(self.heading)
        head.addStretch(1)
        head.addWidget(self.subtitle)
        outer.addLayout(head)
        self.card = QtWidgets.QFrame()
        self.card.setObjectName("DistributionBeforeAfterBox")
        self.grid = QtWidgets.QGridLayout(self.card)
        self.grid.setContentsMargins(5, 5, 5, 5)
        self.grid.setHorizontalSpacing(3)
        self.grid.setVerticalSpacing(2)
        outer.addWidget(self.card)
        self.hide()

    def text(self):
        return self._plain_text

    def clear(self):
        self._plain_text = ""
        self._rows = []
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.hide()

    def set_rows(self, rows, plain_text):
        self.clear()
        self._plain_text = plain_text
        self._rows = rows
        self._theme = active_theme().name
        if not rows:
            return
        pal = plot_palette()
        set_style(self.card,
                  f"#DistributionBeforeAfterBox {{ background: {pal.background}; "
                  f"border: 1px solid {pal.axisLine}; border-radius: 8px; }}")
        headers = [("Ratio", QtCore.Qt.AlignmentFlag.AlignLeft),
                   ("Spread", QtCore.Qt.AlignmentFlag.AlignRight),
                   ("% SE", QtCore.Qt.AlignmentFlag.AlignRight)]
        for col, (label, align) in enumerate(headers):
            lbl = QtWidgets.QLabel(label)
            lbl.setAlignment(align | QtCore.Qt.AlignmentFlag.AlignVCenter)
            lbl.setMinimumWidth(0)
            lbl.setStyleSheet(f"color: {pal.muted}; font-size: 10px; font-weight: 600; padding-bottom: 3px;")
            self.grid.addWidget(lbl, 0, col)
        line = QtWidgets.QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet(f"background: {pal.axisLine};")
        self.grid.addWidget(line, 1, 0, 1, 3)

        grid_row = 2
        for idx, row in enumerate(rows):
            if idx > 0:
                sep = QtWidgets.QFrame()
                sep.setFixedHeight(1)
                sep.setStyleSheet(f"background: {pal.axisLine};")
                self.grid.addWidget(sep, grid_row, 0, 1, 3)
                grid_row += 1
            key_lbl = QtWidgets.QLabel(row["key"])
            key_lbl.setMinimumWidth(0)
            key_lbl.setStyleSheet(f"color: {pal.text}; font-size: 10px; font-weight: 600; padding-top: 2px;")
            spread_lbl = QtWidgets.QLabel(row["spread"])
            spread_lbl.setMinimumWidth(0)
            spread_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            spread_color = pal.preview if row.get("spread_changed") else pal.text
            spread_lbl.setStyleSheet(f"color: {spread_color}; font-size: 9.5px; font-weight: 600; padding-top: 2px;")
            se_lbl = QtWidgets.QLabel(row["se"])
            se_lbl.setMinimumWidth(0)
            se_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter)
            se_lbl.setStyleSheet(f"color: {pal.text}; font-size: 9.5px; padding-top: 2px;")
            for widget in (key_lbl, spread_lbl, se_lbl):
                widget.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            self.grid.addWidget(key_lbl, grid_row, 0)
            self.grid.addWidget(spread_lbl, grid_row, 1)
            self.grid.addWidget(se_lbl, grid_row, 2)
            grid_row += 1

            sub_lbl = QtWidgets.QLabel(f"n {row['n']}   {row['detail']}")
            sub_lbl.setMinimumWidth(0)
            sub_lbl.setWordWrap(True)
            sub_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
            sub_lbl.setStyleSheet(f"color: {pal.muted}; font-size: 10px; padding-bottom: 3px;")
            self.grid.addWidget(sub_lbl, grid_row, 0, 1, 3)
            grid_row += 1

        self.grid.setColumnStretch(0, 2)
        self.grid.setColumnStretch(1, 2)
        self.grid.setColumnStretch(2, 3)
        self.show()

    def apply_theme(self):
        if self._rows and self._theme != active_theme().name:
            # Repaint the cached values without recalculating a staged proposal.
            self.set_rows(self._rows, self._plain_text)


class DistributionsWorkspace(QtWidgets.QWidget):
    """One-ratio workspace with a shared, fingerprint-bound objective preview."""
    def __init__(self, window):
        super().__init__()
        self.owner = window
        self.key = None
        self.plot = None
        self._comparison = None
        self._cycle_count = 0
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(6)

        # Navigation strip
        nav = QtWidgets.QHBoxLayout()
        nav.setContentsMargins(2, 0, 2, 0)
        nav.setSpacing(6)
        self.back = QtWidgets.QPushButton("← Ratios wall")
        self.back.setFixedHeight(32)
        self.back.clicked.connect(lambda: window.set_plot_mode('ratios'))
        self.previous = QtWidgets.QPushButton("‹")
        self.next = QtWidgets.QPushButton("›")
        for button in (self.previous, self.next):
            button.setFixedSize(32, 32)
            button.setStyleSheet('QPushButton { padding: 0; min-width: 30px; font-size: 15px; }')
        self.previous.clicked.connect(lambda: self.step(-1))
        self.next.clicked.connect(lambda: self.step(1))
        self.ratio = QtWidgets.QComboBox()
        self.ratio.setFixedHeight(32)
        self.ratio.setMinimumWidth(140)
        self.ratio.setSizePolicy(QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed)
        self.ratio.setFixedWidth(175)
        self.ratio.activated.connect(lambda: self.open(self.ratio.currentData()))
        for widget, name in ((self.back, 'Back to ratios wall'), (self.previous, 'Previous distribution ratio'),
                             (self.next, 'Next distribution ratio'), (self.ratio, 'Distribution ratio')):
            widget.setAccessibleName(name)
        for widget in (self.back, self.previous, self.ratio, self.next):
            nav.addWidget(widget)
        nav.addStretch(1)
        self.status_chip = QtWidgets.QLabel()
        self.status_chip.setFixedHeight(24)
        self.status_chip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        nav.addWidget(self.status_chip)
        outer.addLayout(nav)

        self.split = QtWidgets.QSplitter()
        self.split.setHandleWidth(8)
        outer.addWidget(self.split, 1)

        # Main scrolling diagnostic stage
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.content = QtWidgets.QWidget()
        self.content.setMinimumWidth(320)
        self.content_layout = QtWidgets.QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(2, 0, 4, 4)
        self.content_layout.setSpacing(8)

        # Upper card: cycle plot + shared-y histogram/KDE
        self.top_card = QtWidgets.QFrame()
        self.top_card.setProperty('distCard', True)
        top_card_layout = QtWidgets.QVBoxLayout(self.top_card)
        top_card_layout.setContentsMargins(10, 8, 10, 8)
        top_card_layout.setSpacing(6)
        self.summary = QtWidgets.QLabel()
        self.summary.setWordWrap(True)
        top_card_layout.addWidget(self.summary)

        self.top = QtWidgets.QWidget()
        self.top_layout = QtWidgets.QHBoxLayout(self.top)
        self.top_layout.setContentsMargins(0, 0, 0, 0)
        self.top_layout.setSpacing(4)
        self.histogram = pg.PlotWidget(self.top)
        self.histogram.setMinimumWidth(120)
        self.histogram.setMaximumWidth(320)
        self.histogram.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        self.histogram.setMouseEnabled(x=False, y=False)
        self.histogram.setMenuEnabled(False)
        self.histogram.hideButtons()
        self.histogram.getPlotItem().hideAxis('left')
        self.histogram.setLabel('bottom', 'Density')
        self.top.setFixedHeight(272)
        top_card_layout.addWidget(self.top)
        self.legend = QtWidgets.QLabel()
        self.legend.setWordWrap(True)
        top_card_layout.addWidget(self.legend)
        self.content_layout.addWidget(self.top_card)

        # Lower aligned pair: Q-Q card + Per-block diagnostics card
        self.bottom = QtWidgets.QWidget()
        self.bottom_layout = QtWidgets.QBoxLayout(QtWidgets.QBoxLayout.Direction.LeftToRight, self.bottom)
        self.bottom_layout.setContentsMargins(0, 0, 0, 0)
        self.bottom_layout.setSpacing(8)

        self.qq_card = QtWidgets.QFrame()
        self.qq_card.setProperty('distCard', True)
        # Let both card layouts derive their minima from the complete headers;
        # a smaller explicit minimum permits Qt to squeeze and clip the labels.
        qq_layout = QtWidgets.QVBoxLayout(self.qq_card)
        qq_layout.setContentsMargins(10, 8, 10, 8)
        qq_layout.setSpacing(4)
        qq_head = QtWidgets.QHBoxLayout()
        qq_head.setContentsMargins(0, 0, 0, 0)
        qq_head.setSpacing(6)
        self.qq_title = QtWidgets.QLabel("Q–Q vs expected normal")
        self.qq_title.setObjectName("DistributionSectionHeading")
        self.qq_subtitle = QtWidgets.QLabel("Tails are review evidence")
        self.qq_subtitle.setObjectName("DistributionSubtleHint")
        qq_head.addWidget(self.qq_title)
        qq_head.addStretch(1)
        qq_head.addWidget(self.qq_subtitle)
        qq_layout.addLayout(qq_head)
        self.qq = pg.PlotWidget()
        self.qq.setMinimumSize(220, 240)
        self.qq.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        self.qq.setLabel('bottom', 'Expected normal quantile (σ)')
        self.qq.setLabel('left', 'Observed residual (σ expected)')
        self.qq.setMouseEnabled(x=False, y=False)
        self.qq.setMenuEnabled(False)
        self.qq.hideButtons()
        qq_layout.addWidget(self.qq, 1)

        self.table_card = QtWidgets.QFrame()
        self.table_card.setProperty('distCard', True)
        table_layout = QtWidgets.QVBoxLayout(self.table_card)
        table_layout.setContentsMargins(10, 8, 10, 8)
        table_layout.setSpacing(4)
        table_head = QtWidgets.QHBoxLayout()
        table_head.setContentsMargins(0, 0, 0, 0)
        table_head.setSpacing(6)
        self.table_title = QtWidgets.QLabel("Per-block diagnostics")
        self.table_title.setObjectName("DistributionSectionHeading")
        self.table_hint = QtWidgets.QLabel("Click to highlight, double-click to toggle")
        self.table_hint.setObjectName("DistributionSubtleHint")
        table_head.addWidget(self.table_title)
        table_head.addStretch(1)
        table_head.addWidget(self.table_hint)
        table_layout.addLayout(table_head)

        self.table = QtWidgets.QTableWidget(0, 7)
        self.table.setAccessibleName('Per-block expected-noise diagnostics')
        self.table.setHorizontalHeaderLabels(['Block', 'n', 'Spread / exp', 'Skew', 'Drift /cyc', 'Distribution', 'Flag'])
        header_aligns = (
            QtCore.Qt.AlignmentFlag.AlignHCenter,
            QtCore.Qt.AlignmentFlag.AlignRight,
            QtCore.Qt.AlignmentFlag.AlignRight,
            QtCore.Qt.AlignmentFlag.AlignRight,
            QtCore.Qt.AlignmentFlag.AlignRight,
            QtCore.Qt.AlignmentFlag.AlignLeft,
            QtCore.Qt.AlignmentFlag.AlignLeft,
        )
        for col, align in enumerate(header_aligns):
            self.table.horizontalHeaderItem(col).setTextAlignment(align | QtCore.Qt.AlignmentFlag.AlignVCenter)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(False)
        self.table.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(25)
        self.table.setMinimumSize(290, 240)
        self.table.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Expanding)
        hdr = self.table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setDefaultAlignment(QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter)
        hdr.setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(5, QtWidgets.QHeaderView.ResizeMode.Stretch)
        self.table.setItemDelegateForColumn(5, DistributionSpark(self.table))
        self.table.setItemDelegateForColumn(6, FlagChipDelegate(self.table))
        self.table.cellClicked.connect(self.highlight_block)
        self.table.cellDoubleClicked.connect(lambda row, col: window.toggle_block(int(self.table.item(row, 0).text())))
        self.table.setToolTip('Click to highlight a block; double-click toggles its shared inclusion. Flags alone never reject.')
        table_layout.addWidget(self.table, 1)

        self.bottom_layout.addWidget(self.qq_card, 1)
        self.bottom_layout.addWidget(self.table_card, 2)
        self.content_layout.addWidget(self.bottom)
        self.content_layout.addStretch(1)
        scroll.setWidget(self.content)
        self.split.addWidget(scroll)

        # Right-hand Objective Filter panel
        panel_scroll = QtWidgets.QScrollArea()
        panel_scroll.setWidgetResizable(True)
        panel_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        panel_scroll.setMinimumWidth(280)
        panel_scroll.setMaximumWidth(390)
        self.panel = QtWidgets.QWidget()
        self.panel.setObjectName('DistributionObjectivePanel')
        panel = QtWidgets.QVBoxLayout(self.panel)
        panel.setContentsMargins(8, 8, 8, 10)
        panel.setSpacing(8)

        # Panel title + quiet chip
        title_row = QtWidgets.QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)
        title = QtWidgets.QLabel('Objective filter')
        title.setStyleSheet('font-size: 16px; font-weight: 600;')
        self.mode_chip = QtWidgets.QLabel('Expected σ')
        self.mode_chip.setFixedHeight(22)
        self.mode_chip.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        title_row.addWidget(title)
        title_row.addStretch(1)
        title_row.addWidget(self.mode_chip)
        self.selection_help_button = help_button(self.panel)
        title_row.addWidget(self.selection_help_button)
        panel.addLayout(title_row)

        # Labelled controls: Rule, Cut, Scope
        form = QtWidgets.QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(6)
        lbl_rule = QtWidgets.QLabel('Rule')
        lbl_rule.setObjectName('DistributionFormLabel')
        self.rule = QtWidgets.QComboBox()
        for key, label in EXPECTED_RULES.items():
            # Cut and model details remain directly below the rule. Keep the
            # selected name readable even in the narrowest objective panel.
            self.rule.addItem(label.split(' (', 1)[0], key)
            self.rule.setItemData(self.rule.count() - 1, label, QtCore.Qt.ItemDataRole.ToolTipRole)
        self.rule.setAccessibleName('Objective rejection rule')
        self.rule.setFixedHeight(32)
        self.rule.setMinimumWidth(0)
        self.rule.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.rule.currentIndexChanged.connect(window.discard_preview)
        self.rule.currentIndexChanged.connect(self._update_cut_field)
        self.rule.currentIndexChanged.connect(lambda: self.timer.start())

        lbl_cut = QtWidgets.QLabel('Cut')
        lbl_cut.setObjectName('DistributionFormLabel')
        self.cut_value = QtWidgets.QLabel('±4 σ expected (one pass)')
        self.cut_value.setObjectName('DistributionFormField')
        self.cut_value.setMinimumSize(0, 28)
        self.cut_value.setWordWrap(True)
        self.cut_value.setToolTip('Active one-pass cutoff evaluated from the engine expected-noise model.')

        lbl_scope = QtWidgets.QLabel('Scope')
        lbl_scope.setObjectName('DistributionFormLabel')
        self.scope_value = QtWidgets.QLabel('Whole run (shared union)')
        self.scope_value.setObjectName('DistributionFormField')
        self.scope_value.setMinimumSize(0, 28)
        self.scope_value.setWordWrap(True)
        self.scope_value.setToolTip('Scope is always the whole run; SYNCH is locked across mapped ratios and block flags never reject blocks.')

        form.addWidget(lbl_rule, 0, 0)
        form.addWidget(self.rule, 0, 1)
        form.addWidget(lbl_cut, 1, 0)
        form.addWidget(self.cut_value, 1, 1)
        form.addWidget(lbl_scope, 2, 0)
        form.addWidget(self.scope_value, 2, 1)
        form.setColumnStretch(0, 0)
        form.setColumnStretch(1, 1)
        panel.addLayout(form)

        # Expected noise summary box
        self.expected_box = QtWidgets.QFrame()
        self.expected_box.setObjectName('DistributionExpectedBox')
        expected_layout = QtWidgets.QVBoxLayout(self.expected_box)
        expected_layout.setContentsMargins(9, 7, 9, 7)
        expected_layout.setSpacing(2)
        self.expected = QtWidgets.QLabel()
        self.expected.setWordWrap(True)
        expected_layout.addWidget(self.expected)
        panel.addWidget(self.expected_box)
        self.correlations = QtWidgets.QLabel()
        self.correlations.setWordWrap(True)
        self.correlations.setObjectName('FocusedMeasuredCorrelations')
        panel.addWidget(self.correlations)

        # Preview / Apply / Discard action row
        buttons = QtWidgets.QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(6)
        self.preview = QtWidgets.QPushButton('Preview')
        self.apply = QtWidgets.QPushButton('Apply')
        self.apply.setProperty('accent', True)
        self.discard = QtWidgets.QPushButton('Discard')
        for button in (self.preview, self.apply, self.discard):
            button.setFixedHeight(32)
            button.setMinimumWidth(52)
            button.setStyleSheet('QPushButton { padding: 4px 5px; }')
            button.setAccessibleName('Objective filter ' + button.text())
            buttons.addWidget(button)
        panel.addLayout(buttons)
        self.preview.clicked.connect(lambda: window.preview_objective(self.rule.currentData()))
        self.apply.clicked.connect(window.apply_preview)
        self.discard.clicked.connect(window.discard_preview)

        # Staged preview card with collapsible cycle list
        self.preview_box = QtWidgets.QFrame()
        self.preview_box.setObjectName('DistributionPreviewBox')
        preview_layout = QtWidgets.QVBoxLayout(self.preview_box)
        preview_layout.setContentsMargins(9, 7, 9, 7)
        preview_layout.setSpacing(4)
        self.preview_info = QtWidgets.QLabel()
        self.preview_info.setWordWrap(True)
        self.preview_info.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        preview_layout.addWidget(self.preview_info)
        self.cycles_toggle = QtWidgets.QToolButton()
        self.cycles_toggle.setObjectName('DistributionCyclesToggle')
        self.cycles_toggle.setCheckable(True)
        self.cycles_toggle.setAccessibleName('Toggle staged cycle list')
        self.cycles_toggle.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.cycles_toggle.toggled.connect(self._toggle_cycles_list)
        self.cycles_toggle.hide()
        preview_layout.addWidget(self.cycles_toggle)
        self.cycles_list = QtWidgets.QLabel()
        self.cycles_list.setWordWrap(True)
        self.cycles_list.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.cycles_list.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cycles_list.hide()
        preview_layout.addWidget(self.cycles_list)
        panel.addWidget(self.preview_box)

        # Compact Before -> After table
        self.comparison = BeforeAfterComparison(self.panel)
        panel.addWidget(self.comparison)

        # History footer
        divider = QtWidgets.QFrame()
        divider.setObjectName('DistributionDivider')
        divider.setFixedHeight(1)
        panel.addWidget(divider)
        hist_head = QtWidgets.QHBoxLayout()
        hist_head.setContentsMargins(0, 0, 0, 0)
        hist_title = QtWidgets.QLabel('History')
        hist_title.setObjectName('DistributionSectionHeading')
        hist_hint = QtWidgets.QLabel('Undo / Redo in toolbar')
        hist_hint.setObjectName('DistributionSubtleHint')
        hist_head.addWidget(hist_title)
        hist_head.addStretch(1)
        hist_head.addWidget(hist_hint)
        panel.addLayout(hist_head)
        self.history = QtWidgets.QLabel()
        self.history.setWordWrap(True)
        self.history.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        panel.addWidget(self.history)
        panel.addStretch(1)
        panel_scroll.setWidget(self.panel)
        self.split.addWidget(panel_scroll)
        self.split.setSizes([850, 340])
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.refresh_heavy)

    def _toggle_cycles_list(self, checked):
        self.cycles_list.setVisible(checked and bool(self.cycles_list.text()))
        verb = "Hide" if checked else "Show"
        arrow = "▾" if checked else "▸"
        noun = "cycle" if self._cycle_count == 1 else "cycles"
        self.cycles_toggle.setText(f"{arrow} {verb} {self._cycle_count} {noun}")

    def _update_cut_field(self):
        a = self.owner.analysis
        n = a.stats(self.key).n_used if (a is not None and self.key is not None) else 0
        rule_key = self.rule.currentData()
        self.rule.setToolTip(EXPECTED_RULES[rule_key])
        if rule_key == 'expected_chauvenet':
            k = cut_k(self.owner, n) if n else 0.0
            self.cut_value.setText(f"Chauvenet ±{k:.2f} σ (one pass)" if n else "Chauvenet (one pass)")
        elif rule_key == 'expected_sigma_3':
            self.cut_value.setText("±3 σ expected (one pass)")
        else:
            self.cut_value.setText("±4 σ expected (one pass)")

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
            self.summary.setText('No ratio selected — open a run')
            self.expected.setText('Expected noise unavailable — no run selected')
            self.status_chip.setText('No run')
            set_style(self.status_chip, status_chip_style('neutral'))
            self.mode_chip.setText('Unavailable')
            set_style(self.mode_chip, status_chip_style('neutral'))
            self.comparison.clear()
            self.preview_info.clear()
            self.cycles_toggle.hide()
            self.cycles_list.hide()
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
        self.bottom.setFixedHeight(720 if narrow else 368)

    def refresh(self):
        if not self.owner.analysis or not self.key:
            self.open()
            return
        if self.key not in self.keys():
            self.open()
            return
        from rawtims_gui.correlations import focused_correlations
        self.correlations.setText(focused_correlations(self.owner.analysis, self.key))
        state = self.owner._state()
        self.plot.update_state(state)
        proposal = self.owner.current_proposal()
        self.apply.setEnabled(proposal is not None and not proposal.is_empty)
        self.apply.setText(f"Apply ({len(proposal.cycles)})" if (proposal is not None and not proposal.is_empty) else "Apply")
        self.discard.setEnabled(proposal is not None)
        self.timer.start()

    def refresh_heavy(self):
        self.timer.stop()
        a = self.owner.analysis
        if a is None or self.key is None:
            return
        pal = plot_palette()
        result, reason = diagnostics(a, self.key)
        s = a.stats(self.key)
        chip_state, chip_label = verdict_state(result.run if result else None)
        self.status_chip.setText(("✓ " if chip_state == "ok" else "⚠ " if chip_state == "warn" else "") + chip_label)
        set_style(self.status_chip, status_chip_style(chip_state, pal))
        self.mode_chip.setText("Expected σ" if result else "Unavailable")
        set_style(self.mode_chip, status_chip_style("expected" if result else "neutral", pal))

        summary_head = f"{self.key}    {format_number(s.mean)} ± {format_number(s.se_pct, 3)}% SE    n {s.n_used}/{s.n_total}"
        summary_tail = verdict_metric(result.run) if result else 'expected unavailable — ' + reason
        self.summary.setText(f"{summary_head}    {summary_tail}")
        set_style(self.summary, f"color: {pal.text}; font-size: 12px; font-weight: 600;")

        self.preview.setEnabled(not a.frozen and bool(result) and all(k in a.expected_sigma().factors for k in (a.group_keys or [self.key])))
        self.rule.setEnabled(self.preview.isEnabled())
        self._update_cut_field()

        if not result:
            self.expected.setText('Expected σ unavailable — ' + reason)
            set_style(self.expected, f"color: {pal.muted}; font-size: 11.5px;")
            set_style(self.expected_box,
                      f"#DistributionExpectedBox {{ background: {pal.chipBg}; "
                      f"border: 1px solid {pal.axisLine}; border-radius: 8px; }}")
        else:
            med_sigma = format_number(float(np.nanmedian(a.expected_sigma().sigma(self.key))))
            lines = [
                f"Expected 1σ: {med_sigma} (median cycle noise)",
                "95% spread range is a null acceptance interval, not a confidence interval.",
            ]
            if not self.preview.isEnabled():
                missing = '; '.join(a.expected_sigma().reasons.get(k, k) for k in a.group_keys if k not in a.expected_sigma().factors)
                lines.append('Group filter unavailable: ' + missing)
            self.expected.setText('\n'.join(lines))
            set_style(self.expected, f"color: {pal.text}; font-size: 11.5px;")
            set_style(self.expected_box,
                      f"#DistributionExpectedBox {{ background: {pal.expectedNormalSoft}; "
                      f"border: 1px solid {pal.expectedNormalBorder}; border-radius: 8px; }}")

        self.draw_distribution(result)
        if result:
            self.legend.setTextFormat(QtCore.Qt.TextFormat.RichText)
            self.legend.setText(
                f"Whole-run distribution:&nbsp;&nbsp;"
                f"<span style='white-space:nowrap;'><span style='color:{pal.kdeStroke};'>■</span> observed histogram + KDE</span>&nbsp;&nbsp;&nbsp;&nbsp;"
                f"<span style='white-space:nowrap;'><span style='color:{pal.expectedNormal}; font-weight:600;'>━</span> expected counting normal</span>&nbsp;&nbsp;&nbsp;&nbsp;"
                f"<span style='white-space:nowrap;'><span style='color:{pal.preview}; font-weight:600;'>□</span> pending preview</span>"
            )
            set_style(self.legend, f"color: {pal.muted}; font-size: 11px;")
        else:
            self.legend.setTextFormat(QtCore.Qt.TextFormat.PlainText)
            self.legend.setText('Whole-run histogram + KDE (expected normal unavailable — ' + reason + ')')
            set_style(self.legend, f"color: {pal.muted}; font-size: 11px;")

        self.draw_qq(result)
        self.fill_blocks(result)
        self.fill_preview()

        history = list(a._history_view())
        self.history.setText('Opened — every valid cycle included' + (
            '\n' + '\n'.join(f'{i+1}. {describe_op(a, op)}' for i, op in enumerate(history)) if history else ''))
        set_style(self.history, f"color: {pal.muted}; font-size: 11px;")
        set_style(self.table,
                  f"QTableWidget {{ background: {pal.background}; border: none; padding: 0; }}"
                  f"QTableWidget::item {{ border-bottom: 1px solid {pal.axisLine}; padding: 1px 6px; }}"
                  f"QHeaderView::section {{ background: {pal.surfaceSubtle}; color: {pal.muted}; "
                  f"font-size: 11px; font-weight: 600; border: none; border-bottom: 1px solid {pal.axisLine}; padding: 4px 6px; }}")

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
                               brush=pg.mkBrush(theme_color(pal.histFill)),
                               pen=pg.mkPen(theme_color(pal.histBorder), width=1))
        self.histogram.addItem(bars)
        self.histogram.plot(density, grid, pen=pg.mkPen(theme_color(pal.kdeStroke), width=1.6))
        if result:
            # A mixture of the engine's pointwise expected normals handles heteroscedasticity.
            rows = result.run.rows
            sd = a.expected_sigma().sigma(self.key)[rows]
            lo, hi = self.plot.view_box.viewRange()[1]
            y = np.linspace(lo, hi, 256)
            normal = (np.exp(-.5*((y[:, None]-result.run.mean)/sd)**2)/(sd*math.sqrt(2*math.pi))).mean(axis=1)
            poly_pts = [QtCore.QPointF(0.0, float(y[0])),
                        *(QtCore.QPointF(float(nx), float(ny)) for nx, ny in zip(normal, y)),
                        QtCore.QPointF(0.0, float(y[-1]))]
            fill_item = QtWidgets.QGraphicsPolygonItem(QtGui.QPolygonF(poly_pts))
            fill_item.setBrush(theme_color(pal.expectedNormalSoft))
            fill_item.setPen(QtGui.QPen(QtCore.Qt.PenStyle.NoPen))
            self.histogram.addItem(fill_item)
            self.histogram.plot(normal, y, pen=pg.mkPen(pal.expectedNormal, width=2.0))
            mean_col = theme_color(pal.mean)
            mean_col.setAlpha(140)
            self.histogram.addItem(pg.InfiniteLine(result.run.mean, angle=0, pen=pg.mkPen(mean_col, width=1)))
            sd_all = a.expected_sigma().sigma(self.key)
            residual_sd = np.sqrt(np.maximum(sd_all*sd_all-result.run.mean_se**2, 0))
            k = cut_k(self.owner, result.run.n)
            med_res = float(np.nanmedian(residual_sd)) if np.isfinite(residual_sd).any() else math.nan
            for sign in (-1, 1):
                line = pg.PlotCurveItem(a.run.cycle, result.run.mean+sign*k*residual_sd,
                                       pen=pg.mkPen(pal.preview, style=QtCore.Qt.PenStyle.DashLine))
                self.plot.addItem(line, ignoreBounds=True)
                self._cut_lines.append(line)
                if math.isfinite(med_res):
                    self.histogram.addItem(pg.InfiniteLine(result.run.mean+sign*k*med_res, angle=0,
                                                           pen=pg.mkPen(pal.preview, style=QtCore.Qt.PenStyle.DashLine)))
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
        self.qq.setTitle(None)
        if result is None:
            self.qq_subtitle.setText('Expected noise required')
            return
        self.qq_subtitle.setText('Tails are review evidence')
        self.qq.showGrid(x=True, y=True, alpha=0.16)
        z = result.run.standardized_residuals
        order = np.argsort(z)
        y = z[order]
        x = np.array([NormalDist().inv_cdf((i+.5)/len(z)) for i in range(len(z))])
        bound = max(4, float(np.max(abs(z))) if len(z) else 4)
        self.qq.plot([-bound, bound], [-bound, bound], pen=pg.mkPen(pal.expectedNormal, width=2))
        self.qq.plot(x, y, pen=None, symbol='s', symbolSize=3.5, symbolBrush=pal.included, symbolPen=None)
        targets = self.owner.preview_rows().get(self.key, ())
        mask = np.isin(result.run.rows[order], list(targets))
        self.qq.plot(x[mask], y[mask], pen=None, symbol='s', symbolSize=9, symbolBrush=None, symbolPen=pg.mkPen(pal.preview, width=1.6))
        k = cut_k(self.owner, len(z))
        for sign in (-1, 1):
            self.qq.addItem(pg.InfiniteLine(sign*k, angle=0, pen=pg.mkPen(pal.preview, style=QtCore.Qt.PenStyle.DashLine)))
        xbound = max(3.5, float(np.max(abs(x)))+.15 if len(x) else 3.5)
        self.qq.setXRange(-xbound, xbound)
        self.qq.setYRange(-bound, bound)

    def fill_blocks(self, result):
        a = self.owner.analysis
        pal = plot_palette()
        self.table.setRowCount(len(a.blocks))
        self.table_title.setText(f"Per-block diagnostics ({len(a.blocks)} blocks)")
        row_tint = theme_color(pal.previewSoft)
        row_tint.setAlpha(round(row_tint.alpha() * 0.65))
        align_right = QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
        align_center = QtCore.Qt.AlignmentFlag.AlignHCenter | QtCore.Qt.AlignmentFlag.AlignVCenter
        for row, block in enumerate(a.blocks):
            stats = result.blocks[block] if result else None
            rows = np.flatnonzero((a.run.block == block) & a.included_for(self.key))
            flagged = bool(stats and stats.flags)
            cells = [str(int(block)), str(len(rows)), format_number(stats.spread, 3) + '×' if stats else '—',
                     format_number(stats.skew, 3) if stats else '—', format_number(stats.drift_slope, 3) if stats else '—', '',
                     ', '.join(f.replace('_', ' ') for f in stats.flags) if flagged else 'OK' if stats else 'unavailable']
            for col, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                item.setToolTip(flag_text(stats))
                if col == 0:
                    item.setTextAlignment(align_center)
                    font = item.font()
                    font.setWeight(QtGui.QFont.Weight.DemiBold)
                    item.setFont(font)
                    item.setForeground(theme_color(pal.preview if flagged else pal.text))
                elif col in (1, 2, 3, 4):
                    item.setTextAlignment(align_right)
                    highlight = ((col == 2 and stats and 'spread' in stats.flags) or
                                 (col == 4 and stats and 'drift' in stats.flags))
                    if highlight:
                        font = item.font()
                        font.setWeight(QtGui.QFont.Weight.DemiBold)
                        item.setFont(font)
                        item.setForeground(theme_color(pal.preview))
                    elif col == 1:
                        item.setForeground(theme_color(pal.muted))
                    else:
                        item.setForeground(theme_color(pal.text))
                if flagged:
                    item.setBackground(row_tint)
                self.table.setItem(row, col, item)
            _, density, _ = kde(a.column(self.key)[rows])
            self.table.item(row, 5).setData(QtCore.Qt.ItemDataRole.UserRole, (density.tolist(), flagged))

    def highlight_block(self, row, col):
        block = int(self.table.item(row, 0).text())
        rows = np.flatnonzero(self.owner.analysis.run.block == block)
        self.owner.request_select(self.key, rows.tolist(), False)

    def fill_preview(self):
        proposal = self.owner.current_proposal()
        a = self.owner.analysis
        pal = plot_palette()
        if proposal is None:
            self.preview_info.setText('Preview first. Apply records exactly the staged cycles; Undo restores them.')
            set_style(self.preview_info, f"color: {pal.muted}; font-size: 11.5px;")
            set_style(self.preview_box, "#DistributionPreviewBox { background: transparent; border: none; }")
            self.cycles_toggle.hide()
            self.cycles_list.hide()
            self.cycles_list.clear()
            self._cycle_count = 0
            self.comparison.clear()
            self._comparison = None
            return

        cycle_nums = [str(int(a.run.cycle[r])) for r in proposal.cycles]
        self._cycle_count = len(cycle_nums)
        noun = "cycle" if self._cycle_count == 1 else "cycles"
        rule_desc = proposal.describe().rsplit(':', 1)[0].strip()
        self.preview_info.setText(
            f"Would reject {self._cycle_count} {noun}\n"
            f"{rule_desc}\n"
            "Shared union; flags never reject blocks"
        )
        set_style(self.preview_info, f"color: {pal.preview}; font-size: 11.5px; font-weight: 600;")
        set_style(self.preview_box,
                  f"#DistributionPreviewBox {{ background: {pal.previewSoft}; "
                  f"border: 1px solid {pal.previewBorder}; border-radius: 8px; }}")
        if cycle_nums:
            self.cycles_list.setText(', '.join(cycle_nums))
            set_style(self.cycles_list, f"color: {pal.text}; font-size: 11px;")
            auto_open = self._cycle_count <= 8
            if self._comparison is not proposal:
                self.cycles_toggle.blockSignals(True)
                self.cycles_toggle.setChecked(auto_open)
                self.cycles_toggle.blockSignals(False)
            self.cycles_toggle.show()
            self._toggle_cycles_list(self.cycles_toggle.isChecked())
        else:
            self.cycles_toggle.hide()
            self.cycles_list.hide()

        if self._comparison is not proposal:
            parts = []
            table_rows = []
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
                n_before, n_after = b.get("n", s.n_used), after.get("n", s.n_used)
                se_before = format_number(b.get("se_pct", s.se_pct), 3)
                se_after = format_number(after.get("se_pct", s.se_pct), 3)
                line = f'{key}\nn {n_before} → {n_after} · %SE {se_before} → {se_after}'
                result, reason = diagnostics(a, key)
                if result:
                    rows = np.setdiff1d(result.run.rows, list(targets.get(key, ())))
                    cov = a.expected_sigma().covariance(key)
                    precision = PrecisionCache(cov).subset(rows)
                    after_stats = describe(a.column(key)[rows], cov[np.ix_(rows, rows)], a.run.cycle[rows], rows=rows, precision=precision)
                    mean_before = format_number(result.run.mean)
                    mean_after = format_number(after_stats.mean)
                    sp_before = f"{result.run.spread:.2f}"
                    sp_after = f"{after_stats.spread:.2f}"
                    line += f'\nGLS mean {mean_before} → {mean_after}\nSpread {sp_before}× → {sp_after}× expected'
                    table_rows.append({
                        "key": key,
                        "n": f"{n_before}→{n_after}",
                        "spread": f"{sp_before}→{sp_after}×",
                        "spread_changed": sp_before != sp_after,
                        "se": f"{se_before}→{se_after}",
                        "detail": f"GLS mean {mean_before} → {mean_after}",
                    })
                else:
                    line += '\nExpected unavailable — ' + reason
                    table_rows.append({
                        "key": key,
                        "n": f"{n_before}→{n_after}",
                        "spread": "—",
                        "spread_changed": False,
                        "se": f"{se_before}→{se_after}",
                        "detail": f"Expected unavailable — {reason}",
                    })
                parts.append(line)
            plain = 'Before → after · all affected ratios\n\n' + '\n\n'.join(parts)
            self.comparison.set_rows(table_rows, plain)
            self._comparison = proposal
        self.comparison.apply_theme()
