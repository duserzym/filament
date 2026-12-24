"""Pure-Qt offscreen tests for the in-app brand icon and About entry."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims import branding
from rawtims_gui import main as gui
from rawtims_gui.brand_mark import AboutDialog, BrandMark, brand_pixmap
from rawtims_gui.studio.theme import apply_theme, build_application

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "rawtims_gui" / "assets"


@pytest.fixture
def qt_app():
    return build_application(["brand-mark-test"], theme_mode="light")


def _make_window(monkeypatch, tmp_path, *, layout: str = "wall") -> gui.MainWindow:
    build_application(["brand-mark-test"], theme_mode="light")
    settings = QtCore.QSettings(str(tmp_path / f"brand-{layout}.ini"), QtCore.QSettings.Format.IniFormat)
    monkeypatch.setattr(gui, "app_settings", lambda: settings)
    window = gui.MainWindow(restore_geometry=False, layout=layout)
    window.unsaved_prompt = lambda _name: "discard"
    return window


def _dispose(window: gui.MainWindow) -> None:
    about = getattr(window, "about_dialog", None)
    if about is not None:
        about.close()
        about.deleteLater()
    window.close()
    window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("size", [16, 20, 24, 64, 96, 128])
@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
def test_brand_pixmap_non_null_and_sharp_at_dpr(qt_app, size: int, dpr: float):
    pixmap = brand_pixmap(size, dpr)
    assert not pixmap.isNull()
    assert pixmap.devicePixelRatio() == pytest.approx(dpr)
    expected_px = round(size * dpr)
    assert pixmap.width() == expected_px
    assert pixmap.height() == expected_px
    assert pixmap.deviceIndependentSize() == QtCore.QSizeF(size, size)


@pytest.mark.parametrize(("logical_size", "dpr", "asset_size"), [(16, 2.0, 32), (64, 2.0, 128)])
def test_brand_pixmap_uses_curated_high_dpi_png_without_upscaling(
    qt_app, logical_size: int, dpr: float, asset_size: int
):
    pixmap = brand_pixmap(logical_size, dpr)
    actual = pixmap.toImage().convertToFormat(QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    actual.setDevicePixelRatio(1.0)
    expected = QtGui.QImage(str(ASSETS / branding.GUI_ICON_FILENAMES[asset_size])).convertToFormat(
        QtGui.QImage.Format.Format_ARGB32_Premultiplied
    )
    assert actual == expected


def test_brand_pixmap_and_widget_reject_non_positive_sizes(qt_app):
    with pytest.raises(ValueError):
        brand_pixmap(0)
    with pytest.raises(ValueError):
        brand_pixmap(-16, 2.0)
    with pytest.raises(ValueError):
        BrandMark(0)


def test_brand_mark_widget_sizing_and_resize(qt_app):
    mark = BrandMark(20)
    assert mark.objectName() == "BrandMark"
    assert mark.icon_size == 20
    assert mark.size() == QtCore.QSize(20, 20)
    assert not mark.hasScaledContents()
    assert not mark.pixmap().isNull()

    mark.set_icon_size(64)
    assert mark.icon_size == 64
    assert mark.size() == QtCore.QSize(64, 64)
    assert not mark.pixmap().isNull()


@pytest.mark.parametrize("event_name", ["DevicePixelRatioChange", "ScreenChangeInternal"])
def test_brand_mark_refreshes_when_display_density_changes(qt_app, monkeypatch, event_name):
    event_type = getattr(QtCore.QEvent.Type, event_name, None)
    if event_type is None:
        pytest.skip(f"Qt does not provide {event_name}")
    monkeypatch.setattr(BrandMark, "_current_dpr", lambda self: 1.0)
    mark = BrandMark(20)
    rendered = []
    set_pixmap = mark.setPixmap

    def capture_pixmap(pixmap):
        rendered.append(pixmap)
        set_pixmap(pixmap)

    # QLabel.pixmap() reselects a raster for the actual offscreen display's DPR.
    monkeypatch.setattr(mark, "setPixmap", capture_pixmap)
    try:
        for dpr in (2.0, 1.5, 1.0):
            monkeypatch.setattr(BrandMark, "_current_dpr", lambda self, dpr=dpr: dpr)
            count = len(rendered)
            QtWidgets.QApplication.sendEvent(mark, QtCore.QEvent(event_type))
            assert len(rendered) == count + 1
            assert rendered[-1].devicePixelRatio() == pytest.approx(dpr)
            assert rendered[-1].width() == round(20 * dpr)
            assert rendered[-1].deviceIndependentSize() == QtCore.QSizeF(20, 20)
    finally:
        mark.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize("layout", ["wall", "classic"])
def test_rail_brand_lockup_and_collapsed_strip(qt_settings_folder, monkeypatch, tmp_path, layout: str):
    window = _make_window(monkeypatch, tmp_path, layout=layout)
    try:
        rail = window.rail_panel
        brand = rail.findChild(QtWidgets.QLabel, "RailBrand")
        assert brand is not None
        assert brand.objectName() == "RailBrand"
        assert brand.text() == branding.DISPLAY_NAME

        mark = rail.findChild(BrandMark)
        assert mark is window.rail_brand_mark
        assert not mark.pixmap().isNull()
        assert 14 <= mark.icon_size <= 26

        top_item = rail.layout().itemAt(0)
        assert top_item is not None and top_item.layout() is not None
        row_layout = top_item.layout()
        row_widgets = [
            row_layout.itemAt(i).widget()
            for i in range(row_layout.count())
            if row_layout.itemAt(i).widget() is not None
        ]
        assert mark in row_widgets and brand in row_widgets
        assert row_widgets.index(mark) < row_widgets.index(brand)

        if layout == "wall":
            strip = window.review_shell.rail_strip
            strip_mark = strip.findChild(BrandMark)
            assert strip_mark is not None and not strip_mark.pixmap().isNull()
            assert strip_mark.icon_size == 16
            assert strip.minimumWidth() == strip.maximumWidth() == 40
            assert strip.property("collapsedStrip") is True
            expand = window.review_shell.rail_expand_button
            assert strip.isAncestorOf(expand)
            assert expand.toolTip() == "Unfold workflow and fractions"
            assert expand.accessibleName() == "Unfold workflow and fractions"
            assert expand.property("headerIcon") is True
    finally:
        _dispose(window)


def test_about_action_and_dialog(qt_settings_folder, monkeypatch, tmp_path):
    window = _make_window(monkeypatch, tmp_path, layout="wall")
    try:
        action = window.about_action
        assert action.text() == f"About {branding.DISPLAY_NAME}"
        assert action.menuRole() == QtGui.QAction.MenuRole.AboutRole

        help_menus = [
            entry.menu()
            for entry in window.menuBar().actions()
            if entry.menu() is not None and entry.text().replace("&", "") == "Help"
        ]
        assert len(help_menus) == 1
        assert action in help_menus[0].actions()

        action.trigger()
        QtWidgets.QApplication.processEvents()
        dialog = window.about_dialog
        assert isinstance(dialog, AboutDialog)
        assert dialog.isVisible()
        assert dialog.windowTitle() == f"About {branding.DISPLAY_NAME}"
        assert 64 <= dialog.icon_mark.icon_size <= 128
        assert not dialog.icon_mark.pixmap().isNull()
        assert dialog.title_label.text() == branding.DISPLAY_NAME
        assert branding.VERSION in dialog.version_label.text()
        assert dialog.summary_label.text().strip()
        assert "\n" not in dialog.summary_label.text().strip()

        action.trigger()
        QtWidgets.QApplication.processEvents()
        assert window.about_dialog is dialog

        dialog.close()
        action.trigger()
        QtWidgets.QApplication.processEvents()
        assert window.about_dialog is dialog
        assert dialog.isVisible()
        assert len(window.findChildren(AboutDialog)) == 1

        dialog.deleteLater()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
        action.trigger()
        QtWidgets.QApplication.processEvents()
        assert window.about_dialog is not dialog
        assert window.about_dialog.isVisible()
        assert len(window.findChildren(AboutDialog)) == 1
    finally:
        _dispose(window)


def test_brand_pixmap_is_full_colour_in_light_and_dark_themes(qt_app):
    fmt = QtGui.QImage.Format.Format_ARGB32_Premultiplied
    apply_theme(qt_app, "light")
    light_image = brand_pixmap(20, 2.0).toImage().convertToFormat(fmt)
    apply_theme(qt_app, "dark")
    dark_image = brand_pixmap(20, 2.0).toImage().convertToFormat(fmt)
    apply_theme(qt_app, "light")
    assert not light_image.isNull()
    assert light_image == dark_image
