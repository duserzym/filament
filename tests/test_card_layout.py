"""Card geometry and command reachability, independent of shared widget pixels."""
import pytest
from PySide6 import QtCore, QtWidgets
from reader_fixtures import SYNTHETIC_PB

from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application


def settle():
    for _ in range(8):
        QtWidgets.QApplication.processEvents()


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    build_application(['cards-test'])
    settings = QtCore.QSettings(str(tmp_path / 'cards.ini'), QtCore.QSettings.IniFormat)
    monkeypatch.setattr(gui, 'app_settings', lambda: settings)
    windows = []
    def make(layout='wall'):
        window = gui.MainWindow(restore_geometry=False, layout=layout)
        windows.append(window)
        window.open_paths([str(SYNTHETIC_PB)], synchronous=True)
        window.show()
        settle()
        return window
    yield make
    for window in windows:
        window.unsaved_prompt = lambda _: 'discard'
        window.close()
        window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


def rect(widget, parent):
    return QtCore.QRect(widget.mapTo(parent, QtCore.QPoint()), widget.size())


def visible_account(window):
    settle()
    assert window.account_button.isVisibleTo(window)
    assert window.rect().contains(rect(window.account_button, window))
    assert window.check_updates_button.isVisibleTo(window)
    assert window.rect().contains(rect(window.check_updates_button, window))
    assert not rect(window.account_button, window).intersects(rect(window.check_updates_button, window))


@pytest.mark.parametrize('size', [(1512, 945), (1440, 900), (1280, 800), (1024, 640)])
def test_cards_share_top_fill_height_and_commands_stay_reachable(viewer, size):
    window = viewer()
    window.resize(*size)
    window.account_button.set_account_state('offline', name='Synthetic Example With A Very Long Account Name',
                                             server='https://synthetic.invalid')
    settle()
    shell = window.review_shell
    cards = [rect(w, shell) for w in (shell.rail, shell.centre, shell.inspector)]
    assert len({r.top() for r in cards}) == 1
    assert cards[0].top() == 0  # No toolbar or reserved strip above the cards.
    assert len({r.bottom() for r in cards}) == 1
    assert cards[0].bottom() == shell.height() - 1
    assert shell.centre.isAncestorOf(shell.toolbar)
    assert shell.header.height() == shell.inspector.header.height() == 34
    assert shell.header.mapTo(window, QtCore.QPoint()).y() == shell.inspector.header.mapTo(window, QtCore.QPoint()).y()
    assert rect(shell.rail_button, shell.rail).bottom() >= shell.rail.height() - 25
    for widget, menu, _, _ in shell.toolbar.entries:
        if menu.menuAction().isVisible():
            assert menu.menuAction() in shell.more_menu.actions()
            assert shell.toolbar.overflow.isVisibleTo(window)
        else:
            assert widget.isVisibleTo(window)
            assert shell.toolbar.rect().contains(rect(widget, shell.toolbar))
    for action in (window.open_files_action, window.open_folder_action, window.save_action,
                   window.reset_analysis_action):
        assert action in shell.more_menu.actions()
    assert shell.focus_action.shortcut().toString() == 'Ctrl+Shift+F'
    assert shell.max_action.shortcut().toString() == 'Ctrl+Shift+Return'
    assert shell.inspector_action.shortcut().toString() == 'Ctrl+Shift+I'
    assert window.undo_button.defaultAction() is window.undo_action
    assert window.redo_button.defaultAction() is window.redo_action
    visible_account(window)
    shell.toggle_rail()
    shell.inspector.set_collapsed(True, animate=False)
    visible_account(window)
    assert shell.rail_strip.isVisibleTo(window) and shell.inspector.width() == 30
    shell.set_focus(True)
    visible_account(window)
    shell.toggle_outer()
    visible_account(window)
    assert shell.header.isAncestorOf(window.account_button)
    assert shell.header.isVisibleTo(window)
    shell.restore()
    visible_account(window)
    assert shell.inspector.isAncestorOf(window.account_button)
    shell.toggle_card(window.plot_wall.cards[0])
    visible_account(window)
    shell.restore_all()
    shell.set_focus(False)
    assert shell.rail_strip.isVisibleTo(window)  # Hidden before Focus stays unfoldable.
    window.set_reduction_mode('pb_composition')
    visible_account(window)
    assert window.pb_composition.header.isAncestorOf(window.account_button)
    shell.toggle_outer()
    visible_account(window)
    assert window.pb_composition.header.isAncestorOf(window.account_button)
    shell.restore_all()
    shell.inspector_action.trigger()
    visible_account(window)
    shell.inspector_action.trigger()
    shell.set_focus(True)
    visible_account(window)
    shell.set_focus(False)
    window.set_reduction_mode('idtims')
    visible_account(window)
    assert shell.inspector.isAncestorOf(window.account_button)


def test_classic_and_composition_keep_account_beside_update(viewer):
    window = viewer('classic')
    window.resize(1024, 640)
    visible_account(window)
    window.set_reduction_mode('pb_composition')
    visible_account(window)
    window.set_reduction_mode('idtims')
    visible_account(window)
    assert not window.account_state.started
