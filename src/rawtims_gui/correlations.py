"""Live empirical correlations; independent of the completeness of a contract row."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass

from PySide6 import QtCore, QtGui, QtWidgets
from shiboken6 import isValid

from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.studio.theme import THEMES, ThemeSpec, active_theme, theme_color

_REGULAR_HEIGHT = 176
_COMPACT_HEIGHT = 146
_MAX_SHOWN = 7

_THEME_EVENTS = (
    QtCore.QEvent.Type.PaletteChange,
    QtCore.QEvent.Type.ApplicationPaletteChange,
    QtCore.QEvent.Type.StyleChange,
    QtCore.QEvent.Type.FontChange,
)

_RATIO_PARTS_RE = re.compile(r'^(\d+)[A-Za-z]*/(\d+)[A-Za-z]*$')


def number(value):
    return f'{value:+.2f}' if value is not None and math.isfinite(value) else '—'


def _current_theme(widget: QtWidgets.QWidget) -> ThemeSpec:
    app = QtWidgets.QApplication.instance()
    if app is not None and app.property('upbrpy.resolved_theme'):
        return active_theme(app)
    bg = widget.palette().color(QtGui.QPalette.ColorRole.Window)
    return THEMES['dark'] if bg.lightnessF() < 0.5 else THEMES['light']


def _short_label(key: str) -> str:
    return key.split(' ')[0]


def _compact_labels(labels: list[str]) -> list[str]:
    """Build shortest unambiguous compact isotope ratio labels (e.g. 206/204 -> 6/4)."""
    if not labels:
        return []
    parsed = [_RATIO_PARTS_RE.match(label) for label in labels]
    if all(parsed):
        nums = [m.group(1) for m in parsed]
        dens = [m.group(2) for m in parsed]
        # First try stripping element letters only (e.g. 206Pb/204Pb -> 206/204).
        stripped = [f'{a}/{b}' for a, b in zip(nums, dens)]
        # Next try dropping a shared 2-digit prefix on 3-digit masses (206/204 -> 6/4).
        if all(len(a) == 3 and len(b) == 3 for a, b in zip(nums, dens)):
            prefixes = {a[:2] for a in nums} | {b[:2] for b in dens}
            if len(prefixes) == 1:
                short1 = [f'{a[2:]}/{b[2:]}' for a, b in zip(nums, dens)]
                if len(set(short1)) == len(labels):
                    return short1
        # Next try last 2 digits (e.g. 206/238 -> 06/38).
        if all(len(a) >= 2 and len(b) >= 2 for a, b in zip(nums, dens)):
            short2 = [f'{a[-2:]}/{b[-2:]}' for a, b in zip(nums, dens)]
            if len(set(short2)) == len(labels):
                return short2
        if len(set(stripped)) == len(labels):
            return stripped
    return list(labels)


_ALIGN_LEFT = QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
_ALIGN_RIGHT = QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
_NO_PEN = QtCore.Qt.PenStyle.NoPen
_NO_BRUSH = QtCore.Qt.BrushStyle.NoBrush
_ELIDE_RIGHT = QtCore.Qt.TextElideMode.ElideRight
_ELIDE_MIDDLE = QtCore.Qt.TextElideMode.ElideMiddle


@dataclass(frozen=True)
class _VisualPalette:
    theme_name: str
    is_dark: bool
    surface: QtGui.QColor
    header_bg: QtGui.QColor
    footer_bg: QtGui.QColor
    border: QtGui.QColor
    border_pen: QtGui.QPen
    divider_pen: QtGui.QPen
    text: QtGui.QColor
    muted: QtGui.QColor
    faint: QtGui.QColor
    accent: QtGui.QColor
    accent_focus_pen: QtGui.QPen
    accent_soft: QtGui.QColor
    row_hover: QtGui.QColor
    band_hover: QtGui.QColor
    diag_bg: QtGui.QColor
    warn: QtGui.QColor
    strict_dot: QtGui.QColor
    loose_ring_pen: QtGui.QPen
    loose_ring_accent_pen: QtGui.QPen
    cell_hover_pen: QtGui.QPen
    heat_brushes: dict[int, QtGui.QBrush]


def _build_palette(theme: ThemeSpec) -> _VisualPalette:
    pp = plot_palette(theme)
    is_dark = theme.name == 'dark'
    border = theme_color(theme.input_border)
    divider = QtGui.QColor(theme.muted)
    divider.setAlphaF(0.28 if is_dark else 0.24)
    band_hover = QtGui.QColor(theme.accent)
    band_hover.setAlphaF(0.09 if is_dark else 0.055)
    diag_bg = theme_color(theme.surface_soft if is_dark else theme.input_bg)
    diag_bg.setAlphaF(0.65 if is_dark else 0.85)
    strict_dot = QtGui.QColor(theme.text)
    strict_dot.setAlphaF(0.82)
    accent = QtGui.QColor(theme.accent)
    cell_hover_border = QtGui.QColor(accent)
    cell_hover_border.setAlphaF(0.75)
    pos_hue = QtGui.QColor(pp.expectedNormal)
    neg_hue = QtGui.QColor(theme.danger)

    heat_brushes: dict[int, QtGui.QBrush] = {}
    for pct in range(-100, 101):
        mag = abs(pct) / 100.0
        if mag < 0.04:
            continue
        strength = ((mag - 0.04) / 0.96) ** 0.85
        base = pos_hue if pct > 0 else neg_hue
        max_alpha = (0.30 if is_dark else 0.28) if pct > 0 else (0.28 if is_dark else 0.25)
        col = QtGui.QColor(base)
        col.setAlphaF(min(max_alpha, strength * max_alpha))
        heat_brushes[pct] = QtGui.QBrush(col)

    return _VisualPalette(
        theme_name=theme.name,
        is_dark=is_dark,
        surface=theme_color(theme.surface),
        header_bg=theme_color(theme.input_bg),
        footer_bg=theme_color(theme.input_bg),
        border=border,
        border_pen=QtGui.QPen(border, 1.0),
        divider_pen=QtGui.QPen(divider, 1.0),
        text=QtGui.QColor(theme.text),
        muted=QtGui.QColor(theme.muted),
        faint=QtGui.QColor(theme.faint),
        accent=accent,
        accent_focus_pen=QtGui.QPen(accent, 1.5),
        accent_soft=theme_color(theme.accent_soft),
        row_hover=theme_color(theme.row_hover),
        band_hover=band_hover,
        diag_bg=diag_bg,
        warn=QtGui.QColor(theme.warn),
        strict_dot=strict_dot,
        loose_ring_pen=QtGui.QPen(QtGui.QColor(theme.muted), 1.25),
        loose_ring_accent_pen=QtGui.QPen(accent, 1.25),
        cell_hover_pen=QtGui.QPen(cell_hover_border, 1.0),
        heat_brushes=heat_brushes,
    )


@dataclass(frozen=True)
class _FontSet:
    base_key: str
    pixels: int
    title: QtGui.QFont
    header: QtGui.QFont
    label: QtGui.QFont
    numeric: QtGui.QFont
    footer: QtGui.QFont
    fm_title: QtGui.QFontMetrics
    fm_header: QtGui.QFontMetrics
    fm_label: QtGui.QFontMetrics
    fm_numeric: QtGui.QFontMetrics
    fm_footer: QtGui.QFontMetrics


def _make_font(base: QtGui.QFont, pixels: int, weight: QtGui.QFont.Weight, *, tabular: bool = False) -> QtGui.QFont:
    font = QtGui.QFont(base)
    font.setPixelSize(pixels)
    font.setWeight(weight)
    if tabular and hasattr(QtGui.QFont, 'Tag'):
        font.setFeature(QtGui.QFont.Tag('tnum'), 1)
    return font


def _build_fonts(base: QtGui.QFont, pixels: int) -> _FontSet:
    title = _make_font(base, pixels, QtGui.QFont.Weight.DemiBold)
    header = _make_font(base, pixels, QtGui.QFont.Weight.Medium)
    label = _make_font(base, pixels, QtGui.QFont.Weight.DemiBold)
    numeric = _make_font(base, pixels, QtGui.QFont.Weight.Normal, tabular=True)
    footer = _make_font(base, pixels, QtGui.QFont.Weight.Normal, tabular=True)
    return _FontSet(
        base_key=base.key(),
        pixels=pixels,
        title=title,
        header=header,
        label=label,
        numeric=numeric,
        footer=footer,
        fm_title=QtGui.QFontMetrics(title),
        fm_header=QtGui.QFontMetrics(header),
        fm_label=QtGui.QFontMetrics(label),
        fm_numeric=QtGui.QFontMetrics(numeric),
        fm_footer=QtGui.QFontMetrics(footer),
    )


@dataclass(frozen=True)
class _RowMetrics:
    title_h: int
    header_h: int
    top_pad: int
    row_h: int
    divider_gap: int
    footer_h: int

    def row_y(self, row: int, split_index: int | None) -> int:
        y = self.title_h + self.header_h + self.top_pad + row * self.row_h
        if split_index is not None and row >= split_index:
            y += self.divider_gap
        return y

    def divider_y(self, split_index: int) -> float:
        return self.title_h + self.header_h + self.top_pad + split_index * self.row_h + self.divider_gap / 2.0


_REGULAR_METRICS = _RowMetrics(title_h=19, header_h=17, top_pad=1, row_h=16, divider_gap=2, footer_h=21)
_COMPACT_METRICS = _RowMetrics(title_h=15, header_h=14, top_pad=1, row_h=13, divider_gap=2, footer_h=18)


def _draw_group_marker(
    painter: QtGui.QPainter,
    cx: float,
    cy: float,
    radius: float,
    strict: bool,
    fill_color: QtGui.QColor,
    ring_pen: QtGui.QPen,
) -> None:
    if strict:
        painter.setPen(_NO_PEN)
        painter.setBrush(fill_color)
        painter.drawEllipse(QtCore.QPointF(cx, cy), radius, radius)
    else:
        painter.setPen(ring_pen)
        painter.setBrush(_NO_BRUSH)
        painter.drawEllipse(QtCore.QPointF(cx, cy), radius - 0.35, radius - 0.35)


def _draw_mismatch_corner(painter: QtGui.QPainter, rect: QtCore.QRectF, color: QtGui.QColor, size: float = 3.8) -> None:
    # Tuck the small corner triangle slightly inside the rounded corner without clipping overhead.
    x2 = rect.right() - 0.8
    y1 = rect.top() + 0.8
    painter.setPen(_NO_PEN)
    painter.setBrush(color)
    painter.drawPolygon(QtGui.QPolygonF((
        QtCore.QPointF(x2 - size, y1),
        QtCore.QPointF(x2, y1),
        QtCore.QPointF(x2, y1 + size),
    )))


def _heatmap_brush(rho: float, pal: _VisualPalette) -> QtGui.QBrush | None:
    if not math.isfinite(rho):
        return None
    return pal.heat_brushes.get(round(rho * 100.0))


class _CorrelationSurface(QtWidgets.QWidget):
    """Fixed geometry and native QPainter table surface with keyboard and hover support."""

    def __init__(self, kind: str, panel: CorrelationPanel):
        super().__init__(panel)
        self.kind = kind
        self._panel = panel
        self.rows: list[tuple[str, str, str, str]] = []
        self.data: dict | None = None
        self.shown: list[int] = []
        self.pixels = 11
        self._focus_row: int | None = None
        self._focus_cell: tuple[int, int] | None = None
        # Cached horizontal column geometry (recomputed on resize/key/font change).
        self._col_cache_key: tuple | None = None
        self._summary_cols: list[tuple[str, float, float]] = []
        self._summary_elided_ratios: list[str] = []
        self._summary_elided_numbers: dict[tuple[str, int], str] = {}
        self._summary_show_empirical: bool = True
        self._matrix_row_x: float = 0.0
        self._matrix_row_w: float = 0.0
        self._matrix_cell_x0: float = 0.0
        self._matrix_cell_w: float = 0.0
        self._matrix_elide_numbers = False
        self._matrix_col_labels: list[str] = []
        self._matrix_row_labels: list[str] = []
        self._matrix_grid_right: float = 0.0
        self._matrix_title_str: str = 'Measured correlation (ρ)'
        self._matrix_cap_text: str = ''
        self._matrix_title_w: float = 0.0

        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored)
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setAccessibleName('Empirical ratio summary' if kind == 'summary' else 'Measured correlation matrix')
        self.setToolTip(
            'Empirical ratio summary · click a ratio row to focus'
            if kind == 'summary'
            else 'Measured empirical Pearson correlation (ρ) · click a cell to inspect pair'
        )

    def _metrics(self) -> _RowMetrics:
        return _COMPACT_METRICS if self.pixels <= 10 else _REGULAR_METRICS

    def _invalidate_layout(self) -> None:
        self._col_cache_key = None

    def _ensure_columns(self) -> None:
        fonts = self._panel._ensure_fonts()
        w = self.width()
        total_keys = len(self.data['keys']) if self.data is not None else 0
        key = (w, self.pixels, fonts.base_key, self._panel._labels_sig,
               self._panel._numeric_widths, total_keys)
        if self._col_cache_key == key:
            return
        self._col_cache_key = key

        if self.kind == 'summary':
            self._compute_summary_columns(w, fonts)
        else:
            self._compute_matrix_columns(w, fonts)

    def _compute_summary_columns(self, width: int, fonts: _FontSet) -> None:
        self._summary_elided_numbers.clear()
        pad_l = 8.0 if width >= 175 else 5.0
        pad_r = 8.0 if width >= 175 else 4.0
        usable = max(0.0, width - pad_l - pad_r)
        if usable <= 0:
            self._summary_cols = []
            return
        # Cap total column spread so rows stay effortless to scan on wide screens.
        table_w = min(usable, 300.0 if self.pixels >= 11 else 276.0)
        fm_l, fm_h = fonts.fm_label, fonts.fm_header
        marker_pad = 10.5 if self.pixels >= 11 else 9.0
        short_labels = self._panel._short_labels
        ratio_need = max([fm_h.horizontalAdvance('Ratio')] + [fm_l.horizontalAdvance(s) for s in short_labels], default=42) + marker_pad + 3.0
        mean_need, se2_need, n_need = self._panel._numeric_widths

        # Keep 2SE whenever all 4 columns fit cleanly without text overlap.
        min_4col = ratio_need + min(mean_need, 62.0 if self.pixels >= 11 else 56.0) + min(se2_need, 48.0 if self.pixels >= 11 else 44.0) + n_need
        show_se2 = table_w >= min_4col

        if show_se2:
            raw = [ratio_need, mean_need, se2_need, n_need]
            names = ['Ratio', 'Mean', '2SE', 'n']
            total_need = sum(raw)
            if total_need <= table_w:
                extra = table_w - total_need
                # Distribute modest breathing space mostly to Ratio and Mean, keep n tight.
                widths = [raw[0] + extra * 0.25, raw[1] + extra * 0.38, raw[2] + extra * 0.27, raw[3] + extra * 0.10]
            else:
                # Trim from Mean and 2SE proportionally while keeping Ratio and n intact.
                fixed = raw[0] + raw[3]
                rem = max(20.0, table_w - fixed)
                flex = max(1.0, raw[1] + raw[2])
                widths = [raw[0], rem * (raw[1] / flex), rem * (raw[2] / flex), raw[3]]
        else:
            # Drop 2SE column last to protect Matrix width and prevent any overlap.
            names = ['Ratio', 'Mean', 'n']
            n_w = min(n_need, max(20.0, table_w * 0.20))
            ratio_w = min(ratio_need, max(42.0, table_w - n_w - 44.0))
            mean_w = max(24.0, table_w - ratio_w - n_w)
            widths = [ratio_w, mean_w, n_w]

        cols: list[tuple[str, float, float]] = []
        x = pad_l
        for name, cw in zip(names, widths):
            cols.append((name, x, cw))
            x += cw
        self._summary_cols = cols
        marker_advance = 10.0 if self.pixels >= 11 else 8.5
        ratio_tw = max(8, int(widths[0] - marker_advance - 1.5))
        self._summary_elided_ratios = [fm_l.elidedText(s, _ELIDE_RIGHT, ratio_tw) for s in short_labels]
        self._summary_show_empirical = (
            width - pad_l - pad_r >= fonts.fm_title.horizontalAdvance('Ratios') + fm_h.horizontalAdvance('empirical') + 14.0
        )

    def _compute_matrix_columns(self, width: int, fonts: _FontSet) -> None:
        k = len(self.shown)
        if k == 0 or self.data is None:
            self._matrix_row_w = 0.0
            self._matrix_cell_w = 0.0
            self._matrix_col_labels = []
            self._matrix_row_labels = []
            self._matrix_grid_right = 0.0
            return

        pad_l = 8.0 if width >= 310 else 4.0
        pad_r = 8.0 if width >= 310 else 4.0
        usable = max(0.0, width - pad_l - pad_r)
        short_labels = self._panel._short_labels
        compact_labels = self._panel._compact_labels
        fm_l = fonts.fm_label
        fm_h = fonts.fm_header
        fm_n = fonts.fm_numeric

        full_row_w = max((fm_l.horizontalAdvance(s) for s in short_labels), default=44) + 8.0
        compact_row_w = max((fm_l.horizontalAdvance(s) for s in compact_labels), default=18) + 6.0
        full_col_w = max((fm_h.horizontalAdvance(s) for s in short_labels), default=44) + 6.0
        min_num_w = fm_n.horizontalAdvance('+1.00') + 3.0
        max_cell_w = 56.0 if self.pixels >= 11 else 50.0

        # Choose row-heading width: keep full labels whenever cells still fit numeric values cleanly.
        if (usable - full_row_w) / k >= min_num_w:
            row_w = full_row_w
            row_labels = list(short_labels)
        else:
            row_w = compact_row_w
            row_labels = list(compact_labels)

        cell_w = min(max_cell_w, max(16.0, (usable - row_w) / k))
        # Choose column heading labels: full when they fit without colliding, compact otherwise.
        if cell_w >= full_col_w:
            col_labels = list(short_labels)
        else:
            col_labels = list(compact_labels)

        row_pad = 4.0 if row_w >= 34.0 else 2.0
        row_avail = max(8, int(row_w - row_pad))
        col_avail = max(8, int(cell_w - 3.0))

        self._matrix_row_x = pad_l
        self._matrix_row_w = row_w
        self._matrix_cell_x0 = pad_l + row_w
        self._matrix_cell_w = cell_w
        pill_inset = 1.5 if cell_w >= 42.0 else 0.5
        text_r_pad = 3.5 if cell_w >= 44.0 else (2.0 if cell_w >= 39.0 else 1.5)
        text_l_pad = 1.0 if cell_w >= 39.0 else 0.0
        text_w = cell_w - 2.0 * pill_inset - text_l_pad - text_r_pad
        self._matrix_elide_numbers = text_w < fm_n.horizontalAdvance('+1.00')
        self._matrix_row_labels = [fm_l.elidedText(s, _ELIDE_RIGHT, row_avail) for s in row_labels]
        self._matrix_col_labels = [fm_h.elidedText(s, _ELIDE_MIDDLE, col_avail) for s in col_labels]
        self._matrix_grid_right = self._matrix_cell_x0 + k * cell_w

        total_ratios = len(self.data['keys'])
        cap_text = f'{k} of {total_ratios} ratios' if total_ratios > k else ''
        title_avail = max(0.0, width - pad_l - pad_r)
        cap_w = (fm_h.horizontalAdvance(cap_text) + 10.0) if cap_text else 0.0
        self._matrix_cap_text = cap_text
        self._matrix_title_w = max(0.0, title_avail - cap_w)
        self._matrix_title_str = fonts.fm_title.elidedText(
            'Measured correlation (ρ)', _ELIDE_RIGHT, max(40, int(self._matrix_title_w))
        )

    # --- Geometry helpers for painting & hit-testing ---

    def _row_rect(self, row: int) -> QtCore.QRectF:
        m = self._metrics()
        y = m.row_y(row, self._panel._split_index)
        return QtCore.QRectF(0.0, float(y), float(self.width()), float(m.row_h))

    def _matrix_row_heading_rect(self, row: int) -> QtCore.QRectF:
        m = self._metrics()
        y = m.row_y(row, self._panel._split_index)
        return QtCore.QRectF(self._matrix_row_x, float(y), self._matrix_row_w, float(m.row_h))

    def _matrix_col_heading_rect(self, col: int) -> QtCore.QRectF:
        m = self._metrics()
        x = self._matrix_cell_x0 + col * self._matrix_cell_w
        return QtCore.QRectF(x, float(m.title_h), self._matrix_cell_w, float(m.header_h))

    def _matrix_cell_rect(self, row: int, col: int) -> QtCore.QRectF:
        m = self._metrics()
        y = m.row_y(row, self._panel._split_index)
        x = self._matrix_cell_x0 + col * self._matrix_cell_w
        return QtCore.QRectF(x, float(y), self._matrix_cell_w, float(m.row_h))

    def _hit_test(self, pos: QtCore.QPointF) -> tuple[str | None, int | None, int | None]:
        """Return (kind, row, col) where kind is 'row', 'col', 'cell', or None."""
        k = len(self.shown)
        if k == 0 or self.data is None:
            return None, None, None
        self._ensure_columns()
        m = self._metrics()
        x, y = pos.x(), pos.y()

        # Check data rows first.
        split = self._panel._split_index
        hit_row: int | None = None
        for r in range(k):
            ry = m.row_y(r, split)
            if ry <= y < ry + m.row_h:
                hit_row = r
                break

        if self.kind == 'summary':
            if hit_row is not None and 2.0 <= x <= self.width() - 2.0:
                return 'row', hit_row, None
            return None, None, None

        # Matrix: column headings band.
        if m.title_h <= y < m.title_h + m.header_h:
            if self._matrix_cell_w > 0 and self._matrix_cell_x0 <= x < self._matrix_grid_right:
                c = int((x - self._matrix_cell_x0) / self._matrix_cell_w)
                if 0 <= c < k:
                    return 'col', None, c
            return None, None, None

        if hit_row is not None:
            if self._matrix_row_x <= x < self._matrix_row_x + self._matrix_row_w:
                return 'row', hit_row, None
            if self._matrix_cell_w > 0 and self._matrix_cell_x0 <= x < self._matrix_grid_right:
                c = int((x - self._matrix_cell_x0) / self._matrix_cell_w)
                if 0 <= c < k:
                    return 'cell', hit_row, c
        return None, None, None

    def _dirty_region_for_highlight(self, kind: str | None, row: int | None, col: int | None) -> QtGui.QRegion:
        region = QtGui.QRegion()
        k = len(self.shown)
        if k == 0 or kind is None:
            return region
        self._ensure_columns()
        if self.kind == 'summary':
            target_row = row if row is not None else col
            if target_row is not None and 0 <= target_row < k:
                region += self._row_rect(target_row).adjusted(-2, -2, 2, 2).toAlignedRect()
            return region
        # Matrix: affected row band and/or column band.
        if row is not None and 0 <= row < k:
            region += self._row_rect(row).adjusted(-2, -2, 2, 2).toAlignedRect()
        if col is not None and 0 <= col < k:
            m = self._metrics()
            x = self._matrix_cell_x0 + col * self._matrix_cell_w
            last_y = m.row_y(k - 1, self._panel._split_index) + m.row_h
            col_band = QtCore.QRectF(x - 2, float(m.title_h - 2), self._matrix_cell_w + 4, float(last_y - m.title_h + 4))
            region += col_band.toAlignedRect()
        return region

    # --- Events: hover, click, tooltip, keyboard, theme ---

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in _THEME_EVENTS:
            self._invalidate_layout()
            self._panel._invalidate_caches()
            self.update()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._invalidate_layout()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        kind, row, col = self._hit_test(event.position())
        clickable = (
            kind in ('row', 'col')
            or (kind == 'cell' and row is not None and col is not None and row != col)
        )
        if clickable:
            if self.cursor().shape() != QtCore.Qt.CursorShape.PointingHandCursor:
                self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        elif self.cursor().shape() != QtCore.Qt.CursorShape.ArrowCursor:
            self.unsetCursor()
        self._panel._set_hover(self.kind if kind is not None else None, kind, row, col)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        super().leaveEvent(event)
        if self.cursor().shape() != QtCore.Qt.CursorShape.ArrowCursor:
            self.unsetCursor()
        if self._panel._hover_source == self.kind:
            self._panel._set_hover(None, None, None, None)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        kind, row, col = self._hit_test(event.position())
        if kind is None or self.data is None:
            super().mousePressEvent(event)
            return
        keys = self.data['keys']
        if self.kind == 'summary' and kind == 'row' and row is not None:
            self._focus_row = row
            self._panel._activate_ratio(keys[self.shown[row]])
            event.accept()
            return
        if self.kind == 'matrix':
            if kind == 'row' and row is not None:
                self._focus_cell = (row, -1)
                self._panel._activate_ratio(keys[self.shown[row]])
                event.accept()
                return
            if kind == 'col' and col is not None:
                self._focus_cell = (-1, col)
                self._panel._activate_ratio(keys[self.shown[col]])
                event.accept()
                return
            if kind == 'cell' and row is not None and col is not None:
                self._focus_cell = (row, col)
                if row != col:
                    self._panel._activate_pair(keys[self.shown[row]], keys[self.shown[col]])
                event.accept()
                return
        super().mousePressEvent(event)

    def focusInEvent(self, event: QtGui.QFocusEvent) -> None:
        super().focusInEvent(event)
        k = len(self.shown)
        if k > 0:
            cur = self._panel._current_row_index()
            if self.kind == 'summary':
                if self._focus_row is None or not (0 <= self._focus_row < k):
                    self._focus_row = cur if cur is not None else 0
            else:
                if self._focus_cell is None:
                    base_r = cur if cur is not None else 0
                    if k >= 2:
                        self._focus_cell = (base_r, 1 if base_r == 0 else 0)
                    else:
                        self._focus_cell = (0, -1)
                else:
                    r, c = self._focus_cell
                    if r >= k or c >= k or (r == -1 and c == -1):
                        self._focus_cell = (0, 1 if k >= 2 else -1)
        self._panel._on_focus_changed()
        self.update()

    def focusOutEvent(self, event: QtGui.QFocusEvent) -> None:
        super().focusOutEvent(event)
        self._panel._on_focus_changed()
        self.update()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        k = len(self.shown)
        key = event.key()
        if key == QtCore.Qt.Key.Key_Escape:
            self._focus_row = None
            self._focus_cell = None
            self.clearFocus()
            self._panel._clear_interaction()
            event.accept()
            return
        if k == 0 or self.data is None:
            super().keyPressEvent(event)
            return

        if self.kind == 'summary':
            row = self._focus_row if self._focus_row is not None else 0
            if key == QtCore.Qt.Key.Key_Up:
                self._focus_row = max(0, row - 1)
            elif key == QtCore.Qt.Key.Key_Down:
                self._focus_row = min(k - 1, row + 1)
            elif key == QtCore.Qt.Key.Key_Home:
                self._focus_row = 0
            elif key == QtCore.Qt.Key.Key_End:
                self._focus_row = k - 1
            elif key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Space):
                if 0 <= row < k:
                    self._panel._activate_ratio(self.data['keys'][self.shown[row]])
                event.accept()
                return
            else:
                super().keyPressEvent(event)
                return
            self._panel._on_focus_changed()
            self.update()
            event.accept()
            return

        # Matrix keyboard navigation: row in [-1, k-1], col in [-1, k-1], excluding (-1, -1).
        r, c = self._focus_cell if self._focus_cell is not None else (0, 1 if k >= 2 else -1)
        if key == QtCore.Qt.Key.Key_Up:
            nr = max(-1, r - 1)
            if nr == -1 and c == -1:
                nr = 0
            self._focus_cell = (nr, c)
        elif key == QtCore.Qt.Key.Key_Down:
            self._focus_cell = (min(k - 1, r + 1), c)
        elif key == QtCore.Qt.Key.Key_Left:
            nc = max(-1, c - 1)
            if r == -1 and nc == -1:
                nc = 0
            self._focus_cell = (r, nc)
        elif key == QtCore.Qt.Key.Key_Right:
            self._focus_cell = (r, min(k - 1, c + 1))
        elif key == QtCore.Qt.Key.Key_Home:
            self._focus_cell = (r, 0 if r == -1 else -1)
        elif key == QtCore.Qt.Key.Key_End:
            self._focus_cell = (r, k - 1)
        elif key in (QtCore.Qt.Key.Key_Return, QtCore.Qt.Key.Key_Enter, QtCore.Qt.Key.Key_Space):
            keys = self.data['keys']
            if r == -1 and 0 <= c < k:
                self._panel._activate_ratio(keys[self.shown[c]])
            elif c == -1 and 0 <= r < k:
                self._panel._activate_ratio(keys[self.shown[r]])
            elif 0 <= r < k and 0 <= c < k and r != c:
                self._panel._activate_pair(keys[self.shown[r]], keys[self.shown[c]])
            event.accept()
            return
        else:
            super().keyPressEvent(event)
            return
        self._panel._on_focus_changed()
        self.update()
        event.accept()

    def event(self, ev: QtCore.QEvent) -> bool:
        if ev.type() == QtCore.QEvent.Type.ToolTip and isinstance(ev, QtGui.QHelpEvent):
            kind, row, col = self._hit_test(QtCore.QPointF(ev.pos()))
            tip = self._panel._tooltip_for(self.kind, kind, row, col)
            if tip:
                rect = QtCore.QRect()
                if kind == 'row' and row is not None:
                    rect = (self._row_rect(row) if self.kind == 'summary' else self._matrix_row_heading_rect(row)).toAlignedRect()
                elif kind == 'col' and col is not None:
                    rect = self._matrix_col_heading_rect(col).toAlignedRect()
                elif kind == 'cell' and row is not None and col is not None:
                    rect = self._matrix_cell_rect(row, col).toAlignedRect()
                QtWidgets.QToolTip.showText(ev.globalPos(), tip, self, rect)
            else:
                QtWidgets.QToolTip.hideText()
                ev.ignore()
            return True
        return super().event(ev)

    # --- Native QPainter rendering ---

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if self.data is None or not self.shown:
            return
        self._ensure_columns()
        pal = self._panel._ensure_palette()
        fonts = self._panel._ensure_fonts()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        dirty = event.rect()
        if self.kind == 'summary':
            self._paint_summary(painter, pal, fonts, dirty)
        else:
            self._paint_matrix(painter, pal, fonts, dirty)
        painter.end()

    def _paint_summary(self, p: QtGui.QPainter, pal: _VisualPalette, fonts: _FontSet, dirty: QtCore.QRect) -> None:
        m = self._metrics()
        w = float(self.width())
        pad_l = self._summary_cols[0][1] if self._summary_cols else 8.0
        pad_r = 8.0 if w >= 175 else 4.0
        dirty_top, dirty_bot = dirty.top(), dirty.bottom()

        if dirty_top <= m.title_h:
            p.setFont(fonts.title)
            p.setPen(pal.text)
            title_rect = QtCore.QRectF(pad_l, 0.0, max(0.0, w - pad_l - pad_r), float(m.title_h))
            p.drawText(title_rect, _ALIGN_LEFT, 'Ratios')
            if self._summary_show_empirical:
                p.setFont(fonts.header)
                p.setPen(pal.faint)
                p.drawText(title_rect, _ALIGN_RIGHT, 'empirical')

        hdr_bot = m.title_h + m.header_h
        if dirty_top <= hdr_bot and dirty_bot >= m.title_h:
            p.fillRect(QtCore.QRectF(0.0, float(m.title_h), w, float(m.header_h)), pal.header_bg)
            p.setPen(pal.border_pen)
            p.drawLine(QtCore.QPointF(0.0, m.title_h + 0.5), QtCore.QPointF(w, m.title_h + 0.5))
            p.drawLine(QtCore.QPointF(0.0, hdr_bot - 0.5), QtCore.QPointF(w, hdr_bot - 0.5))
            p.setFont(fonts.header)
            p.setPen(pal.muted)
            for name, cx, cw in self._summary_cols:
                if name == 'Ratio':
                    p.drawText(QtCore.QRectF(cx, float(m.title_h), max(0.0, cw), float(m.header_h)), _ALIGN_LEFT, name)
                else:
                    p.drawText(QtCore.QRectF(cx, float(m.title_h), max(0.0, cw - 2.0), float(m.header_h)), _ALIGN_RIGHT, name)

        k = len(self.shown)
        split = self._panel._split_index
        cur_row = self._panel._current_row_index()
        hl_row, hl_secondary = self._panel._highlighted_summary_rows()
        focused_row = self._focus_row if self.hasFocus() else None
        strict_flags = self._panel._strict_flags
        elided_ratios = self._summary_elided_ratios
        marker_r = 2.5 if self.pixels >= 11 else 2.1
        marker_advance = 10.0 if self.pixels >= 11 else 8.5
        number_text = self._summary_elided_numbers
        if len(number_text) > 128:
            number_text.clear()
        row_h = float(m.row_h)

        for r_idx in range(k):
            y = float(m.row_y(r_idx, split))
            if y > dirty_bot + 2 or y + row_h < dirty_top - 2:
                continue
            row_rect = QtCore.QRectF(2.0, y, max(0.0, w - 4.0), row_h)
            is_cur = (r_idx == cur_row)
            is_hov = (r_idx == hl_row)
            is_sec = (r_idx == hl_secondary and not is_hov)

            if is_cur or is_hov or is_sec:
                p.setPen(_NO_PEN)
                p.setBrush(pal.accent_soft if is_cur else (pal.row_hover if is_hov else pal.band_hover))
                p.drawRoundedRect(row_rect.adjusted(1.0, 0.5, -1.0, -0.5), 4.0, 4.0)
                if is_cur and focused_row != r_idx:
                    p.setBrush(pal.accent)
                    bar_x = 1.5 if pad_l < 6.0 else row_rect.left() + 1.5
                    p.drawRoundedRect(QtCore.QRectF(bar_x, y + 2.0, 2.0, max(4.0, row_h - 4.0)), 1.0, 1.0)

            if focused_row == r_idx:
                p.setBrush(_NO_BRUSH)
                p.setPen(pal.accent_focus_pen)
                p.drawRoundedRect(row_rect.adjusted(1.25, 0.75, -1.25, -0.75), 4.0, 4.0)

            vals = self.rows[r_idx]
            strict = strict_flags[r_idx] if r_idx < len(strict_flags) else True
            for col_name, cx, cw in self._summary_cols:
                if col_name == 'Ratio':
                    _draw_group_marker(
                        p, cx + marker_r + 1.0, y + row_h * 0.5, marker_r, strict,
                        pal.accent if is_cur else pal.strict_dot,
                        pal.loose_ring_accent_pen if is_cur else pal.loose_ring_pen,
                    )
                    p.setFont(fonts.label)
                    p.setPen(pal.accent if is_cur else pal.text)
                    tx = cx + marker_advance
                    tw = max(0.0, cw - marker_advance - 1.5)
                    p.drawText(QtCore.QRectF(tx, y, tw, row_h), _ALIGN_LEFT, elided_ratios[r_idx])
                else:
                    raw = vals[1] if col_name == 'Mean' else (vals[2] if col_name == '2SE' else vals[3])
                    p.setFont(fonts.numeric)
                    p.setPen(pal.faint if raw == '—' else (pal.muted if col_name in ('2SE', 'n') and not is_cur and not is_hov else pal.text))
                    tw = max(0.0, cw - 2.0)
                    text_key = (raw, int(tw))
                    txt = number_text.get(text_key)
                    if txt is None:
                        txt = fonts.fm_numeric.elidedText(raw, _ELIDE_RIGHT, text_key[1])
                        number_text[text_key] = txt
                    p.drawText(QtCore.QRectF(cx, y, tw, row_h), _ALIGN_RIGHT, txt)

        if split is not None and 0 < split < k:
            dy = m.divider_y(split)
            p.setPen(pal.divider_pen)
            p.drawLine(QtCore.QPointF(pad_l, dy), QtCore.QPointF(w - pad_r, dy))

    def _paint_matrix(self, p: QtGui.QPainter, pal: _VisualPalette, fonts: _FontSet, dirty: QtCore.QRect) -> None:
        m = self._metrics()
        w = float(self.width())
        k = len(self.shown)
        pad_l = self._matrix_row_x
        pad_r = pad_l
        dirty_top, dirty_bot = dirty.top(), dirty.bottom()

        if dirty_top <= m.title_h:
            p.setFont(fonts.title)
            p.setPen(pal.text)
            p.drawText(QtCore.QRectF(pad_l, 0.0, self._matrix_title_w, float(m.title_h)), _ALIGN_LEFT, self._matrix_title_str)
            if self._matrix_cap_text:
                p.setFont(fonts.header)
                p.setPen(pal.muted)
                p.drawText(QtCore.QRectF(pad_l, 0.0, max(0.0, w - pad_l - pad_r), float(m.title_h)), _ALIGN_RIGHT, self._matrix_cap_text)

        hdr_bot = m.title_h + m.header_h
        split = self._panel._split_index
        cur_row = self._panel._current_row_index()
        hl_row, hl_col, hl_cell = self._panel._highlighted_matrix_targets()
        focus_cell = self._focus_cell if self.hasFocus() else None

        if dirty_top <= hdr_bot and dirty_bot >= m.title_h:
            p.fillRect(QtCore.QRectF(0.0, float(m.title_h), w, float(m.header_h)), pal.header_bg)
            p.setPen(pal.border_pen)
            p.drawLine(QtCore.QPointF(0.0, m.title_h + 0.5), QtCore.QPointF(w, m.title_h + 0.5))
            p.drawLine(QtCore.QPointF(0.0, hdr_bot - 0.5), QtCore.QPointF(w, hdr_bot - 0.5))

            for c_idx in range(k):
                crect = self._matrix_col_heading_rect(c_idx)
                is_cur_c = (c_idx == cur_row)
                is_hl_c = (c_idx == hl_col)
                if is_cur_c or is_hl_c:
                    p.setPen(_NO_PEN)
                    p.setBrush(pal.accent_soft if is_cur_c else pal.row_hover)
                    p.drawRoundedRect(crect.adjusted(1.5, 1.5, -1.5, -1.5), 3.5, 3.5)
                if focus_cell == (-1, c_idx):
                    p.setBrush(_NO_BRUSH)
                    p.setPen(pal.accent_focus_pen)
                    p.drawRoundedRect(crect.adjusted(1.0, 1.0, -1.0, -1.0), 3.5, 3.5)
                p.setFont(fonts.label if (is_cur_c or is_hl_c) else fonts.header)
                p.setPen(pal.accent if is_cur_c else (pal.text if is_hl_c else pal.muted))
                p.drawText(crect.adjusted(1.0, 0.0, -2.5, 0.0), _ALIGN_RIGHT, self._matrix_col_labels[c_idx])

        # Subtle column & row hover bands behind cells.
        if hl_col is not None and 0 <= hl_col < k:
            cx = self._matrix_cell_x0 + hl_col * self._matrix_cell_w
            y1 = float(m.row_y(k - 1, split) + m.row_h)
            p.fillRect(QtCore.QRectF(cx, float(hdr_bot), self._matrix_cell_w, max(0.0, y1 - hdr_bot)), pal.band_hover)

        if hl_row is not None and 0 <= hl_row < k:
            ry = float(m.row_y(hl_row, split))
            p.fillRect(QtCore.QRectF(pad_l - 2.0, ry, max(0.0, self._matrix_grid_right - pad_l + 4.0), float(m.row_h)), pal.band_hover)

        rho_arr = self.data['rho']
        mismatch_arr = self.data['mismatch']
        pill_v_inset = 1.0 if self.pixels >= 11 else 0.5
        pill_h_inset = 1.5 if self._matrix_cell_w >= 42.0 else 0.5
        pill_radius = 3.5 if self.pixels >= 11 else 3.0
        text_r_pad = 3.5 if self._matrix_cell_w >= 44.0 else (2.0 if self._matrix_cell_w >= 39.0 else 1.5)
        text_l_pad = 1.0 if self._matrix_cell_w >= 39.0 else 0.0
        row_pad = 2.0 if self._matrix_row_w >= 34.0 else 1.0
        corner_sz = 3.7 if self.pixels >= 11 else 3.1
        row_h = float(m.row_h)
        cell_x0 = self._matrix_cell_x0
        cell_w = self._matrix_cell_w
        pill_w = cell_w - 2.0 * pill_h_inset
        pill_h = row_h - 2.0 * pill_v_inset
        shown = self.shown

        for r_idx, i in enumerate(shown):
            ry = float(m.row_y(r_idx, split))
            if ry > dirty_bot + 2 or ry + row_h < dirty_top - 2:
                continue
            rrect = QtCore.QRectF(pad_l, ry, self._matrix_row_w, row_h)
            is_cur_r = (r_idx == cur_row)
            is_hl_r = (r_idx == hl_row)
            if is_cur_r or is_hl_r:
                p.setPen(_NO_PEN)
                p.setBrush(pal.accent_soft if is_cur_r else pal.row_hover)
                p.drawRoundedRect(rrect.adjusted(0.0, 0.5, -1.5, -0.5), 3.5, 3.5)
            if focus_cell == (r_idx, -1):
                p.setBrush(_NO_BRUSH)
                p.setPen(pal.accent_focus_pen)
                p.drawRoundedRect(rrect.adjusted(0.5, 0.75, -1.5, -0.75), 3.5, 3.5)

            p.setFont(fonts.label)
            p.setPen(pal.accent if is_cur_r else pal.text)
            p.drawText(rrect.adjusted(row_pad, 0.0, -row_pad, 0.0), _ALIGN_LEFT, self._matrix_row_labels[r_idx])

            p.setFont(fonts.numeric)
            py = ry + pill_v_inset
            for c_idx, j in enumerate(shown):
                px = cell_x0 + c_idx * cell_w + pill_h_inset
                pill = QtCore.QRectF(px, py, pill_w, pill_h)
                is_diag = (i == j)
                val = float(rho_arr[i, j])
                is_active_cell = (hl_cell == (r_idx, c_idx))
                is_focused_cell = (focus_cell == (r_idx, c_idx))

                brush = pal.diag_bg if is_diag else _heatmap_brush(val, pal)
                if brush is not None or is_active_cell:
                    p.setPen(pal.cell_hover_pen if (is_active_cell and not is_diag) else _NO_PEN)
                    p.setBrush(brush if brush is not None else pal.row_hover)
                    p.drawRoundedRect(pill, pill_radius, pill_radius)

                if bool(mismatch_arr[i, j]):
                    _draw_mismatch_corner(p, pill, pal.warn, size=corner_sz)

                if is_focused_cell:
                    p.setBrush(_NO_BRUSH)
                    p.setPen(pal.accent_focus_pen)
                    p.drawRoundedRect(pill.adjusted(0.25, 0.25, -0.25, -0.25), pill_radius, pill_radius)

                val_str = number(val)
                p.setPen(pal.faint if (is_diag or val_str == '—') else pal.text)
                if self._matrix_elide_numbers:
                    val_str = fonts.fm_numeric.elidedText(val_str, _ELIDE_RIGHT, int(pill_w - text_l_pad - text_r_pad))
                p.drawText(
                    QtCore.QRectF(px + text_l_pad, py, pill_w - text_l_pad - text_r_pad, pill_h),
                    _ALIGN_RIGHT,
                    val_str,
                )

        if split is not None and 0 < split < k:
            dy = m.divider_y(split)
            p.setPen(pal.divider_pen)
            p.drawLine(QtCore.QPointF(pad_l, dy), QtCore.QPointF(self._matrix_grid_right, dy))
            vx = cell_x0 + split * cell_w
            p.drawLine(QtCore.QPointF(vx, float(m.title_h + 2)), QtCore.QPointF(vx, float(m.row_y(k - 1, split) + m.row_h)))


class CorrelationPanel(QtWidgets.QWidget):
    ratioActivated = QtCore.Signal(str)
    pairActivated = QtCore.Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('LiveCorrelations')
        self.setAccessibleName('Live ratio summary and correlation matrix')
        self.setFixedHeight(_REGULAR_HEIGHT)
        self._compact = False
        self._pixels = 11
        self._palette_cache: _VisualPalette | None = None
        self._font_cache: _FontSet | None = None

        self._current_key: str | None = None
        self._group_keys: frozenset[str] = frozenset()
        self._short_labels: list[str] = []
        self._compact_labels: list[str] = []
        self._labels_sig: tuple[str, ...] = ()
        self._layout_sig: tuple | None = None
        self._analysis = None
        self._shown_keys: tuple[str, ...] = ()
        self._numeric_widths = (0.0, 0.0, 0.0)
        self._numeric_measure_cache: dict[str, int] = {}
        self._strict_flags: list[bool] = []
        self._split_index: int | None = None
        self._has_mismatch: bool = False

        # Coordinated hover state.
        self._hover_source: str | None = None
        self._hover_kind: str | None = None
        self._hover_row: int | None = None
        self._hover_col: int | None = None

        # Cached layout geometry (updated in _layout_children).
        self._divider_x: int = 0
        self._footer_rect = QtCore.QRect()
        self._card_path_key: tuple[int, int] | None = None
        self._card_path = QtGui.QPainterPath()
        self._card_rect = QtCore.QRectF()

        self.summary = _CorrelationSurface('summary', self)
        self.matrix = _CorrelationSurface('matrix', self)
        self.hide()

    # --- Public interface ---

    def fit_height(self, height: int) -> None:
        compact = height < 800
        target_h = _COMPACT_HEIGHT if compact else _REGULAR_HEIGHT
        pixels = 10 if compact else 11
        changed = (compact != self._compact) or (self.height() != target_h) or (pixels != self._pixels)
        self._compact = compact
        self._pixels = pixels
        self.setFixedHeight(target_h)
        for widget in (self.summary, self.matrix):
            widget.pixels = pixels
            widget._invalidate_layout()
        if changed:
            self._font_cache = None
            self._layout_children()
            self.summary.update()
            self.matrix.update()
            self.update()

    def set_current(self, key: str | None) -> None:
        if key == self._current_key:
            return
        self._current_key = key
        self.summary.update()
        self.matrix.update()

    def refresh(self, analysis) -> None:
        self.setVisible(analysis is not None and bool(analysis.ratio_keys))
        if analysis is None:
            self._analysis = None
            self._shown_keys = ()
            self.summary._focus_row = None
            self.matrix._focus_cell = None
            self._clear_interaction()
            return
        data = analysis.correlation_matrix()
        keys = data['keys']
        shown = list(range(min(_MAX_SHOWN, len(keys))))
        shown_keys = tuple(keys[i] for i in shown)
        if analysis is not self._analysis or shown_keys != self._shown_keys:
            self.summary._focus_row = None
            self.matrix._focus_cell = None
            self._clear_interaction()
            self._numeric_widths = (0.0, 0.0, 0.0)
        self._analysis = analysis
        self._shown_keys = shown_keys
        group_keys = frozenset(analysis.group_keys)
        rows = []
        for i in shown:
            stats = analysis.stats(keys[i])
            if analysis.mapping is not None:
                from rawtims.mapping import ratio_stats
                direct = next((m for m in analysis.mapping.ratios.values() if m.key == keys[i] and not m.inverted), None)
                if direct is not None:
                    stats = ratio_stats(analysis, direct)
            badge = '●' if keys[i] in group_keys else '○'
            fmt = lambda value, spec: format(value, spec) if math.isfinite(value) else '—'
            rows.append((badge + ' ' + _short_label(keys[i]), fmt(stats.mean, '.6g'), fmt(2 * stats.se, '.3g'), str(stats.n_used)))

        self._group_keys = group_keys
        new_short = [_short_label(keys[i]) for i in shown]
        new_sig = tuple(new_short)
        labels_changed = (new_sig != self._labels_sig)
        if labels_changed:
            self._short_labels = new_short
            self._compact_labels = _compact_labels(new_short)
            self._labels_sig = new_sig
            self._layout_sig = None
        self._strict_flags = [keys[i] in group_keys for i in shown]
        self._split_index = self._compute_split_index(self._strict_flags)
        old_mismatch = self._has_mismatch
        self._has_mismatch = bool(data['mismatch'].any()) if len(keys) else False

        self.summary.rows = rows
        self._grow_numeric_widths(self._ensure_fonts())
        for widget in (self.summary, self.matrix):
            widget.data = data
            widget.shown = shown
            if labels_changed:
                widget._invalidate_layout()

        self._layout_children()
        self.summary.update()
        self.matrix.update()
        if labels_changed or old_mismatch != self._has_mismatch or self._effective_target()[1] is not None:
            self.update(self._footer_rect if not self._footer_rect.isEmpty() else self.rect())

        self.summary.setAccessibleDescription('\n'.join(' · '.join(row) for row in rows))
        overlaps = '\n'.join(
            f'{a} ↔ {b}: rho={number(data["rho"][i, j])}, n={data["n"][i]}/{data["n"][j]}, overlap n={data["overlap"][i, j]}'
            for i, a in enumerate(keys) for j, b in enumerate(keys) if j > i
        )
        self.matrix.setAccessibleDescription(overlaps)

    # --- Internal helpers ---

    @staticmethod
    def _compute_split_index(strict_flags: list[bool]) -> int | None:
        if len(strict_flags) < 2:
            return None
        transitions = [idx for idx in range(1, len(strict_flags)) if strict_flags[idx] != strict_flags[idx - 1]]
        return transitions[0] if len(transitions) == 1 else None

    def _metrics(self) -> _RowMetrics:
        return _COMPACT_METRICS if self._compact else _REGULAR_METRICS

    def _ensure_palette(self) -> _VisualPalette:
        theme = _current_theme(self)
        if self._palette_cache is None or self._palette_cache.theme_name != theme.name:
            self._palette_cache = _build_palette(theme)
        return self._palette_cache

    def _ensure_fonts(self) -> _FontSet:
        base = self.font()
        if (
            self._font_cache is None
            or self._font_cache.pixels != self._pixels
            or self._font_cache.base_key != base.key()
        ):
            self._font_cache = _build_fonts(base, self._pixels)
            self._numeric_widths = (0.0, 0.0, 0.0)
            self._numeric_measure_cache.clear()
            self._grow_numeric_widths(self._font_cache)
        return self._font_cache

    def _grow_numeric_widths(self, fonts: _FontSet) -> None:
        """Retain width high-water marks until the analysis, keys or font changes."""
        cache = self._numeric_measure_cache
        if len(cache) > 256:
            cache.clear()
        needs = []
        for i, header, padding in ((1, 'Mean', 6.0), (2, '2SE', 6.0), (3, 'n', 5.0)):
            need = fonts.fm_header.horizontalAdvance(header)
            for value in {row[i] for row in self.summary.rows}:
                width = cache.get(value)
                if width is None:
                    width = fonts.fm_numeric.horizontalAdvance(value)
                    cache[value] = width
                need = max(need, width)
            needs.append(need + padding)
        self._numeric_widths = tuple(max(old, new) for old, new in zip(self._numeric_widths, needs))

    def _invalidate_caches(self) -> None:
        self._palette_cache = None
        self._font_cache = None
        self._layout_sig = None

    def _current_row_index(self) -> int | None:
        if self._current_key is None or self.matrix.data is None:
            return None
        keys = self.matrix.data['keys']
        for idx, i in enumerate(self.matrix.shown):
            if keys[i] == self._current_key:
                return idx
        return None

    def _active_focus_target(self) -> tuple[str | None, str | None, int | None, int | None]:
        """Return (source, kind, row, col) for keyboard focus when nothing is hovered."""
        k = len(self.matrix.shown)
        if k == 0:
            return None, None, None, None
        if self.summary.hasFocus() and self.summary._focus_row is not None and 0 <= self.summary._focus_row < k:
            return 'summary', 'row', self.summary._focus_row, None
        if self.matrix.hasFocus() and self.matrix._focus_cell is not None:
            r, c = self.matrix._focus_cell
            if r == -1 and 0 <= c < k:
                return 'matrix', 'col', None, c
            if c == -1 and 0 <= r < k:
                return 'matrix', 'row', r, None
            if 0 <= r < k and 0 <= c < k:
                return 'matrix', 'cell', r, c
        return None, None, None, None

    def _effective_target(self) -> tuple[str | None, str | None, int | None, int | None]:
        if self._hover_kind is not None:
            return self._hover_source, self._hover_kind, self._hover_row, self._hover_col
        return self._active_focus_target()

    def _highlighted_summary_rows(self) -> tuple[int | None, int | None]:
        _src, kind, row, col = self._effective_target()
        if kind == 'row':
            return row, None
        if kind == 'col':
            return col, None
        if kind == 'cell':
            return row, (col if col != row else None)
        return None, None

    def _highlighted_matrix_targets(self) -> tuple[int | None, int | None, tuple[int, int] | None]:
        _src, kind, row, col = self._effective_target()
        if kind == 'row':
            return row, None, None
        if kind == 'col':
            return None, col, None
        if kind == 'cell' and row is not None and col is not None:
            return row, col, (row, col)
        return None, None, None

    def _set_hover(self, source: str | None, kind: str | None, row: int | None, col: int | None) -> None:
        if (source, kind, row, col) == (self._hover_source, self._hover_kind, self._hover_row, self._hover_col):
            return
        _, old_kind, old_row, old_col = self._effective_target()
        self._hover_source, self._hover_kind, self._hover_row, self._hover_col = source, kind, row, col
        _, kind, row, col = self._effective_target()

        # Repaint only the affected rows/columns and the single-line footer.
        sum_dirty = self.summary._dirty_region_for_highlight(old_kind, old_row, old_col)
        sum_dirty += self.summary._dirty_region_for_highlight(kind, row, col)
        if old_kind == 'cell' and old_col is not None and old_col != old_row:
            sum_dirty += self.summary._dirty_region_for_highlight('row', old_col, None)
        if kind == 'cell' and col is not None and col != row:
            sum_dirty += self.summary._dirty_region_for_highlight('row', col, None)
        if not sum_dirty.isEmpty():
            self.summary.update(sum_dirty)

        mat_dirty = self.matrix._dirty_region_for_highlight(old_kind, old_row, old_col)
        mat_dirty += self.matrix._dirty_region_for_highlight(kind, row, col)
        if not mat_dirty.isEmpty():
            self.matrix.update(mat_dirty)

        if not self._footer_rect.isEmpty():
            self.update(self._footer_rect)

    def _on_focus_changed(self) -> None:
        if not isValid(self):
            return
        self.summary.update()
        self.matrix.update()
        if not self._footer_rect.isEmpty():
            self.update(self._footer_rect)

    def _clear_interaction(self) -> None:
        self._hover_source = None
        self._hover_kind = None
        self._hover_row = None
        self._hover_col = None
        self.summary.update()
        self.matrix.update()
        if not self._footer_rect.isEmpty():
            self.update(self._footer_rect)

    def _activate_ratio(self, key: str) -> None:
        self.ratioActivated.emit(key)

    def _activate_pair(self, row_key: str, col_key: str) -> None:
        self.pairActivated.emit(row_key, col_key)

    def _ratio_summary_line(self, r_idx: int) -> str:
        if self.matrix.data is None or not (0 <= r_idx < len(self.summary.rows)):
            return ''
        short = self._short_labels[r_idx]
        group = 'strict' if self._strict_flags[r_idx] else 'loose'
        _, mean_s, se2_s, n_s = self.summary.rows[r_idx]
        return f'{short} · {group} · mean {mean_s} · 2SE {se2_s} · n {n_s}'

    def _pair_summary_line(self, r_idx: int, c_idx: int) -> str:
        data = self.matrix.data
        shown = self.matrix.shown
        if data is None or not (0 <= r_idx < len(shown) and 0 <= c_idx < len(shown)):
            return ''
        i, j = shown[r_idx], shown[c_idx]
        if i == j:
            return self._ratio_summary_line(r_idx)
        sa, sb = self._short_labels[r_idx], self._short_labels[c_idx]
        rho_s = number(float(data['rho'][i, j]))
        na, nb = int(data['n'][i]), int(data['n'][j])
        ov = int(data['overlap'][i, j])
        text = f'{sa} ↔ {sb} · ρ {rho_s} · n {na}/{nb} · overlap {ov}'
        if bool(data['mismatch'][i, j]):
            text += ' · approximate, selections differ'
        return text

    def _tooltip_for(self, surface: str, kind: str | None, row: int | None, col: int | None) -> str:
        data = self.matrix.data
        shown = self.matrix.shown
        if data is None or not shown:
            return ''
        keys = data['keys']
        if kind == 'row' and row is not None and 0 <= row < len(shown):
            full = keys[shown[row]]
            group = 'strict' if self._strict_flags[row] else 'loose'
            _, mean_s, se2_s, n_s = self.summary.rows[row]
            return f'{full} ({group}) · empirical mean {mean_s} · 2SE {se2_s} · n {n_s}\nClick to focus ratio'
        if kind == 'col' and col is not None and 0 <= col < len(shown):
            full = keys[shown[col]]
            group = 'strict' if self._strict_flags[col] else 'loose'
            _, mean_s, se2_s, n_s = self.summary.rows[col]
            return f'{full} ({group}) · empirical mean {mean_s} · 2SE {se2_s} · n {n_s}\nClick to focus ratio'
        if kind == 'cell' and row is not None and col is not None and 0 <= row < len(shown) and 0 <= col < len(shown):
            i, j = shown[row], shown[col]
            if i == j:
                return f'{keys[i]} · self-correlation ({number(float(data["rho"][i, j]))}) · n {int(data["n"][i])}'
            sa, sb = self._short_labels[row], self._short_labels[col]
            rho_s = number(float(data['rho'][i, j]))
            na, nb = int(data['n'][i]), int(data['n'][j])
            ov = int(data['overlap'][i, j])
            line = f'{sa} ↔ {sb} · empirical ρ {rho_s} · n {na}/{nb} · overlap {ov}'
            if bool(data['mismatch'][i, j]):
                return f'{line}\nApproximate, selections differ · click to inspect pair'
            return f'{line}\nClick to inspect pair'
        if surface == 'summary':
            return 'Empirical ratio summary · click a ratio row to focus'
        return 'Measured empirical Pearson correlation (ρ) · click a cell to inspect pair'

    # --- Responsive width allocation (430 px to 1100 px) ---

    def _layout_children(self) -> None:
        w = self.width()
        h = self.height()
        fonts = self._ensure_fonts()
        sig = (w, h, self._pixels, fonts.base_key, self._labels_sig,
               self._numeric_widths, self._split_index)
        if self._layout_sig == sig:
            return
        self._layout_sig = sig
        # Geometry may move under a stationary pointer; discard the entire target.
        self._clear_interaction()
        m = self._metrics()
        # Outer card sits inset 1 px horizontally and 1 px vertically.
        inner_l = 1
        inner_r = max(inner_l, w - 1)
        inner_t = 2
        inner_b = max(inner_t, h - 2)
        footer_h = m.footer_h
        body_h = max(0, inner_b - inner_t - footer_h)
        self._footer_rect = QtCore.QRect(inner_l, inner_t + body_h, max(0, inner_r - inner_l), footer_h)

        avail = max(0, inner_r - inner_l - 1)  # 1 px vertical hairline between tables
        k = len(self.matrix.shown)
        if avail <= 0 or k == 0:
            half = avail // 2
            self._divider_x = inner_l + half
            self.summary.setGeometry(inner_l, inner_t, half, body_h)
            self.matrix.setGeometry(self._divider_x + 1, inner_t, max(0, avail - half), body_h)
            return

        fm_l, fm_n, fm_h = fonts.fm_label, fonts.fm_numeric, fonts.fm_header
        short_labels = self._short_labels
        compact_labels = self._compact_labels

        # Measure Summary widths (4-col preferred, 3-col fallback without 2SE, capped max).
        marker_pad = 10.5 if self._pixels >= 11 else 9.0
        ratio_need = max([fm_h.horizontalAdvance('Ratio')] + [fm_l.horizontalAdvance(s) for s in short_labels], default=44) + marker_pad + 3.0
        mean_need, se2_need, n_need = self._numeric_widths

        sum_pref_4 = math.ceil(ratio_need + mean_need + se2_need + n_need + 18.0)
        sum_min_4 = math.ceil(ratio_need + min(mean_need, 62.0 if self._pixels >= 11 else 56.0) + min(se2_need, 48.0 if self._pixels >= 11 else 44.0) + n_need + 14.0)
        sum_pref_3 = math.ceil(ratio_need + mean_need + n_need + 10.0)
        sum_min_3 = math.ceil(ratio_need + min(mean_need, 52.0 if self._pixels >= 11 else 48.0) + n_need + 8.0)
        sum_max = min(316 if self._pixels >= 11 else 288, sum_pref_4 + 28)

        # Measure Matrix widths (priority when width is tight!).
        full_row_w = max((fm_l.horizontalAdvance(s) for s in short_labels), default=44) + 8.0
        compact_row_w = max((fm_l.horizontalAdvance(s) for s in compact_labels), default=18) + 6.0
        full_col_w = max((fm_h.horizontalAdvance(s) for s in short_labels), default=44) + 6.0
        min_num_w = fm_n.horizontalAdvance('+1.00') + 3.0

        mat_ideal = math.ceil(full_row_w + k * max(full_col_w, 50.0 if self._pixels >= 11 else 45.0) + 16.0)
        mat_compact_cols = math.ceil(full_row_w + k * (min_num_w + 2.0) + 14.0)
        mat_min = math.ceil(compact_row_w + k * min_num_w + 8.0)

        # Allocate giving Matrix priority on narrow panels while keeping Summary calm and capped on wide panels.
        if avail >= sum_pref_4 + mat_ideal:
            sum_w = min(sum_max, sum_pref_4 + int((avail - sum_pref_4 - mat_ideal) * 0.15))
        elif avail >= sum_pref_4 + mat_compact_cols:
            # Matrix has full row headings + clean numeric cells; let Summary fit 4 columns unelided, give rest to Matrix.
            sum_w = sum_pref_4
        elif avail >= sum_min_4 + mat_compact_cols:
            # Keep all 4 summary columns while protecting Matrix compact-column width.
            sum_w = avail - mat_compact_cols
        elif avail >= sum_min_3 + mat_compact_cols:
            # Drop 2SE column so Matrix keeps full row headings and clean numeric cells.
            sum_w = min(sum_pref_3, avail - mat_compact_cols)
        elif avail >= sum_min_3 + mat_min:
            # Narrow window (~430 px): give Matrix priority, drop 2SE, never overlap.
            sum_w = min(sum_pref_3, avail - mat_min)
        else:
            # Extreme fallback below 400 px.
            sum_w = max(96, int(avail * 0.34))

        sum_w = max(96, min(sum_w, avail - 96)) if avail > 192 else avail // 2
        mat_w = max(0, avail - sum_w)

        self._divider_x = inner_l + sum_w
        self.summary.setGeometry(inner_l, inner_t, sum_w, body_h)
        self.matrix.setGeometry(self._divider_x + 1, inner_t, mat_w, body_h)
        self.summary._invalidate_layout()
        self.matrix._invalidate_layout()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._layout_children()

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in _THEME_EVENTS:
            self._invalidate_caches()
            self._layout_children()
            self.update()

    # --- Card chrome & single-line footer painting ---

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        pal = self._ensure_palette()
        fonts = self._ensure_fonts()
        w, h = self.width(), self.height()
        if self._card_path_key != (w, h):
            self._card_path_key = (w, h)
            self._card_rect = QtCore.QRectF(0.5, 1.5, max(0.0, w - 1.0), max(0.0, h - 3.0))
            path = QtGui.QPainterPath()
            path.addRoundedRect(self._card_rect, 9.0, 9.0)
            self._card_path = path

        card_rect = self._card_rect
        card_path = self._card_path
        dirty = event.rect()

        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)

        # Soft rounded card surface.
        p.fillPath(card_path, pal.surface)

        # Footer strip clipped cleanly to the card's rounded bottom corners.
        frect = QtCore.QRectF(self._footer_rect)
        if frect.height() > 0 and dirty.intersects(self._footer_rect):
            p.save()
            p.setClipPath(card_path)
            p.fillRect(frect, pal.footer_bg)
            p.restore()

            p.setPen(pal.border_pen)
            p.drawLine(QtCore.QPointF(card_rect.left() + 0.5, frect.top() + 0.5), QtCore.QPointF(card_rect.right() - 0.5, frect.top() + 0.5))
            self._paint_footer(p, frect, pal, fonts)

        # Thin vertical hairline between Summary and Matrix.
        if self._divider_x > 1 and frect.top() > card_rect.top() + 2:
            p.setPen(pal.border_pen)
            dx = float(self._divider_x) + 0.5
            p.drawLine(QtCore.QPointF(dx, card_rect.top() + 1.0), QtCore.QPointF(dx, frect.top()))

        # Outer card border hairline on top.
        p.setPen(pal.border_pen)
        p.setBrush(_NO_BRUSH)
        p.drawPath(card_path)
        p.end()

    def _paint_footer(self, p: QtGui.QPainter, rect: QtCore.QRectF, pal: _VisualPalette, fonts: _FontSet) -> None:
        pad_x = 9.0
        content = rect.adjusted(pad_x, 1.0, -pad_x, 0.0)
        if content.width() <= 0:
            return

        _src, kind, row, col = self._effective_target()
        p.setFont(fonts.footer)

        if kind == 'cell' and row is not None and col is not None:
            line = self._pair_summary_line(row, col)
            if line:
                p.setPen(pal.text)
                elided = fonts.fm_footer.elidedText(line, QtCore.Qt.TextElideMode.ElideRight, int(content.width()))
                p.drawText(content, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, elided)
                return
        elif kind == 'row' and row is not None:
            line = self._ratio_summary_line(row)
            if line:
                p.setPen(pal.text)
                elided = fonts.fm_footer.elidedText(line, QtCore.Qt.TextElideMode.ElideRight, int(content.width()))
                p.drawText(content, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, elided)
                return
        elif kind == 'col' and col is not None:
            line = self._ratio_summary_line(col)
            if line:
                p.setPen(pal.text)
                elided = fonts.fm_footer.elidedText(line, QtCore.Qt.TextElideMode.ElideRight, int(content.width()))
                p.drawText(content, QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, elided)
                return

        # Default quiet legend / mismatch note when nothing is hovered or focused.
        cy = content.center().y()
        x = content.left()
        right_lim = content.right()
        r_dot = 2.6 if self._pixels >= 11 else 2.2
        fm = fonts.fm_footer

        def draw_text_segment(text: str, color: QtGui.QColor) -> bool:
            nonlocal x
            avail = right_lim - x
            if avail <= 6:
                return False
            p.setPen(color)
            tw = fm.horizontalAdvance(text)
            if tw > avail:
                elided = fm.elidedText(text, QtCore.Qt.TextElideMode.ElideRight, int(avail))
                p.drawText(QtCore.QRectF(x, content.top(), avail, content.height()),
                           QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, elided)
                x = right_lim
                return False
            p.drawText(QtCore.QRectF(x, content.top(), tw + 2.0, content.height()),
                       QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, text)
            x += tw
            return True

        # Strict group marker + label.
        _draw_group_marker(p, x + r_dot, cy, r_dot, True, pal.strict_dot, pal.loose_ring_pen)
        x += r_dot * 2.0 + 4.5
        if not draw_text_segment('strict', pal.muted):
            return
        if not draw_text_segment('  ·  ', pal.faint):
            return

        # Loose group marker + label.
        if x + r_dot * 2.0 + 4.5 < right_lim:
            _draw_group_marker(p, x + r_dot, cy, r_dot, False, pal.strict_dot, pal.loose_ring_pen)
            x += r_dot * 2.0 + 4.5
            if not draw_text_segment('loose', pal.muted):
                return

        # Mismatch explanation or common-cycles note.
        if not draw_text_segment('  ·  ', pal.faint):
            return
        if self._has_mismatch:
            # Tiny corner-mark swatch matching mismatched matrix cells.
            sw = 6.5 if self._pixels >= 11 else 5.5
            if x + sw + 5.0 < right_lim:
                swatch = QtCore.QRectF(x, cy - sw / 2.0, sw, sw)
                p.setPen(QtGui.QPen(pal.border, 0.75))
                p.setBrush(pal.surface)
                p.drawRoundedRect(swatch, 1.5, 1.5)
                _draw_mismatch_corner(p, swatch, pal.warn, size=sw * 0.55)
                x += sw + 4.5
            long_note = 'selections differ · overlap ρ, mean covariance approximate'
            short_note = 'approximate, selections differ'
            note = long_note if fm.horizontalAdvance(long_note) <= (right_lim - x) else short_note
            draw_text_segment(note, pal.muted)
        else:
            long_note = 'common kept cycles · hover or click a cell'
            short_note = 'common kept cycles'
            note = long_note if fm.horizontalAdvance(long_note) <= (right_lim - x) else short_note
            draw_text_segment(note, pal.muted)


def focused_correlations(analysis, key):
    data = analysis.correlation_matrix()
    if key not in data['keys']:
        return 'Measured correlations unavailable for this function.'
    i = data['keys'].index(key)
    lines = ['Measured / empirical rho · kept-cycle overlap']
    for j, other in enumerate(data['keys']):
        if j == i:
            continue
        group = 'strict' if other in analysis.group_keys else 'loose'
        note = ' · mismatch; approximate mean covariance' if data['mismatch'][i,j] else ''
        lines.append(f'{other} ({group}): {number(data["rho"][i,j])} · n {data["n"][i]}/{data["n"][j]}, overlap {data["overlap"][i,j]}{note}')
    return '\n'.join(lines)


def unify_dialog(parent, analysis):
    preview = analysis.unify_preview()
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle('Unify selection · new reduction version')
    dialog.resize(820, 600)
    layout = QtWidgets.QVBoxLayout(dialog)
    label = QtWidgets.QLabel('Frozen legacy parent is preserved. A new version rejects the union within the strict group; loose selections are retained.')
    label.setWordWrap(True)
    layout.addWidget(label)
    text = QtWidgets.QPlainTextEdit()
    text.setReadOnly(True)
    fmt = lambda value: '—' if value is None else f'{value:.8g}'
    rho_fmt = lambda value: '—' if value is None else f'{value:+.6f}'
    lines = ['Before → after · measured means and 2SE']
    for key, before in preview['before']['ratios'].items():
        after = preview['after']['ratios'][key]
        lines.append(f'{key}: n {before["n"]} → {after["n"]}; mean {fmt(before["mean"])} → {fmt(after["mean"])}; 2SE {fmt(before["2SE"])} → {fmt(after["2SE"])}')
        lines.append('  Newly rejected row positions: '+str(preview['newly_rejected_rows'][key]))
    keys = preview['before']['rho_keys']
    lines.append('\nEmpirical rho · before → after')
    for i, key in enumerate(keys):
        for j in range(i+1,len(keys)):
            lines.append(f'{key} | {keys[j]}: {rho_fmt(preview["before"]["rho"][i][j])} → {rho_fmt(preview["after"]["rho"][i][j])}')
    text.setPlainText('\n'.join(lines))
    layout.addWidget(text)
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
    create = buttons.addButton('Create unified version', QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
    create.clicked.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog
