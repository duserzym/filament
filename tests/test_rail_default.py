"""Rail defaults, explicit preferences and transient layout restoration."""
import pytest
from PySide6 import QtCore, QtWidgets

from reader_fixtures import SYNTHETIC_PB, SYNTHETIC_U
from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application


RAIL_KEY = 'review/wall/rail_visible_v2'


def settle():
    for _ in range(5):
        QtWidgets.QApplication.processEvents()


@pytest.fixture
def viewer(monkeypatch, tmp_path):
    build_application(['rail-test'], theme_mode='light')
    settings_path = str(tmp_path / 'rail.ini')

    def settings():
        return QtCore.QSettings(settings_path, QtCore.QSettings.Format.IniFormat)

    monkeypatch.setattr(gui, 'app_settings', settings)
    windows = []

    def make(*, layout='wall'):
        window = gui.MainWindow(restore_geometry=False, layout=layout)
        windows.append(window)
        window.unsaved_prompt = lambda _name: 'discard'
        window.resize(1512, 945)
        window.show()
        settle()
        return window

    yield make, settings()
    for window in windows:
        window.close()
        window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize('old_visible', [None, False, True])
def test_fresh_and_legacy_settings_show_rail_without_saving_a_choice(viewer, old_visible):
    make, settings = viewer
    if old_visible is not None:
        settings.setValue('review/wall/rail_visible_v1', old_visible)
    window = make()
    assert window.rail_panel.isVisibleTo(window)
    assert not settings.contains(RAIL_KEY)
    window.close()
    assert not settings.contains(RAIL_KEY)
    assert make().rail_panel.isVisible()


def test_user_hide_persists_after_restarting_and_show_can_be_saved(viewer):
    make, settings = viewer
    first = make()
    first.review_shell.rail_button.click()
    assert first.rail_panel.isHidden()
    assert not settings.value(RAIL_KEY, True, type=bool)
    first.close()
    second = make()
    assert second.rail_panel.isHidden()
    second.review_shell.rail_button.click()
    second.close()
    assert settings.value(RAIL_KEY, False, type=bool)
    assert make().rail_panel.isVisible()


@pytest.mark.parametrize('transient', ['none', 'focus', 'maximise', 'focus-maximise'])
def test_reset_layout_shows_and_saves_rail(viewer, transient):
    make, settings = viewer
    window = make()
    shell = window.review_shell
    shell.rail_button.click()
    if 'focus' in transient:
        shell.set_focus(True)
    if 'maximise' in transient:
        shell.toggle_outer()
    window.reset_layout_action.trigger()
    settle()
    assert window.rail_panel.isVisibleTo(window)
    assert not shell.focused and not shell.outer_maximised
    assert not shell.inspector.collapsed
    assert settings.value(RAIL_KEY, False, type=bool)
    window.close()
    assert make().rail_panel.isVisible()


@pytest.mark.parametrize('hidden', [False, True])
def test_focus_restores_visibility_without_overwriting_preference(viewer, hidden):
    make, settings = viewer
    window = make()
    shell = window.review_shell
    if hidden:
        shell.rail_button.click()
    shell.set_focus(True)
    settle()
    assert shell.rail.isHidden()
    assert shell.rail_strip.isVisibleTo(window)
    # A temporary unfold in Focus must not replace the normal preference.
    shell.rail_expand_button.click()
    shell.set_focus(False)
    settle()
    assert shell.rail.isHidden() == hidden
    assert settings.contains(RAIL_KEY) == hidden
    assert settings.value(RAIL_KEY, True, type=bool) == (not hidden)
    shell.set_focus(True)
    window.close()
    second = make()
    assert second.review_shell.focused and second.rail_panel.isHidden()
    second.review_shell.set_focus(False)
    assert second.rail_panel.isHidden() == hidden


@pytest.mark.parametrize('hidden', [False, True])
def test_opening_runs_and_sessions_preserves_explicit_rail_choice(viewer, tmp_path, hidden):
    make, settings = viewer
    window = make()
    shell = window.review_shell
    if hidden:
        shell.rail_button.click()
    shell.toggle_outer()
    window.open_paths([str(SYNTHETIC_PB)], synchronous=True)
    settle()
    assert window.analysis is not None
    assert not shell.outer_maximised
    assert shell.rail.isHidden() == hidden
    saved = window.save_session_as(tmp_path / 'rail-session.filament')
    assert saved is not None
    shell.toggle_outer()
    assert window.new_session()
    settle()
    assert not shell.outer_maximised
    assert shell.rail.isHidden() == hidden
    shell.toggle_outer()
    assert window.open_session(saved, synchronous=True)
    settle()
    assert window.analysis is not None and not shell.outer_maximised
    assert shell.rail.isHidden() == hidden
    assert settings.contains(RAIL_KEY) == hidden


def test_1512_by_945_fits_rail_plots_and_expanded_inspector(viewer):
    make, _settings = viewer
    window = make()
    window.open_paths([str(SYNTHETIC_PB)], synchronous=True)
    shell = window.review_shell
    shell.splitter.setSizes([940, 430])
    # Exercise the existing width adaptation when resizing with an open rail.
    window.resize(1440, 900)
    window.resize(1512, 945)
    settle()
    assert window.size() == QtCore.QSize(1512, 945)
    assert not shell.inspector.collapsed
    rectangles = []
    for panel in (shell.rail, shell.centre, shell.inspector):
        assert panel.isVisibleTo(window)
        bounds = QtCore.QRect(panel.mapTo(window, QtCore.QPoint()), panel.size())
        assert window.rect().contains(bounds)
        assert all(not bounds.intersects(other) for other in rectangles)
        rectangles.append(bounds)
    assert shell.centre.width() >= shell.panel_size.minimum.width()
    assert shell.inspector.panel_size.minimum.width() <= shell.inspector.width() <= shell.inspector.maximum
    assert window.inspector_panel.width() <= shell.inspector.width()
    wall = window.plot_wall
    assert not wall.horizontalScrollBar().isVisible()
    assert wall.container.width() <= wall.viewport().width()
    for plot in wall.plots:
        assert plot.width() >= 250
        assert plot.geometry().right() <= wall.container.width()


def test_classic_reset_and_opening_restore_rail_after_distributions(viewer, tmp_path):
    make, _settings = viewer
    window = make(layout='classic')
    assert window.rail_panel.isVisibleTo(window)
    window.open_paths([str(SYNTHETIC_PB)], synchronous=True)
    window.set_plot_mode('distributions')
    assert window.rail_panel.isHidden()
    window.reset_layout_action.trigger()
    settle()
    assert window.rail_panel.isVisibleTo(window)
    window.set_plot_mode('distributions')
    window.open_paths([str(SYNTHETIC_U)], synchronous=True)
    settle()
    assert window.rail_panel.isVisibleTo(window)
    saved = window.save_session_as(tmp_path / 'classic-rail.filament')
    assert saved is not None
    window.set_plot_mode('distributions')
    assert window.open_session(saved, synchronous=True)
    settle()
    assert window.rail_panel.isVisibleTo(window)
    window.set_plot_mode('distributions')
    assert window.new_session()
    settle()
    assert window.rail_panel.isVisibleTo(window)
