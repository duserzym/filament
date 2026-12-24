"""Staged acquisition controls: Apply, cancel-safe workers and cached undo.

Interaction follows UPbRPy 428b57f (costly changes need Apply).
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from weakref import WeakKeyDictionary

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims.analysis import Analysis
from rawtims.mapping import ratio_stats
from rawtims.readers.ionvantage_raw import raw_folder
from rawtims.reduction_params import (
    Baseline,
    BeamInterpolation,
    IntegrationRejection,
    as_acquired,
)
from rawtims.reprocess import reprocess
from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.studio.theme import THEMES, ThemeSpec, active_theme, theme_color
from rawtims_gui.studio.workers import FunctionWorker

_THEME_EVENTS = (
    QtCore.QEvent.Type.PaletteChange, QtCore.QEvent.Type.ApplicationPaletteChange,
    QtCore.QEvent.Type.StyleChange, QtCore.QEvent.Type.FontChange,
)
_RATIO_PARTS_RE = re.compile(r"^(\d+)[A-Za-z]*/(\d+)[A-Za-z]*$")
_ALIGN_L = QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
_ALIGN_R = QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
_ELIDE_R = QtCore.Qt.TextElideMode.ElideRight
_ON_OFF = {"True": "on", "False": "off"}
_VALUE_MAPS = {
    "route": {"workbook": "Workbook", "raw": "Raw"},
    "baseline.mode": {"as_acquired": "As acquired", "measured": "Measured", "offset": "Offset"},
    "apply_faraday_gains": {"True": "Acquired", "False": "Unity"},
    "beam_interpolation.enabled": _ON_OFF, "apply_baselines": _ON_OFF, "correct_dead_time": _ON_OFF,
}
_PARAM_SPECS = {
    "route": ("Route", ""), "daly_dead_time_ns": ("Daly dead time", "ns"),
    "multiplier_gain": ("Daly gain multiplier", ""), "correct_dead_time": ("Dead time correction", ""),
    "apply_faraday_gains": ("Faraday gain mode", ""), "apply_baselines": ("Apply baselines", ""),
    "faraday_gains": ("Faraday gains", ""), "faraday_resistors_ohm": ("Faraday resistors", "Ω"),
    "baseline.mode": ("Baseline mode", ""), "baseline.offsets": ("Baseline offsets", ""),
    "beam_interpolation.enabled": ("Beam interpolation", ""), "beam_interpolation.history_cycles": ("BI history", "cycles"),
    "integration_rejection.sigma": ("Rejection limit", "σ"), "integration_rejection.max_percent": ("Max rejected", "%"),
    "oxide_r18": ("U oxide 18O/16O", ""), "adc_zero": ("ADC zero", ""),
    "adc_volts_per_code": ("ADC scale", "V/code"), "electron_charge_c": ("Electron charge", "C"),
    "schema": ("Schema", ""), "version": ("Schema version", ""),
}
_PARAM_PREFIXES = (("faraday_gains.", "Faraday gain", ""), ("faraday_resistors_ohm.", "Faraday resistor", "Ω"), ("baseline.offsets.", "Baseline offset", ""))
_ROUTE_TIP = "Cached workbook values; parameter changes use a labelled approximation. Raw acquisitions require verified decoding."
_MULT_TIP = "Acquisition calibration multiplier; changes require the raw route. Faraday/Daly cross-calibration remains the verified per-cycle 206-beam measurement."
_FARADAY_NOTE = "Faraday/Daly gain mode: measured per cycle from the 206 beams. Only this mode is validated; Tau Time/Gain and HT Scaling are not decoded. The Daly multiplier is acquisition calibration."


def _current_theme(widget: QtWidgets.QWidget) -> ThemeSpec:
    app = QtWidgets.QApplication.instance()
    if app is not None and app.property("upbrpy.resolved_theme"):
        return active_theme(app)
    return THEMES["dark"] if widget.palette().color(QtGui.QPalette.ColorRole.Window).lightnessF() < 0.5 else THEMES["light"]


def _make_font(base: QtGui.QFont, pixels: int, weight=QtGui.QFont.Weight.Normal, *, tabular: bool = False) -> QtGui.QFont:
    font = QtGui.QFont(base)
    font.setPixelSize(pixels)
    font.setWeight(weight)
    if tabular and hasattr(QtGui.QFont, "Tag"):
        font.setFeature(QtGui.QFont.Tag("tnum"), 1)
    return font


def _fmt_sig(value: float | None, sig: int, *, signed: bool = False) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    if value == 0:
        return "0"
    sign = "−" if value < 0 else ("+" if signed else "")
    mant, exp_s = f"{abs(value):.{sig - 1}e}".split("e")
    exp = int(exp_s)
    if -4 <= exp < 9:
        text = f"{float(f'{mant}e{exp}'):.{max(0, sig - 1 - exp)}f}"
        if "." in text:
            text = text.rstrip("0").rstrip(".")
    else:
        text = f"{mant.rstrip('0').rstrip('.')}e{'−' if exp < 0 else ''}{abs(exp)}"
    return f"{sign}{text}"


def _fmt_mean_pair(old: float | None, new: float | None) -> tuple[str, str]:
    if old is None or new is None or not (math.isfinite(old) and math.isfinite(new)):
        return _fmt_sig(old, 7), _fmt_sig(new, 7)
    for sig in range(7, 15):
        a, b = _fmt_sig(old, sig), _fmt_sig(new, sig)
        if old == new or a != b:
            return a, b
    return _fmt_sig(old, 14), _fmt_sig(new, 14)


def _short_ratio_labels(ratios: list[dict]) -> list[str]:
    names = [str(r.get("ratio", "")) for r in ratios]
    stripped = [f"{m.group(1)}/{m.group(2)}" if (m := _RATIO_PARTS_RE.match(n.split(" ")[0])) else n for n in names]
    return stripped if len(set(stripped)) == len(names) else names


def _format_param_change(raw: str) -> tuple[str, str]:
    if ": " not in raw: return raw, ""
    key, rest = raw.split(": ", 1)
    label, unit = _PARAM_SPECS.get(key, (key, ""))
    if key not in _PARAM_SPECS:
        for prefix, title, punit in _PARAM_PREFIXES:
            if key.startswith(prefix): label, unit = f"{title} ({key[len(prefix):]})", punit; break
    if " → " not in rest: return label, rest
    vmap = _VALUE_MAPS.get(key)
    def atom(s: str) -> str:
        if s == "None": return "—"
        if vmap and s in vmap: return vmap[s]
        try: return _fmt_sig(float(s), 7)
        except ValueError: return s
    a, b = (atom(part.strip()) for part in rest.split(" → ", 1))
    if not unit: return label, f"{a} → {b}"
    sfx = unit if unit == "%" else f" {unit}"
    return (label, f"{a} → {b}{sfx}") if b != "—" else ((label, f"{a}{sfx} → {b}") if a != "—" else (label, f"{a} → {b}"))


def _ratio_full_text(ratio: dict) -> str:
    fmt = lambda k: "undefined" if ratio.get(k) is None else f"{ratio[k]:.9g}"
    return (f"{ratio['ratio']}\nMean {fmt('old_mean')} → {fmt('new_mean')}\n"
            f"Δ {fmt('delta_mean')} ({fmt('mean_ppm')} ppm)\n"
            f"% SE {fmt('old_se_pct')} → {fmt('new_se_pct')}\n"
            f"Δ {fmt('delta_se_pct')} percentage points ({fmt('se_relative_percent')}% relative)")


def _report_full_text(report: dict | None) -> str:
    if not report: return ""
    return "\n\n".join(["Change from previous parameters", *(report.get("parameters") or ()),
                        *(_ratio_full_text(r) for r in (report.get("ratios") or ()))])


def _painter(widget: QtWidgets.QWidget) -> QtGui.QPainter:
    p = QtGui.QPainter(widget)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
    return p


class _ThemedMixin:
    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in _THEME_EVENTS:
            if hasattr(self, "_on_theme_change"): self._on_theme_change()
            self.update()


class _CardFrame(_ThemedMixin, QtWidgets.QFrame):
    """Quiet rounded surface matching the app's card language in light and dark themes."""

    def __init__(self, *, quiet: bool = False, radius: float = 8.0, parent=None):
        super().__init__(parent); self._quiet, self._radius = quiet, radius
        self.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        theme, p = _current_theme(self), _painter(self)
        p.setBrush(theme_color(theme.input_bg if self._quiet else theme.surface))
        p.setPen(QtGui.QPen(theme_color(theme.input_border), 1.0))
        p.drawRoundedRect(QtCore.QRectF(0.5, 0.5, max(0.0, self.width() - 1.0), max(0.0, self.height() - 1.0)), self._radius, self._radius)
        p.end()


class _DisclosureToggle(_ThemedMixin, QtWidgets.QToolButton):
    """Chevron disclosure bar with 'Edit parameters' title and quiet 'staged' hint."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setText("Edit parameters (staged)"); self.setCheckable(True); self.setChecked(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed); self.setFixedHeight(28)

    def sizeHint(self) -> QtCore.QSize: return QtCore.QSize(160, 28)
    def minimumSizeHint(self) -> QtCore.QSize: return QtCore.QSize(0, 28)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        theme, p = _current_theme(self), _painter(self)
        rect = QtCore.QRectF(0.5, 0.5, max(0.0, self.width() - 1.0), max(0.0, self.height() - 1.0))
        hov = self.underMouse() and self.isEnabled()
        p.setBrush(theme_color(theme.row_hover if hov else theme.surface))
        p.setPen(QtGui.QPen(QtGui.QColor(theme.accent) if (self.hasFocus() or hov) else theme_color(theme.input_border), 1.0))
        p.drawRoundedRect(rect, 7.0, 7.0)
        cx, cy = 14.0, rect.center().y()
        pts = ((-3.0, -1.5), (0.0, 1.7), (3.0, -1.5)) if self.isChecked() else ((-1.5, -3.0), (1.7, 0.0), (-1.5, 3.0))
        p.setPen(QtGui.QPen(QtGui.QColor(theme.accent if self.isChecked() else theme.muted), 1.6,
                            QtCore.Qt.PenStyle.SolidLine, QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin))
        path = QtGui.QPainterPath()
        for i, (dx, dy) in enumerate(pts):
            pt = QtCore.QPointF(cx + dx, cy + dy); path.moveTo(pt) if i == 0 else path.lineTo(pt)
        p.drawPath(path)
        hf = _make_font(self.font(), 11); hw = QtGui.QFontMetrics(hf).horizontalAdvance("staged") + 10
        hr = QtCore.QRectF(rect.right() - hw - 7.0, cy - 9.0, float(hw), 18.0)
        p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(theme_color(theme.input_bg)); p.drawRoundedRect(hr, 5.0, 5.0)
        p.setFont(hf); p.setPen(QtGui.QColor(theme.muted)); p.drawText(hr, QtCore.Qt.AlignmentFlag.AlignCenter, "staged")
        tf = _make_font(self.font(), 12, QtGui.QFont.Weight.DemiBold); avail = max(0.0, hr.left() - 28.0)
        p.setFont(tf); p.setPen(QtGui.QColor(theme.text if self.isEnabled() else theme.faint))
        p.drawText(QtCore.QRectF(24.0, rect.top(), avail, rect.height()), _ALIGN_L,
                   QtGui.QFontMetrics(tf).elidedText("Edit parameters", _ELIDE_R, int(avail)))
        p.end()


class _InfoBadge(_ThemedMixin, QtWidgets.QWidget):
    """Subtle circular info mark carrying a full explanatory tooltip."""

    def __init__(self, tip: str, parent=None):
        super().__init__(parent)
        self.setToolTip(tip); self.setAccessibleName("More information"); self.setAccessibleDescription(tip)
        self.setFixedSize(16, 16); self.setCursor(QtCore.Qt.CursorShape.WhatsThisCursor)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        theme, p = _current_theme(self), _painter(self)
        p.setPen(QtGui.QPen(QtGui.QColor(theme.accent if self.underMouse() else theme.muted), 1.0))
        p.setBrush(theme_color(theme.accent_soft) if self.underMouse() else QtCore.Qt.BrushStyle.NoBrush)
        p.drawEllipse(QtCore.QRectF(1.5, 1.5, 13.0, 13.0))
        p.setFont(_make_font(self.font(), 11, QtGui.QFont.Weight.DemiBold))
        p.drawText(QtCore.QRectF(0.0, 0.0, 16.0, 16.0), QtCore.Qt.AlignmentFlag.AlignCenter, "i"); p.end()


class _DiffBody(_ThemedMixin, QtWidgets.QWidget):
    """QPainter body for readable parameter changes and compact aligned ratio table."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._params, self._ratios, self._scale, self._any_worse, self._hover, self._hits = [], [], 0.0, False, None, []
        self.setMouseTracking(True)
        sp = QtWidgets.QSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        sp.setHeightForWidth(True); self.setSizePolicy(sp)

    def set_data(self, report: dict | None) -> None:
        self._params, self._ratios, self._scale, self._any_worse, self._hover = [], [], 0.0, False, None
        if report:
            self._params = [(*_format_param_change(str(raw)), str(raw)) for raw in (report.get("parameters") or ())]
            raw_ratios = list(report.get("ratios") or ())
            for r, short in zip(raw_ratios, _short_ratio_labels(raw_ratios)):
                old_m, new_m = _fmt_mean_pair(r.get("old_mean"), r.get("new_mean"))
                pv, rv, dse = r.get("mean_ppm"), r.get("se_relative_percent"), r.get("delta_se_pct")
                pf = float(pv) if (pv is not None and math.isfinite(pv)) else None
                if pf is not None: self._scale = max(self._scale, abs(pf))
                rs = f"{_fmt_sig(rv, 2, signed=True)}%" if (rv is not None and math.isfinite(rv)) else "—"
                worse = dse is not None and math.isfinite(dse) and dse > 0
                self._any_worse |= worse
                self._ratios.append({
                    "short": short, "old_m": old_m, "new_m": new_m, "pair": f"{old_m} → {new_m}",
                    "ppm_v": pf, "ppm_s": _fmt_sig(pf, 4, signed=True),
                    "se_pair": f"%SE {_fmt_sig(r.get('old_se_pct'), 4)} → {_fmt_sig(r.get('new_se_pct'), 4)}",
                    "rel_s": f"▲ {rs}" if worse else rs, "worse": worse, "tip": _ratio_full_text(r),
                })
        self.updateGeometry(); self.update()

    def _fonts(self):
        b = self.font()
        return (_make_font(b, 11, QtGui.QFont.Weight.DemiBold), _make_font(b, 11, QtGui.QFont.Weight.Medium),
                _make_font(b, 11, tabular=True), _make_font(b, 11, QtGui.QFont.Weight.DemiBold, tabular=True))

    def _plan(self, width: int):
        f_lbl, f_hdr, f_num, f_nb = self._fonts()
        fm_l, fm_h, fm_n, fm_nb = (QtGui.QFontMetrics(f) for f in (f_lbl, f_hdr, f_num, f_nb))
        pad, usable, lh = 8.0, max(80.0, width - 16.0), max(16, fm_n.height() + 2)
        prows, y = [], 0.0
        if self._params:
            y = 4.0
            for lbl, val, tip in self._params:
                two = bool(val) and (fm_h.horizontalAdvance(lbl) + fm_nb.horizontalAdvance(val) + 10.0 > usable)
                h = (lh * 2 - 1) if two else (lh + 2); prows.append((y, h, lbl, val, two, tip)); y += h
            y += 4.0
        ty, mode, cols, hh, rh = y, "stack", {}, 0, 0
        if self._ratios:
            adv = lambda fm, vals, head: max([fm_h.horizontalAdvance(head)] + [fm.horizontalAdvance(v) for v in vals])
            r_w = adv(fm_l, [r["short"] for r in self._ratios], "Ratio") + 6.0
            b_w = adv(fm_n, [r["old_m"] for r in self._ratios], "Before") + 6.0
            a_w = adv(fm_n, [r["new_m"] for r in self._ratios], "After") + 6.0
            p_w = adv(fm_n, [r["pair"] for r in self._ratios], "Before → After") + 6.0
            ppm_w = max(44.0, adv(fm_nb, [r["ppm_s"] for r in self._ratios], "Δ ppm")) + 4.0
            if r_w + b_w + a_w + ppm_w + 18.0 <= usable:
                mode, ex = "wide", usable - (r_w + b_w + a_w + ppm_w)
                cr, cb, ca = r_w + ex * 0.15, b_w + ex * 0.30, a_w + ex * 0.30
                cols, rh = {"r": (pad, cr), "b": (pad + cr, cb), "a": (pad + cr + cb, ca), "ppm": (pad + cr + cb + ca, usable - cr - cb - ca)}, lh * 2 + 8
            elif r_w + p_w + ppm_w + 12.0 <= usable:
                mode, ex = "medium", usable - (r_w + p_w + ppm_w)
                cr, cm = r_w + ex * 0.20, p_w + ex * 0.55
                cols, rh = {"r": (pad, cr), "m": (pad + cr, cm), "ppm": (pad + cr + cm, usable - cr - cm)}, lh * 2 + 8
            else:
                bw = max(36.0, min(72.0, usable - r_w - ppm_w - 14.0))
                cols, rh = {"r": (pad, r_w), "bar": (pad + usable - ppm_w - bw - 6.0, bw), "ppm": (pad + usable - ppm_w, ppm_w)}, lh * 3 + 9
            hh = lh + 6; y = ty + hh + len(self._ratios) * rh + hh
        return pad, usable, lh, prows, ty, mode, cols, hh, rh, int(math.ceil(y))

    def hasHeightForWidth(self) -> bool: return True
    def heightForWidth(self, width: int) -> int: return self._plan(max(120, width))[-1]
    def sizeHint(self) -> QtCore.QSize: w = max(220, self.width()); return QtCore.QSize(w, self.heightForWidth(w))
    def minimumSizeHint(self) -> QtCore.QSize: return QtCore.QSize(0, self.heightForWidth(max(200, self.width())))
    def resizeEvent(self, event: QtGui.QResizeEvent) -> None: super().resizeEvent(event); self.updateGeometry()
    def _on_theme_change(self) -> None: self.updateGeometry()
    def _hit(self, pos: QtCore.QPointF): return next((item for item in self._hits if item[2].contains(pos)), None)
    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        h = self._hit(event.position()); nxt = (h[0], h[1]) if h else None
        if nxt != self._hover: self._hover = nxt; self.update()
    def leaveEvent(self, event: QtCore.QEvent) -> None:
        super().leaveEvent(event)
        if self._hover is not None: self._hover = None; self.update()

    def event(self, ev: QtCore.QEvent) -> bool:
        if ev.type() == QtCore.QEvent.Type.ToolTip and isinstance(ev, QtGui.QHelpEvent):
            h = self._hit(QtCore.QPointF(ev.pos()))
            QtWidgets.QToolTip.showText(ev.globalPos(), h[3], self, h[2].toAlignedRect()) if h else (QtWidgets.QToolTip.hideText(), ev.ignore())
            return True
        return super().event(ev)

    def _draw_bar(self, p: QtGui.QPainter, rect: QtCore.QRectF, ppm: float | None, theme: ThemeSpec, pos_c, neg_c) -> None:
        cx, cy, half = rect.center().x(), rect.center().y(), max(2.0, rect.width() / 2.0 - 1.0)
        p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(theme_color(theme.input_border))
        p.drawRoundedRect(QtCore.QRectF(rect.left(), cy - 1.75, rect.width(), 3.5), 1.75, 1.75)
        if ppm is not None and self._scale > 0 and ppm != 0:
            fw = max(2.0, min(1.0, abs(ppm) / self._scale) * half)
            p.setBrush(pos_c if ppm > 0 else neg_c)
            p.drawRoundedRect(QtCore.QRectF(cx if ppm > 0 else cx - fw, cy - 2.0, fw, 4.0), 1.5, 1.5)
        tick = QtGui.QColor(theme.muted); tick.setAlphaF(0.55)
        p.setPen(QtGui.QPen(tick, 1.0)); p.drawLine(QtCore.QPointF(cx, cy - 4.0), QtCore.QPointF(cx, cy + 4.0))

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        pad, usable, lh, prows, ty, mode, cols, hh_i, rh_i, _ = self._plan(self.width())
        theme, p = _current_theme(self), _painter(self)
        f_lbl, f_hdr, f_num, f_nb = self._fonts()
        fm_h, fm_n = QtGui.QFontMetrics(f_hdr), QtGui.QFontMetrics(f_num)
        c_txt, c_mut, c_fnt = QtGui.QColor(theme.text), QtGui.QColor(theme.muted), QtGui.QColor(theme.faint)
        c_wrn, c_pos, c_neg = QtGui.QColor(theme.warn), QtGui.QColor(plot_palette(theme).expectedNormal), QtGui.QColor(theme.danger)
        c_brd, c_hov, c_hdr = theme_color(theme.input_border), theme_color(theme.row_hover), theme_color(theme.input_bg)
        pen_ln, w, flh = QtGui.QPen(c_brd, 1.0), float(self.width()), float(lh)
        self._hits = []
        def draw(x, y, cw, ch, align, text, font, col, elide_fm=None):
            p.setFont(font); p.setPen(col)
            shown = elide_fm.elidedText(text, _ELIDE_R, max(12, int(cw))) if elide_fm else text
            p.drawText(QtCore.QRectF(x, y, max(0.0, cw), ch), align, shown)
        for idx, (ry, rh, lbl, val, two, tip) in enumerate(prows):
            rect = QtCore.QRectF(1.0, ry, max(0.0, w - 2.0), float(rh)); self._hits.append(("param", idx, rect, tip))
            if self._hover == ("param", idx):
                p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(c_hov); p.drawRoundedRect(rect.adjusted(2.0, 0.5, -2.0, -0.5), 4.0, 4.0)
            if two:
                draw(pad, ry, usable, flh, _ALIGN_L, lbl, f_hdr, c_mut, fm_h)
                draw(pad, ry + flh - 1.0, usable, flh, _ALIGN_R, val, f_nb, c_txt, fm_n)
            else:
                draw(pad, ry, usable, float(rh), _ALIGN_L, lbl, f_hdr, c_mut)
                if val: draw(pad, ry, usable, float(rh), _ALIGN_R, val, f_nb, c_txt)
        if self._ratios:
            hh, rh = float(hh_i), float(rh_i)
            p.fillRect(QtCore.QRectF(1.0, ty, max(0.0, w - 2.0), hh), c_hdr); p.setPen(pen_ln)
            p.drawLine(QtCore.QPointF(1.0, ty + 0.5), QtCore.QPointF(w - 1.0, ty + 0.5))
            p.drawLine(QtCore.QPointF(1.0, ty + hh - 0.5), QtCore.QPointF(w - 1.0, ty + hh - 0.5))
            headers = (
                ((cols["r"], _ALIGN_L, "Ratio"), (cols["b"], _ALIGN_R, "Before"), (cols["a"], _ALIGN_R, "After"), (cols["ppm"], _ALIGN_R, "Δ ppm")) if mode == "wide" else
                ((cols["r"], _ALIGN_L, "Ratio"), (cols["m"], _ALIGN_R, "Before → After"), (cols["ppm"], _ALIGN_R, "Δ ppm")) if mode == "medium" else
                (((pad, usable - cols["ppm"][1] - 4.0), _ALIGN_L, "Ratio · Before → After"), (cols["ppm"], _ALIGN_R, "Δ ppm"))
            )
            for (cx, cw), al, text in headers: draw(cx, ty, cw, hh, al, text, f_hdr, c_mut)
            y = ty + hh
            for idx, r in enumerate(self._ratios):
                urect = QtCore.QRectF(1.0, y, max(0.0, w - 2.0), rh); self._hits.append(("ratio", idx, urect, r["tip"]))
                if self._hover == ("ratio", idx):
                    p.setPen(QtCore.Qt.PenStyle.NoPen); p.setBrush(c_hov); p.drawRoundedRect(urect.adjusted(2.0, 1.0, -2.0, -1.0), 4.0, 4.0)
                if idx > 0: p.setPen(pen_ln); p.drawLine(QtCore.QPointF(pad, y + 0.5), QtCore.QPointF(w - pad, y + 0.5))
                top_y = y + 3.5
                draw(cols["r"][0], top_y, cols["r"][1], flh, _ALIGN_L, r["short"], f_lbl, c_txt)
                draw(cols["ppm"][0], top_y, cols["ppm"][1], flh, _ALIGN_R, r["ppm_s"], f_nb, c_fnt if r["ppm_v"] is None else c_txt)
                if mode in ("wide", "medium"):
                    if mode == "wide":
                        draw(cols["b"][0], top_y, cols["b"][1], flh, _ALIGN_R, r["old_m"], f_num, c_fnt if r["old_m"] == "—" else c_mut)
                        draw(cols["a"][0], top_y, cols["a"][1], flh, _ALIGN_R, r["new_m"], f_num, c_fnt if r["new_m"] == "—" else c_txt)
                    else:
                        draw(cols["m"][0], top_y, cols["m"][1], flh, _ALIGN_R, r["pair"], f_num, c_txt)
                    se_y, span = top_y + flh + 1.0, cols["ppm"][0] - pad - 8.0
                    self._draw_bar(p, QtCore.QRectF(cols["ppm"][0], se_y, cols["ppm"][1], flh), r["ppm_v"], theme, c_pos, c_neg)
                else:
                    self._draw_bar(p, QtCore.QRectF(cols["bar"][0], top_y, cols["bar"][1], flh), r["ppm_v"], theme, c_pos, c_neg)
                    draw(pad, top_y + flh + 0.5, usable, flh, _ALIGN_R, r["pair"], f_num, c_txt, fm_n)
                    se_y, span = top_y + flh * 2 + 1.0, usable
                rel_w = fm_n.horizontalAdvance(r["rel_s"]) + 4.0
                draw(pad, se_y, span - rel_w - 4.0, flh, _ALIGN_L, r["se_pair"], f_num, c_mut, fm_n)
                draw(pad + span - rel_w, se_y, rel_w, flh, _ALIGN_R, r["rel_s"], f_num, c_wrn if r["worse"] else c_mut)
                y += rh
            clip = QtGui.QPainterPath(); clip.addRoundedRect(QtCore.QRectF(1.0, y - 9.0, max(0.0, w - 2.0), hh + 8.0), 7.5, 7.5)
            p.save(); p.setClipPath(clip); p.fillRect(QtCore.QRectF(1.0, y, max(0.0, w - 2.0), hh - 1.0), c_hdr); p.restore()
            p.setPen(pen_ln); p.drawLine(QtCore.QPointF(1.0, y + 0.5), QtCore.QPointF(w - 1.0, y + 0.5))
            parts = [f"Bars ±{_fmt_sig(self._scale, 4)} ppm" if self._scale > 0 else "No mean shift", *(("▲ wider %SE",) if self._any_worse else ())]
            draw(pad, y, usable, hh, _ALIGN_L, " · ".join(parts), f_num, c_mut, fm_n)
        p.end()


class _ReductionReport(_CardFrame):
    """Structured 'What changed' card whose text() keeps exact full precision."""

    def __init__(self, parent=None):
        super().__init__(quiet=False, radius=9.0, parent=parent)
        self.setObjectName("ReductionDiff"); self._plain_text = ""
        self._copy_timer = QtCore.QTimer(self); self._copy_timer.setSingleShot(True)
        self._copy_timer.timeout.connect(lambda: self.copy_button.setText("Copy"))
        layout = QtWidgets.QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0); layout.setSpacing(0)
        hdr = QtWidgets.QWidget(self)
        hl = QtWidgets.QHBoxLayout(hdr); hl.setContentsMargins(9, 5, 7, 5); hl.setSpacing(6)
        heading = QtWidgets.QLabel("What changed"); heading.setFont(_make_font(self.font(), 12, QtGui.QFont.Weight.DemiBold))
        hl.addWidget(heading, 1)
        self.copy_button = QtWidgets.QToolButton()
        self.copy_button.setText("Copy"); self.copy_button.setProperty("chipToggle", True)
        self.copy_button.setFont(_make_font(self.font(), 11, QtGui.QFont.Weight.Medium))
        self.copy_button.setStyleSheet("QToolButton { font-size: 11px; padding: 0 7px; }")
        self.copy_button.setToolTip("Copy full-precision change report to clipboard")
        self.copy_button.setFixedHeight(21); self.copy_button.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.copy_button.clicked.connect(self._copy_text)
        hl.addWidget(self.copy_button); layout.addWidget(hdr)
        div = QtWidgets.QFrame(); div.setFixedHeight(1); div.setObjectName("ControlBarDivider"); layout.addWidget(div)
        self.body = _DiffBody(self); layout.addWidget(self.body); self.hide()

    def text(self) -> str: return self._plain_text
    def setText(self, text: str) -> None: self._plain_text = str(text); self.setVisible(bool(self._plain_text))
    def set_report(self, report: dict | None) -> None:
        self._plain_text = _report_full_text(report); self.body.set_data(report)
        self._copy_timer.stop(); self.copy_button.setText("Copy"); self.setVisible(bool(report))
    def _copy_text(self) -> None:
        if self._plain_text:
            QtWidgets.QApplication.clipboard().setText(self._plain_text)
            self.copy_button.setText("Copied"); self._copy_timer.start(1400)


def note(text):
    label = QtWidgets.QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def number(value):
    return "" if value is None else f"{value:.12g}"


def _flatten(data, prefix=""):
    result = {}
    for key, value in data.items():
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            result.update(_flatten(value, name))
        else:
            result[name] = value
    return result


def reduction_diff(analysis, run, params):
    """JSON-safe change report for every mapped/exported ratio, retaining cycle masks."""
    old = _flatten(analysis.run.reduction_parameters.to_dict())
    new = _flatten(params.to_dict())
    changes = [f"{key}: {old.get(key)} → {new.get(key)}" for key in sorted(old.keys() | new.keys())
               if old.get(key) != new.get(key)]
    after = Analysis(run, analysis.settings)
    after._copy_selection_from(analysis)
    after.mapping = analysis.mapping
    ratios = []
    if analysis.mapping:
        for ratio, mapped in analysis.mapping.ratios.items():
            b, a = ratio_stats(analysis, mapped), ratio_stats(after, mapped)
            def finite(v):
                return v if math.isfinite(v) else None
            ratios.append({"ratio": ratio, "old_mean": finite(b.mean), "new_mean": finite(a.mean),
                           "delta_mean": finite(a.mean-b.mean),
                           "mean_ppm": finite((a.mean/b.mean-1)*1e6) if b.mean else None,
                           "old_se_pct": finite(b.se_pct), "new_se_pct": finite(a.se_pct),
                           "delta_se_pct": finite(a.se_pct-b.se_pct),
                           "se_relative_percent": finite((a.se_pct/b.se_pct-1)*100) if b.se_pct else None})
    return {"parameters": changes, "ratios": ratios}


class ReductionPanel(QtWidgets.QWidget):
    applyRequested = QtCore.Signal()
    cancelRequested = QtCore.Signal()
    resetRequested = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setMinimumWidth(0)
        self.analysis = None
        self._identity = None
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 4)
        outer.setSpacing(7)

        # 1. Quiet status strip with reserved progress slot (no layout jump on Apply).
        self._status_strip = _CardFrame(quiet=True, radius=8.0)
        sl = QtWidgets.QVBoxLayout(self._status_strip)
        sl.setContentsMargins(9, 7, 9, 6)
        sl.setSpacing(4)
        self.status = note("Open a run to stage reduction parameters.")
        self.status.setFont(_make_font(self.font(), 11)); sl.addWidget(self.status)
        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 0); self.progress.setTextVisible(False); self.progress.setFixedHeight(4)
        sp = self.progress.sizePolicy(); sp.setRetainSizeWhenHidden(True); self.progress.setSizePolicy(sp)
        self.progress.hide(); sl.addWidget(self.progress)
        outer.addWidget(self._status_strip)

        self.form_toggle = _DisclosureToggle(); outer.addWidget(self.form_toggle)
        self.form_body = _CardFrame(quiet=False, radius=8.0)
        self.form = QtWidgets.QFormLayout(self.form_body)
        self.form.setContentsMargins(9, 7, 9, 9); self.form.setHorizontalSpacing(8); self.form.setVerticalSpacing(5)
        self.form.setLabelAlignment(_ALIGN_L)
        self.form.setFieldGrowthPolicy(QtWidgets.QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setRowWrapPolicy(QtWidgets.QFormLayout.RowWrapPolicy.DontWrapRows)
        self.fields = {}

        self._add_group("Route", first=True, tip=_ROUTE_TIP)
        self.route = self._combo((("Workbook (cached/approx.)", "workbook"), ("Raw acquisitions", "raw")), _ROUTE_TIP)
        self.form.addRow(self.route)
        self.raw_notice = note("Checking raw route…"); self.raw_notice.setObjectName("SecondaryText")
        self.form.addRow(self.raw_notice)

        self._add_group("Daly")
        self.dead_time = self.add_number("Dead time", "daly_dead_time_ns", unit="ns")
        self.multiplier_gain = self.add_number("Gain multiplier", "multiplier_gain", tip=_MULT_TIP)
        self.multiplier_gain.setToolTip(_MULT_TIP)

        self._add_group("Faraday", tip=_FARADAY_NOTE)
        self.gains = QtWidgets.QLineEdit()
        self.gains.setToolTip("Collector=value, separated by commas; every acquired collector must remain present")
        self.form.addRow(self._label("Gains"), self.gains)
        self.gain_mode = self._combo((("Acquired gains", True), ("Unity gains", False)))
        self.form.addRow(self._label("Gain mode"), self.gain_mode)

        self._add_group("Baseline")
        self.baseline_mode = self._combo([(m.replace("_", " "), m) for m in ("as_acquired", "measured", "offset")])
        self.form.addRow(self._label("Mode"), self.baseline_mode)
        self.offsets = QtWidgets.QLineEdit(); self.offsets.setPlaceholderText("Collector=offset, …")
        self.offsets.setToolTip("Additional offsets: Pb cps, U V. Mode must be offset.")
        self.form.addRow(self._label("Offsets"), self.offsets)

        self._add_group("Beam and rejection")
        self.bi = QtWidgets.QCheckBox("Beam interpolation"); self.bi.setFont(_make_font(self.font(), 11))
        self.form.addRow(self.bi)
        self.history = self.add_number("BI history", "history_cycles", unit="cycles")
        self.history.setToolTip("2–3 cycles (acquired precycle limit)")
        self.sigma = self.add_number("Acquisition", "sigma", unit="σ")
        self.max_percent = self.add_number("Max rejected", "max_percent", unit="%")

        self._add_group("Oxide")
        self.r18 = self.add_number("U 18O/16O", "oxide_r18"); self.r18.setToolTip("U oxide 18O/16O (U runs only)")

        self.form_toggle.toggled.connect(self.form_body.setVisible); outer.addWidget(self.form_body)

        row = QtWidgets.QHBoxLayout(); row.setSpacing(5)
        self.apply_button = QtWidgets.QPushButton("Apply"); self.apply_button.setProperty("accent", True)
        self.cancel_button = QtWidgets.QPushButton("Cancel")
        self.reset_button = QtWidgets.QPushButton("Reset")
        self.reset_button.setToolTip("Stage the original acquisition parameters; Apply to re-reduce (undoable)")
        for button, stretch in ((self.apply_button, 11), (self.cancel_button, 12), (self.reset_button, 10)):
            button.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed); row.addWidget(button, stretch)
        outer.addLayout(row)

        self._busy = False; self.diff = _ReductionReport(); outer.addWidget(self.diff)
        footnote = note("Fractionation and spike calibration: set in the age app. This app exports non-fractionation-corrected ratios; spike identity and weight in Export are hand-off metadata.")
        footnote.setObjectName("SecondaryText"); outer.addWidget(footnote); outer.addStretch()

        self.apply_button.clicked.connect(self.applyRequested)
        self.cancel_button.clicked.connect(self.cancelRequested)
        self.reset_button.clicked.connect(self.resetRequested)
        self._apply_theme(); self.set_busy(False)

    def _combo(self, items, tip: str | None = None) -> QtWidgets.QComboBox:
        combo = QtWidgets.QComboBox()
        for label, data in items: combo.addItem(label, data)
        combo.setMinimumWidth(64); combo.setMinimumContentsLength(6)
        combo.setSizeAdjustPolicy(QtWidgets.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Fixed)
        if tip: combo.setToolTip(tip)
        else: combo.setToolTip(combo.currentText()); combo.currentTextChanged.connect(combo.setToolTip)
        return combo

    def _label(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text); lbl.setFont(_make_font(self.font(), 11)); lbl.setObjectName("SecondaryText")
        return lbl

    def _add_group(self, title: str, *, first: bool = False, tip: str | None = None) -> None:
        box = QtWidgets.QWidget(self.form_body)
        vl = QtWidgets.QVBoxLayout(box); vl.setContentsMargins(0, 0 if first else 4, 0, 1); vl.setSpacing(4)
        if not first:
            line = QtWidgets.QFrame(); line.setFixedHeight(1); line.setObjectName("ControlBarDivider"); vl.addWidget(line)
        hl = QtWidgets.QHBoxLayout(); hl.setContentsMargins(0, 0, 0, 0); hl.setSpacing(4)
        hdr = QtWidgets.QLabel(title); hdr.setFont(_make_font(self.font(), 11, QtGui.QFont.Weight.DemiBold))
        hl.addWidget(hdr)
        if tip: hl.addWidget(_InfoBadge(tip, box))
        hl.addStretch(1); vl.addLayout(hl)
        self.form.addRow(box)

    def _wrap_field(self, widget: QtWidgets.QWidget, *, unit: str = "", tip: str | None = None) -> QtWidgets.QWidget:
        if not unit and not tip:
            return widget
        wrap = QtWidgets.QWidget(self.form_body)
        hl = QtWidgets.QHBoxLayout(wrap); hl.setContentsMargins(0, 0, 0, 0); hl.setSpacing(4)
        hl.addWidget(widget, 1)
        if unit:
            u = QtWidgets.QLabel(unit); u.setFont(_make_font(self.font(), 11)); u.setObjectName("SecondaryText")
            u.setMinimumWidth(16); hl.addWidget(u)
        if tip: hl.addWidget(_InfoBadge(tip, wrap))
        return wrap

    def _apply_theme(self) -> None:
        theme = _current_theme(self)
        form_css = ("QLineEdit { padding: 3px 7px; font-size: 11px; }"
                    "QComboBox { padding: 3px 22px 3px 7px; font-size: 11px; min-height: 18px; }")
        if self.form_body.styleSheet() != form_css: self.form_body.setStyleSheet(form_css)
        btn_css = "QPushButton { padding: 5px 7px; min-width: 0; font-size: 12px; }"
        apply_css = f"{btn_css} QPushButton:disabled {{ background: {theme.surface_soft}; color: {theme.faint}; border-color: {theme.input_border}; }}"
        if self.apply_button.styleSheet() != apply_css: self.apply_button.setStyleSheet(apply_css)
        for btn in (self.cancel_button, self.reset_button):
            if btn.styleSheet() != btn_css: btn.setStyleSheet(btn_css)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in _THEME_EVENTS: self._apply_theme()

    def add_number(self, label, key, unit="", tip=None):
        edit = QtWidgets.QLineEdit()
        edit.setMinimumWidth(40); edit.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight)
        edit.setFont(_make_font(self.font(), 11, tabular=True))
        self.fields[key] = edit
        self.form.addRow(self._label(label), self._wrap_field(edit, unit=unit, tip=tip))
        return edit

    @staticmethod
    def parse_map(text):
        result = {}
        if text.strip():
            for entry in text.split(','):
                key, value = entry.strip().split('=')
                if key.strip() in result:
                    raise ValueError(f"Duplicate collector {key.strip()}")
                result[key.strip()] = float(value)
        return result

    def stage(self, params):
        self.route.setCurrentIndex(self.route.findData(params.route))
        self.dead_time.setText(number(params.daly_dead_time_ns))
        self.multiplier_gain.setText(number(params.multiplier_gain))
        self.gains.setText(', '.join(f'{k}={number(v)}' for k, v in params.faraday_gains.items()))
        self.gain_mode.setCurrentIndex(self.gain_mode.findData(params.apply_faraday_gains))
        self.baseline_mode.setCurrentIndex(self.baseline_mode.findData(params.baseline.mode))
        self.offsets.setText(', '.join(f'{k}={number(v)}' for k, v in params.baseline.offsets.items()))
        self.bi.setChecked(params.beam_interpolation.enabled)
        self.history.setText(str(params.beam_interpolation.history_cycles))
        self.sigma.setText(number(params.integration_rejection.sigma))
        self.max_percent.setText(number(params.integration_rejection.max_percent))
        self.r18.setText(number(params.oxide_r18))
        self.r18.setEnabled(self.analysis is not None and self.analysis.run.element == 'U')

    def parameters(self):
        current = self.analysis.run.reduction_parameters
        return replace(current, route=self.route.currentData(),
                       daly_dead_time_ns=float(self.dead_time.text()) if self.dead_time.text().strip() else None,
                       multiplier_gain=float(self.multiplier_gain.text()),
                       faraday_gains=self.parse_map(self.gains.text()), apply_faraday_gains=self.gain_mode.currentData(),
                       baseline=Baseline(self.baseline_mode.currentData(), self.parse_map(self.offsets.text())),
                       beam_interpolation=BeamInterpolation(self.bi.isChecked(), int(self.history.text())),
                       integration_rejection=IntegrationRejection(float(self.sigma.text()), float(self.max_percent.text())),
                       oxide_r18=float(self.r18.text()) if self.r18.text().strip() else None)

    def update_panel(self, analysis, support):
        self.analysis = analysis
        identity = (analysis, id(analysis.run)) if analysis else None
        if identity != self._identity:
            self._identity = identity
            if analysis:
                self.stage(analysis.run.reduction_parameters)
                self.form_toggle.setChecked(not any(op["op"] == "set_reduction_parameters" for op in analysis._history_view()))
                self.status.setText("Changes are staged. Apply re-reduces this run; Undo restores the cached previous result.")
            self.show_diff(analysis)
        self.form_body.setEnabled(analysis is not None and not self._busy)
        self.apply_button.setEnabled(analysis is not None and not self._busy)
        self.reset_button.setEnabled(analysis is not None and not self._busy)
        allowed, reason = support
        self.route.model().item(1).setEnabled(allowed)
        self.raw_notice.setText(reason)
        self.route.setItemData(1, reason, QtCore.Qt.ItemDataRole.ToolTipRole)

    def set_busy(self, busy):
        self._busy = busy
        self.progress.setVisible(busy)
        self.form_body.setEnabled(not busy and self.analysis is not None)
        self.apply_button.setEnabled(not busy and self.analysis is not None)
        self.reset_button.setEnabled(not busy and self.analysis is not None)
        self.cancel_button.setText("Cancel" if busy else "Discard")
        self.cancel_button.setToolTip("Cancel calculation" if busy else "Discard staged edits")

    def show_diff(self, analysis):
        ops = [op for op in analysis._history_view() if op['op'] == 'set_reduction_parameters'] if analysis else []
        report = ops[-1].get('diff') if ops else None
        self.diff.set_report(report)


class ReductionController(QtCore.QObject):
    """Workers only produce new Runs; the GUI commits after checking its generation."""
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.support = WeakKeyDictionary()
        self.checking = set()
        self.token = None
        self.last_seconds = None

    def refresh(self):
        a = self.window.analysis
        if a and a not in self.support and a not in self.checking:
            if raw_folder(Path(a.run.raw.path)) is None:
                self.support[a] = (False, "Raw unavailable: no acquisition folder. Workbook route is used.")
            else:
                self.checking.add(a)
                source = a.run
                def probe():
                    try:
                        reprocess(source, replace(as_acquired(source), route='raw'))
                        return True, "Decoded and verified raw/workbook row correspondence."
                    except (ValueError, OSError) as error:
                        return False, f"Raw unavailable: {error}. Workbook route is used."
                self.start_worker(probe, lambda result: self.probed(a, result), lambda message: self.probed(a, (False, message)))
        support = self.support.get(a, (False, "Checking raw acquisition method…")) if a is not None else (False, "Open a run to inspect its acquisition method.")
        self.window.reduction_panel.update_panel(a, support)
        self.window.run_info_panel.update_run(a, support[1])

    def probed(self, analysis, result):
        self.checking.discard(analysis)
        self.support[analysis] = result
        self.refresh()

    def start_worker(self, function, success, failure):
        worker = FunctionWorker(function)
        worker.signals.succeeded.connect(success)
        worker.signals.failed.connect(lambda message, trace: failure(message))
        worker.signals.finished.connect(lambda: self.window._workers.discard(worker))
        self.window._workers.add(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    def apply(self, *, synchronous=False):
        a = self.window.analysis
        if a is None or self.token is not None:
            return
        panel = self.window.reduction_panel
        try:
            params = panel.parameters()
            if params.route == 'raw' and not self.support.get(a, (False, ''))[0]:
                raise ValueError(panel.raw_notice.text())
        except (ValueError, TypeError) as error:
            panel.status.setText(str(error))
            return
        if params == a.run.reduction_parameters:
            panel.status.setText("No parameter changes to apply.")
            return
        token = object()
        self.token = token
        source, history = a.run, a.history
        workspace = self.window.workspace
        panel.set_busy(True)
        panel.status.setText("Re-reducing… Cancel leaves the current result in place.")
        def calculate():
            start = perf_counter()
            run = reprocess(source, params)
            return run, perf_counter()-start
        def succeeded(result):
            if self.token is not token:
                return
            self.token = None
            panel.set_busy(False)
            if self.window.workspace is not workspace or a.run is not source or a.history != history:
                panel.status.setText("Run changed during calculation; result discarded. Apply again.")
                return
            run, self.last_seconds = result
            try:
                diff = reduction_diff(a, run, params)
                a.set_reduction_parameters(params, prepared_run=run, diff=diff)
            except (ValueError, OSError) as error:
                from rawtims_gui.selection_help import selection_refusal, show_selection_blocked
                if selection_refusal(error):
                    show_selection_blocked(self.window, error)
                panel.status.setText(f"Reduction failed: {error}")
                return
            self.window._after_edit(rebuild=True)
            panel.status.setText(f"Applied in {self.last_seconds*1000:.1f} ms. Undo restores the previous parameters and result.")
        def failed(message):
            if self.token is token:
                self.token = None
                panel.set_busy(False)
                panel.status.setText(f"Reduction failed: {message}")
        if synchronous:
            try:
                result = calculate()
            except (ValueError, OSError) as error:
                failed(str(error))
            else:
                succeeded(result)
        else:
            self.start_worker(calculate, succeeded, failed)

    def cancel(self):
        self.token = None
        panel = self.window.reduction_panel
        panel.set_busy(False)
        if self.window.analysis:
            panel.stage(self.window.analysis.run.reduction_parameters)
        panel.status.setText("Staged changes discarded; current result retained.")

    def reset(self):
        if self.window.analysis:
            self.window.reduction_panel.form_toggle.setChecked(True)
            self.window.reduction_panel.stage(as_acquired(self.window.analysis.run))
            self.window.reduction_panel.status.setText("As-acquired parameters staged. Apply to re-reduce; Undo remains available.")
