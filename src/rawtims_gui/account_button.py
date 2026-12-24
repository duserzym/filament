"""Shared header account button for desktop apps that sign in to UPbDB."""
from __future__ import annotations

import math

from PySide6 import QtCore, QtGui, QtWidgets

_HEIGHT = 28
_COMPACT_SIZE = 26
_TEXT_PX = 13
_COMPACT_TEXT_PX_TWO = 10
_COMPACT_TEXT_PX_ONE = 11
_MAX_TEXT_WIDTH = 170

_PAD_LEFT = 10
_PAD_RIGHT = 12
_DOT_DIAMETER = 8.0
_COMPACT_DOT_DIAMETER = 7.0
_COMPACT_DOT_GAP = 1.4
_OFFLINE_STROKE = 1.8
_PERSON_STROKE = 1.6
_PERSON_WIDTH = 12.0
_DOT_TEXT_GAP = 7
_DOT_ICON_GAP = 6
_ICON_TEXT_GAP = 6

_SIGNED_OUT_STATES = frozenset({"signed_out", "expired"})
_NAMED_STATES = frozenset({"checking", "signed_in", "offline"})

# Theme-aware status and fallback colours (contrast >= 3:1 for dots, >= 4.5:1 for text).
_LIGHT_GREEN = "#1d8a5b"
_LIGHT_AMBER = "#a96800"
_LIGHT_GREY = "#6c7788"
_LIGHT_ACCENT = "#2f6fde"
_LIGHT_TEXT = "#17202e"

_DARK_GREEN = "#56d364"
_DARK_AMBER = "#e3b341"
_DARK_GREY = "#8b97ab"
_DARK_ACCENT = "#7aa7ff"
_DARK_TEXT = "#e7ecf4"


def _channel_luminance(value: float) -> float:
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def _relative_luminance(color: QtGui.QColor) -> float:
    return (
        0.2126 * _channel_luminance(color.redF())
        + 0.7152 * _channel_luminance(color.greenF())
        + 0.0722 * _channel_luminance(color.blueF())
    )


def _contrast_ratio(first: QtGui.QColor, second: QtGui.QColor) -> float:
    lum_a = _relative_luminance(first)
    lum_b = _relative_luminance(second)
    lighter, darker = (lum_a, lum_b) if lum_a >= lum_b else (lum_b, lum_a)
    return (lighter + 0.05) / (darker + 0.05)


def _with_alpha(color: QtGui.QColor, alpha: float) -> QtGui.QColor:
    result = QtGui.QColor(color)
    result.setAlphaF(max(0.0, min(1.0, alpha)))
    return result


def _initials(name: str) -> str:
    """Return up to two uppercase initials from a display name."""
    letters: list[str] = []
    for word in name.split():
        for char in word:
            if char.isalnum():
                letters.append(char.upper())
                break
        if len(letters) == 2:
            break
    return "".join(letters)


class AccountButton(QtWidgets.QToolButton):
    """Quiet, rounded account button that follows the live application palette."""

    STATES: tuple[str, ...] = (
        "signed_out",
        "checking",
        "signed_in",
        "offline",
        "expired",
    )

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._state: str = "signed_out"
        self._name: str = ""
        self._server: str = ""
        self._compact: bool = False
        self._hovered: bool = False

        self.setObjectName("AccountButton")
        self.setAutoRaise(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(
            QtWidgets.QSizePolicy.Policy.Fixed,
            QtWidgets.QSizePolicy.Policy.Fixed,
        )
        self._sync_metadata()

    @property
    def state(self) -> str:
        """Return the current sign-in state name."""
        return self._state

    def set_account(self, state: str, *, name: str = "", server: str = "") -> None:
        """Update the account state, display name and server label."""
        if state not in self.STATES:
            raise ValueError(f"Unknown account state: {state!r}")
        self._state = state
        self._name = " ".join((name or "").split())
        self._server = (server or "").strip()
        self._sync_metadata()
        self.updateGeometry()
        self.update()

    def set_compact(self, compact: bool) -> None:
        """Switch between the full pill button and the 26 px round compact form."""
        compact_bool = bool(compact)
        if compact_bool == self._compact:
            return
        self._compact = compact_bool
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QtCore.QSize:
        """Compute the preferred size directly so external QSS cannot alter it."""
        if self._compact:
            return QtCore.QSize(_COMPACT_SIZE, _COMPACT_SIZE)
        metrics = self._label_metrics()
        height = max(_HEIGHT, math.ceil(metrics.height()) + 8)
        text_width = min(math.ceil(metrics.horizontalAdvance(self._button_label())), _MAX_TEXT_WIDTH)
        if self._state in _SIGNED_OUT_STATES:
            content_width = (
                _DOT_DIAMETER
                + _DOT_ICON_GAP
                + _PERSON_WIDTH
                + _ICON_TEXT_GAP
                + text_width
            )
        else:
            content_width = _DOT_DIAMETER + _DOT_TEXT_GAP + text_width
        width = math.ceil(_PAD_LEFT + content_width + _PAD_RIGHT)
        return QtCore.QSize(width, height)

    def minimumSizeHint(self) -> QtCore.QSize:
        """Match sizeHint so layouts keep the button crisp and stable."""
        return self.sizeHint()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._hovered = False
        super().hideEvent(event)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        event_type = event.type()
        if event_type in (
            QtCore.QEvent.Type.FontChange,
            QtCore.QEvent.Type.ApplicationFontChange,
        ):
            self._sync_metadata()
            self.updateGeometry()
            self.update()
        elif event_type in (
            QtCore.QEvent.Type.PaletteChange,
            QtCore.QEvent.Type.ApplicationPaletteChange,
            QtCore.QEvent.Type.StyleChange,
            QtCore.QEvent.Type.EnabledChange,
        ):
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        """Paint the full button directly, independent of any QToolButton QSS."""
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        if self._compact:
            self._paint_compact(painter)
        else:
            self._paint_full(painter)
        painter.end()

    # -- presentation text and accessibility --------------------------------

    def _button_label(self) -> str:
        if self._state in _SIGNED_OUT_STATES:
            return "Sign in"
        if self._name:
            return self._name
        if self._state == "checking":
            return "Checking…"
        return "Signed in"

    def _state_sentence(self) -> str:
        target = self._server or "UPbDB"
        if self._state == "signed_out":
            return f"Sign in to {target}"
        if self._state == "checking":
            return f"Checking the connection to {target}"
        if self._state == "signed_in":
            return f"Signed in to {target}"
        if self._state == "offline":
            return "Offline or server unavailable. You are still signed in."
        return "Your sign-in expired. Please sign in again."

    def _is_long_name(self) -> bool:
        if self._state not in _NAMED_STATES or not self._name:
            return False
        return self._label_metrics().horizontalAdvance(self._name) > _MAX_TEXT_WIDTH

    def _sync_metadata(self) -> None:
        label = self._button_label()
        sentence = self._state_sentence()
        tooltip = f"{self._name}\n{sentence}" if self._is_long_name() else sentence
        self.setText(label)
        self.setShortcut(QtGui.QKeySequence())
        self.setAccessibleName(label)
        self.setAccessibleDescription(sentence)
        self.setToolTip(tooltip)

    # -- typography and live palette colours --------------------------------

    def _label_font(self) -> QtGui.QFont:
        font = QtGui.QFont(self.font())
        font.setPixelSize(_TEXT_PX)
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        return font

    def _label_metrics(self) -> QtGui.QFontMetricsF:
        return QtGui.QFontMetricsF(self._label_font())

    def _app_palette(self) -> QtGui.QPalette:
        """Return the application palette; a stylesheet can overwrite the widget's own roles."""
        app = QtWidgets.QApplication.instance()
        return QtGui.QPalette(app.palette()) if app is not None else self.palette()

    def _is_dark(self, palette: QtGui.QPalette) -> bool:
        return palette.color(QtGui.QPalette.ColorRole.Window).lightnessF() < 0.5

    def _opaque_bg(self, palette: QtGui.QPalette) -> QtGui.QColor:
        bg = QtGui.QColor(palette.color(QtGui.QPalette.ColorRole.Window))
        bg.setAlpha(255)
        return bg

    def _accent_color(self, palette: QtGui.QPalette, dark: bool) -> QtGui.QColor:
        bg = self._opaque_bg(palette)
        for role in (
            QtGui.QPalette.ColorRole.Highlight,
            QtGui.QPalette.ColorRole.HighlightedText,
        ):
            candidate = QtGui.QColor(palette.color(role))
            if candidate.isValid():
                candidate.setAlpha(255)
                if _contrast_ratio(candidate, bg) >= 3.0:
                    return candidate
        return QtGui.QColor(_DARK_ACCENT if dark else _LIGHT_ACCENT)

    def _text_color(self, palette: QtGui.QPalette, dark: bool) -> QtGui.QColor:
        bg = self._opaque_bg(palette)
        for role in (
            QtGui.QPalette.ColorRole.ButtonText,
            QtGui.QPalette.ColorRole.WindowText,
            QtGui.QPalette.ColorRole.Text,
        ):
            candidate = QtGui.QColor(palette.color(role))
            if candidate.isValid():
                candidate.setAlpha(255)
                if _contrast_ratio(candidate, bg) >= 4.5:
                    return candidate
        return QtGui.QColor(_DARK_TEXT if dark else _LIGHT_TEXT)

    def _dot_color(self, dark: bool) -> QtGui.QColor:
        if self._state == "signed_in":
            return QtGui.QColor(_DARK_GREEN if dark else _LIGHT_GREEN)
        if self._state == "checking":
            return QtGui.QColor(_DARK_GREY if dark else _LIGHT_GREY)
        return QtGui.QColor(_DARK_AMBER if dark else _LIGHT_AMBER)

    def _chrome_colors(
        self,
        palette: QtGui.QPalette,
        dark: bool,
        *,
        compact: bool,
    ) -> tuple[QtGui.QColor, QtGui.QColor, QtGui.QColor, QtGui.QColor]:
        """Return (fill, border, ink, focus_ring) for the current interaction state."""
        accent = self._accent_color(palette, dark)
        ink = self._text_color(palette, dark)
        inviting = self._state in _SIGNED_OUT_STATES
        enabled = self.isEnabled()
        pressed = enabled and self.isDown()
        hovered = enabled and self._hovered and not pressed

        if not enabled:
            ink = _with_alpha(ink, 0.45)
            fill = QtGui.QColor(QtCore.Qt.GlobalColor.transparent)
            border = _with_alpha(ink, 0.25 if (inviting or compact) else 0.0)
            return fill, border, ink, accent

        if inviting:
            if pressed:
                fill = _with_alpha(accent, 0.22 if dark else 0.16)
                border = _with_alpha(accent, 0.85)
            elif hovered:
                fill = _with_alpha(accent, 0.14 if dark else 0.10)
                border = _with_alpha(accent, 0.72)
            else:
                fill = _with_alpha(accent, 0.05 if dark else 0.03)
                border = _with_alpha(accent, 0.52 if dark else 0.48)
        else:
            if pressed:
                fill = _with_alpha(accent, 0.22 if dark else 0.15)
                border = _with_alpha(accent, 0.48 if dark else 0.40)
            elif hovered:
                fill = _with_alpha(accent, 0.12 if dark else 0.08)
                border = _with_alpha(accent, 0.28 if dark else 0.22)
            else:
                fill = QtGui.QColor(QtCore.Qt.GlobalColor.transparent)
                if compact:
                    border = _with_alpha(ink, 0.20 if dark else 0.16)
                else:
                    border = QtGui.QColor(QtCore.Qt.GlobalColor.transparent)

        return fill, border, ink, accent

    # -- painting helpers ---------------------------------------------------

    def _paint_full(self, painter: QtGui.QPainter) -> None:
        palette = self._app_palette()
        dark = self._is_dark(palette)
        fill, border, ink, focus_color = self._chrome_colors(palette, dark, compact=False)

        rect = QtCore.QRectF(self.rect())
        body = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        radius = body.height() / 2.0

        # Background and border.
        if fill.alpha() > 0 or border.alpha() > 0:
            painter.setBrush(fill if fill.alpha() > 0 else QtCore.Qt.BrushStyle.NoBrush)
            if border.alpha() > 0:
                painter.setPen(QtGui.QPen(border, 1.0))
            else:
                painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(body, radius, radius)

        # Visible inset focus ring when focused.
        if self.hasFocus() and self.isEnabled():
            focus_rect = rect.adjusted(1.0, 1.0, -1.0, -1.0)
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(focus_color, 2.0))
            painter.drawRoundedRect(focus_rect, focus_rect.height() / 2.0, focus_rect.height() / 2.0)

        cy = rect.center().y()
        x = float(_PAD_LEFT)

        # Status dot.
        dot_color = self._dot_color(dark)
        if not self.isEnabled():
            dot_color = _with_alpha(dot_color, 0.45)
        self._draw_status_dot(
            painter,
            QtCore.QPointF(x + _DOT_DIAMETER / 2.0, cy),
            _DOT_DIAMETER,
            dot_color,
        )
        x += _DOT_DIAMETER

        # Person outline icon for signed-out / expired states.
        if self._state in _SIGNED_OUT_STATES:
            x += _DOT_ICON_GAP
            self._draw_person_icon(
                painter,
                QtCore.QPointF(x + _PERSON_WIDTH / 2.0, cy),
                scale=1.0,
                color=ink,
            )
            x += _PERSON_WIDTH + _ICON_TEXT_GAP
        else:
            x += _DOT_TEXT_GAP

        # Label text, elided at _MAX_TEXT_WIDTH (or available width if narrower).
        font = self._label_font()
        painter.setFont(font)
        painter.setPen(ink)
        metrics = QtGui.QFontMetricsF(font)
        available = max(0.0, min(float(_MAX_TEXT_WIDTH), rect.right() - _PAD_RIGHT - x))
        label = self._button_label()
        if metrics.horizontalAdvance(label) > available:
            shown = metrics.elidedText(label, QtCore.Qt.TextElideMode.ElideRight, available)
        else:
            shown = label
        text_rect = QtCore.QRectF(x, rect.top(), max(0.0, rect.right() - _PAD_RIGHT - x), rect.height())
        painter.drawText(
            text_rect,
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            shown,
        )

    def _paint_compact(self, painter: QtGui.QPainter) -> None:
        palette = self._app_palette()
        dark = self._is_dark(palette)
        fill, border, ink, focus_color = self._chrome_colors(palette, dark, compact=True)

        rect = QtCore.QRectF(self.rect())
        side = min(rect.width(), rect.height())
        circle = QtCore.QRectF(
            rect.center().x() - side / 2.0 + 1.0,
            rect.center().y() - side / 2.0 + 1.0,
            side - 2.0,
            side - 2.0,
        )

        # Avatar circle background and border.
        painter.setBrush(fill if fill.alpha() > 0 else QtCore.Qt.BrushStyle.NoBrush)
        painter.setPen(QtGui.QPen(border, 1.0) if border.alpha() > 0 else QtCore.Qt.PenStyle.NoPen)
        painter.drawEllipse(circle)

        # Visible inset focus ring when focused.
        if self.hasFocus() and self.isEnabled():
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(focus_color, 2.0))
            painter.drawEllipse(circle)

        # Initials or thin person outline inside the circle.
        letters = "" if self._state in _SIGNED_OUT_STATES else _initials(self._name)
        if letters:
            font = QtGui.QFont(self.font())
            font.setPixelSize(_COMPACT_TEXT_PX_TWO if len(letters) > 1 else _COMPACT_TEXT_PX_ONE)
            font.setWeight(QtGui.QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(ink)
            painter.drawText(circle, QtCore.Qt.AlignmentFlag.AlignCenter, letters)
        else:
            self._draw_person_icon(
                painter,
                QtCore.QPointF(circle.center().x(), circle.center().y() - 0.5),
                scale=0.88,
                color=ink,
            )

        # Lower-right state dot with a small gap ring in the background colour.
        dot_radius = _COMPACT_DOT_DIAMETER / 2.0
        gap_radius = dot_radius + _COMPACT_DOT_GAP
        dot_center = QtCore.QPointF(
            circle.right() - gap_radius + 0.7,
            circle.bottom() - gap_radius + 0.7,
        )
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(self._opaque_bg(palette))
        painter.drawEllipse(dot_center, gap_radius, gap_radius)

        dot_color = self._dot_color(dark)
        if not self.isEnabled():
            dot_color = _with_alpha(dot_color, 0.45)
        self._draw_status_dot(painter, dot_center, _COMPACT_DOT_DIAMETER, dot_color)

    def _draw_status_dot(
        self,
        painter: QtGui.QPainter,
        center: QtCore.QPointF,
        diameter: float,
        color: QtGui.QColor,
    ) -> None:
        radius = diameter / 2.0
        if self._state == "offline":
            ring_radius = max(0.5, radius - _OFFLINE_STROKE / 2.0)
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(color, _OFFLINE_STROKE))
            painter.drawEllipse(center, ring_radius, ring_radius)
        else:
            painter.setPen(QtCore.Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(center, radius, radius)

    def _draw_person_icon(
        self,
        painter: QtGui.QPainter,
        center: QtCore.QPointF,
        *,
        scale: float,
        color: QtGui.QColor,
    ) -> None:
        pen = QtGui.QPen(
            color,
            _PERSON_STROKE,
            QtCore.Qt.PenStyle.SolidLine,
            QtCore.Qt.PenCapStyle.RoundCap,
            QtCore.Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

        # Head circle.
        head_r = 2.3 * scale
        head_center = QtCore.QPointF(center.x(), center.y() - 3.0 * scale)
        painter.drawEllipse(head_center, head_r, head_r)

        # Shoulders arch (upper half of an ellipse).
        shoulder_half_w = 4.8 * scale
        shoulder_top = center.y() + 1.7 * scale
        shoulder_h = 8.0 * scale
        arc_rect = QtCore.QRectF(
            center.x() - shoulder_half_w,
            shoulder_top,
            shoulder_half_w * 2.0,
            shoulder_h,
        )
        painter.drawArc(arc_rect, 0, 180 * 16)
