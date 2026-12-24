"""Flat 1.5 px line-icon buttons for filament card headers."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui.studio.theme import THEMES, ThemeSpec, active_theme, theme_color

SIZE = 28
VALID_KINDS = frozenset({
    "undo", "redo", "info", "focus", "restore",
    "collapse-left", "expand-left", "collapse-right", "expand-right",
})
_THEME_EVENTS = (
    QtCore.QEvent.Type.PaletteChange,
    QtCore.QEvent.Type.ApplicationPaletteChange,
    QtCore.QEvent.Type.StyleChange,
    QtCore.QEvent.Type.FontChange,
    QtCore.QEvent.Type.EnabledChange,
)
_PANEL_CHEVRONS = {
    "collapse-left": (6.5, ((12.6, 6.5), (9.8, 9.0), (12.6, 11.5))),
    "expand-left": (6.5, ((10.0, 6.5), (12.8, 9.0), (10.0, 11.5))),
    "collapse-right": (11.5, ((5.4, 6.5), (8.2, 9.0), (5.4, 11.5))),
    "expand-right": (11.5, ((8.0, 6.5), (5.2, 9.0), (8.0, 11.5))),
}


def _current_theme(widget: QtWidgets.QWidget) -> ThemeSpec:
    app = QtWidgets.QApplication.instance()
    if app is not None and app.property("upbrpy.resolved_theme"):
        return active_theme(app)
    bg = widget.palette().color(QtGui.QPalette.ColorRole.Window)
    return THEMES["dark"] if bg.lightnessF() < 0.5 else THEMES["light"]


def _draw_icon(painter: QtGui.QPainter, kind: str, origin: QtCore.QPointF, color: QtGui.QColor, *, warning: bool) -> None:
    painter.save()
    painter.translate(origin)
    painter.setPen(QtGui.QPen(color, 1.5, QtCore.Qt.PenStyle.SolidLine,
                              QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)

    if kind in {"undo", "redo"}:
        undo = kind == "undo"
        tip = 3.0 if undo else 15.0
        wing = 6.5 if undo else 11.5
        path = QtGui.QPainterPath(QtCore.QPointF(wing, 3.5))
        path.lineTo(tip, 7.0)
        path.lineTo(wing, 10.5)
        path.moveTo(tip, 7.0)
        path.lineTo(10.8 if undo else 7.2, 7.0)
        path.arcTo(QtCore.QRectF(7.05 if undo else 3.45, 7.0, 7.5, 7.5), 90, -180 if undo else 180)
        path.lineTo(8.2 if undo else 9.8, 14.5)
        painter.drawPath(path)
    elif kind == "info" and warning:
        tri = QtGui.QPainterPath(QtCore.QPointF(9.0, 2.8))
        tri.lineTo(15.4, 14.4)
        tri.lineTo(2.6, 14.4)
        tri.closeSubpath()
        painter.drawPath(tri)
        painter.drawLine(QtCore.QPointF(9.0, 6.8), QtCore.QPointF(9.0, 10.3))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QtCore.QPointF(9.0, 12.4), 0.9, 0.9)
    elif kind == "info":
        painter.drawEllipse(QtCore.QPointF(9.0, 9.0), 6.5, 6.5)
        painter.drawLine(QtCore.QPointF(9.0, 8.5), QtCore.QPointF(9.0, 12.4))
        painter.setPen(QtCore.Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawEllipse(QtCore.QPointF(9.0, 5.7), 0.9, 0.9)
    elif kind == "focus":
        path = QtGui.QPainterPath()
        for pts in (
            ((3.0, 6.8), (3.0, 3.0), (6.8, 3.0)),
            ((11.2, 3.0), (15.0, 3.0), (15.0, 6.8)),
            ((3.0, 11.2), (3.0, 15.0), (6.8, 15.0)),
            ((11.2, 15.0), (15.0, 15.0), (15.0, 11.2)),
        ):
            path.moveTo(*pts[0])
            path.lineTo(*pts[1])
            path.lineTo(*pts[2])
        painter.drawPath(path)
    elif kind == "restore":
        path = QtGui.QPainterPath()
        for pts in (
            ((6.8, 3.0), (6.8, 6.8), (3.0, 6.8)),
            ((11.2, 3.0), (11.2, 6.8), (15.0, 6.8)),
            ((3.0, 11.2), (6.8, 11.2), (6.8, 15.0)),
            ((15.0, 11.2), (11.2, 11.2), (11.2, 15.0)),
        ):
            path.moveTo(*pts[0])
            path.lineTo(*pts[1])
            path.lineTo(*pts[2])
        painter.drawPath(path)
    elif kind in _PANEL_CHEVRONS:
        divider_x, pts = _PANEL_CHEVRONS[kind]
        frame = QtGui.QPainterPath()
        frame.addRoundedRect(QtCore.QRectF(2.0, 3.0, 14.0, 12.0), 2.2, 2.2)
        painter.drawPath(frame)
        painter.drawLine(QtCore.QPointF(divider_x, 3.0), QtCore.QPointF(divider_x, 15.0))
        chevron = QtGui.QPainterPath(QtCore.QPointF(*pts[0]))
        chevron.lineTo(*pts[1])
        chevron.lineTo(*pts[2])
        painter.drawPath(chevron)
    painter.restore()


class HeaderIconButton(QtWidgets.QToolButton):
    """Flat 28x28 monochrome line-icon button with optional QAction sync and count."""

    def __init__(
        self,
        kind: str,
        label: str,
        slot=None,
        *,
        action: QtGui.QAction | None = None,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        if kind not in VALID_KINDS:
            raise ValueError(f"Unknown header icon kind: {kind!r}")
        super().__init__(parent)
        self._kind, self._label = kind, label
        self._count, self._warning, self._hovered = 0, False, False
        self._action = action
        self.setProperty("headerIcon", True)
        self.setAutoRaise(True)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self.setText("")
        self.setToolTip(label)
        self.setAccessibleName(label)
        if action is not None:
            self.clicked.connect(self._trigger_action)
            action.changed.connect(self._sync_from_action)
            self._sync_from_action()
        if slot is not None:
            self.clicked.connect(slot)
        self.resize(self.sizeHint())

    def _trigger_action(self, _checked: bool = False) -> None:
        if self._action is not None:
            self._action.trigger()

    def _action_shortcut_text(self) -> str:
        if self._action is None:
            return ""
        seq = self._action.shortcut()
        if seq.isEmpty():
            shortcuts = self._action.shortcuts()
            seq = shortcuts[0] if shortcuts else QtGui.QKeySequence()
        return seq.toString(QtGui.QKeySequence.SequenceFormat.NativeText)

    def _sync_from_action(self) -> None:
        action = self._action
        if action is None:
            return
        self.setEnabled(action.isEnabled())
        self.setCheckable(action.isCheckable())
        if action.isCheckable():
            self.setChecked(action.isChecked())
        self.setText("")
        self.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonIconOnly)
        shortcut = self._action_shortcut_text()
        self.setToolTip(f"{self._label} ({shortcut})" if shortcut and shortcut not in self._label else self._label)
        self._sync_accessible_name()
        self.update()

    def _sync_accessible_name(self) -> None:
        if self._count > 0:
            unit = "warning" if self._count == 1 else "warnings"
            suffix = f"{self._count} {unit}" if self._warning else str(self._count)
            self.setAccessibleName(f"{self._label} ({suffix})")
        else:
            self.setAccessibleName(self._label)

    def set_kind(self, kind: str) -> None:
        if kind not in VALID_KINDS:
            raise ValueError(f"Unknown header icon kind: {kind!r}")
        if kind != self._kind:
            self._kind = kind
            self.update()

    def set_count(self, n: int, warning: bool = False) -> None:
        count, warn = max(0, int(n)), bool(warning)
        if count == self._count and warn == self._warning:
            return
        self._count, self._warning = count, warn
        self._sync_accessible_name()
        self.updateGeometry()
        self.update()

    def refresh_theme(self) -> None:
        self.updateGeometry()
        self.update()

    def _count_font(self) -> QtGui.QFont:
        font = QtGui.QFont(self.font())
        font.setPixelSize(11)
        font.setWeight(QtGui.QFont.Weight.DemiBold)
        return font

    def sizeHint(self) -> QtCore.QSize:
        if self._count > 0:
            count_w = QtGui.QFontMetrics(self._count_font()).horizontalAdvance(str(self._count))
            return QtCore.QSize(max(40, 24 + count_w + 7), SIZE)
        return QtCore.QSize(SIZE, SIZE)

    def minimumSizeHint(self) -> QtCore.QSize:
        return self.sizeHint()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        super().changeEvent(event)
        if event.type() in _THEME_EVENTS:
            self.updateGeometry()
            self.update()

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        del event
        theme, enabled = _current_theme(self), self.isEnabled()
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

        rect = QtCore.QRectF(self.rect())
        frame = rect.adjusted(0.75, 0.75, -0.75, -0.75)
        accent, warn, border_col = QtGui.QColor(theme.accent), QtGui.QColor(theme.warn), theme_color(theme.input_border)
        fill, stroke = QtGui.QColor(0, 0, 0, 0), QtGui.QColor(0, 0, 0, 0)
        icon_color = QtGui.QColor(theme.text)

        if not enabled:
            icon_color = QtGui.QColor(theme.faint)
            icon_color.setAlphaF(0.55)
        elif self._warning:
            fill = theme_color(theme.warn_soft)
            if self._hovered or self.isDown():
                fill.setAlpha(min(255, int(fill.alpha() * 1.5)))
            stroke = QtGui.QColor(warn)
            stroke.setAlphaF(0.85 if self._hovered or self.isDown() else 0.45)
            icon_color = warn
        elif self.isDown() or self.isChecked():
            fill = theme_color(theme.accent_soft)
            stroke = QtGui.QColor(accent)
            stroke.setAlphaF(0.85 if self._hovered or self.isDown() else 0.55)
            icon_color = accent
        elif self._hovered:
            fill, stroke = theme_color(theme.row_hover), border_col
        elif self._count > 0:
            fill, stroke = theme_color(theme.input_bg), border_col

        if fill.alpha() or stroke.alpha():
            painter.setBrush(fill if fill.alpha() else QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(stroke, 1.0) if stroke.alpha() else QtCore.Qt.PenStyle.NoPen)
            painter.drawRoundedRect(frame, 7.0, 7.0)

        if self.hasFocus() and enabled:
            painter.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            painter.setPen(QtGui.QPen(accent, 1.5))
            painter.drawRoundedRect(frame.adjusted(0.25, 0.25, -0.25, -0.25), 7.0, 7.0)

        if self._count > 0:
            _draw_icon(painter, self._kind, QtCore.QPointF(5.0, (rect.height() - 18.0) / 2.0), icon_color, warning=self._warning)
            painter.setFont(self._count_font())
            painter.setPen(icon_color)
            painter.drawText(
                QtCore.QRectF(24.0, 0.0, max(0.0, rect.width() - 30.0), rect.height()),
                QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                str(self._count),
            )
        else:
            _draw_icon(painter, self._kind, QtCore.QPointF((rect.width() - 18.0) / 2.0, (rect.height() - 18.0) / 2.0),
                       icon_color, warning=self._warning)
        painter.end()
