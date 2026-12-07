"""Startup preferences migrate before widgets, without changing explicit choices."""
import pytest

pytest.importorskip("PySide6")
import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui import main
from rawtims_gui.studio import theme
from rawtims_gui.studio.widgets import ChipButton


@pytest.fixture
def prefs(tmp_path):
    return QtCore.QSettings(str(tmp_path / "theme.ini"), QtCore.QSettings.Format.IniFormat)


@pytest.mark.parametrize("stored", [None, "", "invalid", "light", "system", "auto", "dark"])
def test_saved_theme_migrates_once_and_preserves_dark(prefs, stored):
    if stored is not None:
        prefs.setValue(main.THEME_KEY, stored)
    # Unrelated preferences must survive the migration untouched.
    prefs.setValue("plots/fit_all_points", True)
    expected = "dark" if stored == "dark" else "light"
    assert main.saved_theme_mode(prefs) == expected
    reloaded = QtCore.QSettings(prefs.fileName(), QtCore.QSettings.Format.IniFormat)
    assert reloaded.value(main.LIGHT_DEFAULT_MIGRATION_KEY, False, type=bool)
    assert reloaded.value("plots/fit_all_points", type=bool)
    if stored in {"system", "auto", "dark", "light"}:
        assert reloaded.value(main.THEME_KEY) == expected
    # A System choice made after migration must not be reset on later launches.
    reloaded.setValue(main.THEME_KEY, "system")
    assert main.saved_theme_mode(reloaded) == "system"


@pytest.mark.parametrize(("mode", "scheme"), [
    ("light", QtCore.Qt.ColorScheme.Light),
    ("dark", QtCore.Qt.ColorScheme.Dark),
    ("system", QtCore.Qt.ColorScheme.Unknown),
])
def test_native_dialog_scheme_follows_application(mode, scheme, monkeypatch):
    app = theme.build_application(["theme-test"])
    hints = app.styleHints()
    original = hints.setColorScheme
    requests = []

    def set_scheme(value):
        requests.append(value)
        original(value)

    monkeypatch.setattr(hints, "setColorScheme", set_scheme)
    try:
        theme.apply_theme(app, mode)
        assert requests and all(value == scheme for value in requests)
    finally:
        theme.apply_theme(app, "light")


@pytest.mark.parametrize(("stored", "override", "expected"), [
    (None, None, "light"),
    ("system", None, "light"),
    ("auto", None, "light"),
    ("dark", None, "dark"),
    ("dark", "light", "light"),
    ("system", "dark", "dark"),
    (None, "system", "dark"),
])
def test_startup_surfaces_use_resolved_theme_before_show(
    prefs, monkeypatch, tmp_path, stored, override, expected,
):
    if stored is not None:
        prefs.setValue(main.THEME_KEY, stored)
    monkeypatch.setattr(main, "app_settings", lambda: prefs)
    # Reproduce a dark OS deterministically: the default must still be light.
    monkeypatch.setattr(theme, "system_theme_name", lambda app: "dark")
    original_window = main.MainWindow
    windows = []

    def construct(**kwargs):
        app = QtWidgets.QApplication.instance()
        assert theme.active_theme().name == expected
        assert app.palette().color(QtGui.QPalette.ColorRole.Window).name() == theme.THEMES[expected].window
        assert f"control-down-{expected}.svg" in app.styleSheet()
        window = original_window(**kwargs)
        windows.append(window)
        assert not window.isVisible()
        mode = override or expected
        assert window.theme_actions[mode].isChecked()
        dialog = QtWidgets.QDialog(window)
        assert dialog.palette().color(QtGui.QPalette.ColorRole.WindowText).name() == theme.THEMES[expected].text
        plot = pg.PlotWidget(parent=dialog)
        assert plot.backgroundBrush().color().name() == theme.THEMES[expected].plot_background
        chip = ChipButton("Pb", "206", dialog)
        assert chip.dark_theme == (expected == "dark")
        for popup in (window.check_updates_button.popover, window.check_updates_button.whats_new_card):
            popup.resize(370, 240)
            popup.ensurePolished()
            image = QtGui.QImage(popup.size(), QtGui.QImage.Format.Format_ARGB32)
            image.fill(QtGui.QColor("magenta"))
            popup.render(image)
            assert image.pixelColor(5, popup.height() // 2).name() == theme.THEMES[expected].surface
        return window

    monkeypatch.setattr(main, "MainWindow", construct)
    monkeypatch.setattr(main, "export_window", lambda window, output: True)
    arguments = ["--export", "png", str(tmp_path / "startup.png")]
    if override:
        arguments += ["--theme", override]
    try:
        assert main.main(arguments) == 0
        assert prefs.value(main.THEME_KEY) == ("light" if stored in {"auto", "system"} else stored)
        # The existing UI still selects and stores Dark, then an explicit System.
        windows[0].theme_actions["dark"].trigger()
        assert theme.active_theme().name == "dark"
        assert main.saved_theme_mode(prefs) == "dark"
        windows[0].theme_actions["system"].trigger()
        assert theme.active_theme().name == "dark"
        assert main.saved_theme_mode(prefs) == "system"
    finally:
        for window in windows:
            window.updater.shutdown()
            window.deleteLater()
        app = QtWidgets.QApplication.instance()
        if app:
            app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
            theme.apply_theme(app, "light")
