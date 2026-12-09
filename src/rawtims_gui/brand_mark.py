"""Reusable application icon widgets, DPR-aware pixmaps and About dialog."""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets
from shiboken6 import isValid

from rawtims import branding
from rawtims_gui.app_icon import build_app_icon

RAIL_BRAND_ICON_SIZE = 20
RAIL_STRIP_ICON_SIZE = 16
RAIL_STRIP_WIDTH = 26
ABOUT_ICON_SIZE = 96
ABOUT_SUMMARY = "Review raw ID-TIMS cycles and carry checked isotope ratios into reduction."


def brand_pixmap(size: int, dpr: float = 1.0) -> QtGui.QPixmap:
    """Return a full-colour app icon pixmap sized for ``size`` logical px at ``dpr``.

    Picks the smallest curated PNG frame at or above the physical pixel extent so
    a smaller raster is never scaled up, then scales down smoothly when needed.
    """
    logical = int(round(size))
    if logical <= 0:
        raise ValueError(f"Icon size must be positive, got {size!r}")
    effective_dpr = max(1.0, float(dpr))
    target_px = max(1, int(round(logical * effective_dpr)))
    icon = build_app_icon()
    available = sorted({s.width() for s in icon.availableSizes() if s.width() > 0})
    if not available:
        available = sorted(branding.ICON_SIZES)
    source_px = next((s for s in available if s >= target_px), available[-1])
    pixmap = icon.pixmap(QtCore.QSize(source_px, source_px), 1.0)
    if pixmap.isNull():
        return pixmap
    if pixmap.width() != target_px or pixmap.height() != target_px:
        pixmap = pixmap.scaled(
            target_px,
            target_px,
            QtCore.Qt.AspectRatioMode.KeepAspectRatio,
            QtCore.Qt.TransformationMode.SmoothTransformation,
        )
    pixmap.setDevicePixelRatio(effective_dpr)
    return pixmap


class BrandMark(QtWidgets.QLabel):
    """Full-colour application icon that stays sharp across display densities."""

    def __init__(self, size: int = RAIL_BRAND_ICON_SIZE, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        logical = int(round(size))
        if logical <= 0:
            raise ValueError(f"Icon size must be positive, got {size!r}")
        self._icon_size = logical
        self._rendered_dpr: float | None = None
        self.setObjectName("BrandMark")
        self.setFixedSize(logical, logical)
        self.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.setScaledContents(False)
        self._refresh_pixmap(force=True)

    @property
    def icon_size(self) -> int:
        return self._icon_size

    def set_icon_size(self, size: int) -> None:
        logical = int(round(size))
        if logical <= 0:
            raise ValueError(f"Icon size must be positive, got {size!r}")
        if logical == self._icon_size:
            return
        self._icon_size = logical
        self.setFixedSize(logical, logical)
        self._refresh_pixmap(force=True)

    def _current_dpr(self) -> float:
        dpr = float(self.devicePixelRatioF())
        return dpr if dpr > 0 else 1.0

    def _refresh_pixmap(self, *, force: bool = False) -> None:
        dpr = self._current_dpr()
        if force or dpr != self._rendered_dpr:
            self._rendered_dpr = dpr
            self.setPixmap(brand_pixmap(self._icon_size, dpr))

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._refresh_pixmap()

    def event(self, event: QtCore.QEvent) -> bool:
        handled = super().event(event)
        dpr_change = getattr(QtCore.QEvent.Type, "DevicePixelRatioChange", None)
        if event.type() in {dpr_change, QtCore.QEvent.Type.ScreenChangeInternal}:
            self._refresh_pixmap()
        return handled


def configure_rail_strip(
    button: QtWidgets.QToolButton,
    *,
    icon_size: int = RAIL_STRIP_ICON_SIZE,
    width: int = RAIL_STRIP_WIDTH,
) -> QtWidgets.QToolButton:
    """Present the app icon above the unfold chevron on the collapsed rail strip."""
    button.setIcon(build_app_icon())
    button.setIconSize(QtCore.QSize(icon_size, icon_size))
    button.setToolButtonStyle(QtCore.Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
    button.setProperty("railStrip", True)
    button.setFixedWidth(width)
    return button


class AboutDialog(QtWidgets.QDialog):
    """Compact About dialog displaying the app icon, name, version and purpose."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("AboutDialog")
        self.setWindowTitle(f"About {branding.DISPLAY_NAME}")
        self.setWindowIcon(build_app_icon())
        self.setFixedWidth(340)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 20)
        layout.setSpacing(6)

        self.icon_mark = BrandMark(ABOUT_ICON_SIZE, self)
        layout.addWidget(self.icon_mark, 0, QtCore.Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(6)

        self.title_label = QtWidgets.QLabel(branding.DISPLAY_NAME, self)
        self.title_label.setObjectName("AboutTitle")
        self.title_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.title_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.title_label)

        self.version_label = QtWidgets.QLabel(f"Version {branding.VERSION}", self)
        self.version_label.setObjectName("AboutVersion")
        self.version_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.version_label.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.version_label)

        layout.addSpacing(4)
        self.summary_label = QtWidgets.QLabel(ABOUT_SUMMARY, self)
        self.summary_label.setObjectName("AboutSummary")
        self.summary_label.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)

        layout.addSpacing(10)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close, self)
        buttons.setCenterButtons(True)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        self.adjustSize()


def show_about_dialog(parent: QtWidgets.QWidget | None = None) -> AboutDialog:
    """Open or raise the single About dialog for ``parent``."""
    existing = getattr(parent, "about_dialog", None) if parent is not None else None
    if existing is not None and isValid(existing):
        existing.show()
        existing.raise_()
        existing.activateWindow()
        return existing
    dialog = AboutDialog(parent)
    if parent is not None:
        parent.about_dialog = dialog
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
