"""Card geometry and command reachability, independent of shared widget pixels."""
import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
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
    for control in (window.account_button, window.check_updates_button):
        parent = control.parentWidget()
        while parent is not window:
            assert parent.rect().contains(rect(control, parent))
            parent = parent.parentWidget()


@pytest.mark.parametrize('size', [(1512, 945), (1440, 900), (1280, 800), (1024, 640)])
def test_cards_share_top_fill_height_and_commands_stay_reachable(viewer, size):
    window = viewer()
    window.resize(*size)
    window.account_button.set_account('offline', name='Synthetic Example With A Very Long Account Name',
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
    assert window.undo_button.isEnabled() == window.undo_action.isEnabled()
    assert window.redo_button.isEnabled() == window.redo_action.isEnabled()
    for button, action in ((window.undo_button, window.undo_action), (window.redo_button, window.redo_action)):
        assert action.shortcut().toString(QtGui.QKeySequence.NativeText) in button.toolTip()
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


def test_long_account_fits_narrow_inspector_without_moving_essential_controls(viewer):
    window = viewer()
    window.resize(1024, 640)
    shell = window.review_shell
    shell.splitter.setSizes([shell.splitter.width() - 240, 240])
    name = 'Synthetic Account ' + 'X' * 27
    assert len(name) == 45
    for state in ('checking', 'signed_in', 'offline'):
        window.account_button.set_account(state, name=name, server='https://synthetic.invalid')
        settle()
        visible_account(window)
        assert window.size() == QtCore.QSize(1024, 640)
        header = shell.inspector.header
        for control in (window.account_button, window.check_updates_button, shell.inspector.button):
            assert header.rect().contains(rect(control, header))
        assert not rect(shell.inspector.button, header).intersects(rect(window.update_controls, header))
        assert window.account_button.width() < window.account_button.sizeHint().width()
        assert window.account_button.width() <= window.account_button.maximumWidth()
        positions = (rect(window.check_updates_button, header), rect(shell.inspector.button, header))
        if state == 'checking':
            initial = positions
        else:
            assert positions == initial
    shell.inspector.set_collapsed(True, animate=False)
    visible_account(window)
    assert window.account_button.width() == 26
    shell.inspector.set_collapsed(False, animate=False)
    window.resize(1512, 945)
    settle()
    shell.splitter.setSizes([shell.splitter.width() - 430, 430])
    settle()
    visible_account(window)
    assert window.account_button.width() == window.account_button.sizeHint().width()


def test_card_theme_hooks_and_shared_action_sync(viewer):
    window = viewer()
    shell = window.review_shell
    window.set_reduction_mode('pb_composition')
    for widget, name in ((shell.header, 'CentreCardHeader'),
                         (shell.inspector.header, 'InspectorCardHeader'),
                         (window.pb_composition.header, 'PbCompositionHeader')):
        assert widget.objectName() == name and widget.property('cardHeader') is True
    window.set_reduction_mode('idtims')
    assert shell.picker.objectName() == 'RunPicker'
    assert shell.picker.property('cardTitlePicker') is True
    for widget in (window.function_button, shell.options_button, shell.toolbar.overflow):
        assert widget.property('headerMenu') is True
        assert not widget.styleSheet()
    assert shell.rail_button.property('quietCollapse') is True
    assert shell.rail_button.objectName() == 'RailCollapseButton'
    assert shell.rail_strip.objectName() == 'RailCollapsedStrip'
    assert window.check_updates_button.objectName() == 'CheckUpdatesButton'
    for widget in shell.inspector.tabs.findChildren(QtWidgets.QToolButton):
        assert widget.property('collapsedTab') is True
        assert not widget.styleSheet()
    shell.inspector.set_collapsed(True, animate=False)
    assert shell.inspector.objectName() == 'InspectorCollapsedStrip'
    shell.inspector.set_collapsed(False, animate=False)
    assert shell.inspector.objectName() != 'InspectorCollapsedStrip'
    from rawtims_gui.header_controls import HeaderIconButton
    action = QtGui.QAction('Synthetic action', window)
    action.setShortcut('Ctrl+Z')
    button = HeaderIconButton('undo', 'Undo', action=action, parent=window)
    triggered = QtTest.QSignalSpy(action.triggered)
    button.click()
    assert triggered.count() == 1
    action.setEnabled(False)
    assert not button.isEnabled()
    button.click()
    assert triggered.count() == 1
    action.setEnabled(True)
    action.setCheckable(True)
    action.setChecked(True)
    action.setText('Changed action title')
    assert button.isEnabled() and button.isChecked()
    assert button.text() == '' and button.toolButtonStyle() == QtCore.Qt.ToolButtonIconOnly


def test_account_button_opens_account_window_and_connection_route_stays(viewer, monkeypatch):
    from rawtims_gui.database_dialog import ConnectDialog
    window = viewer()
    seen = []
    def inspect(dialog):
        seen.append((dialog.windowTitle(), dialog.connect_button.isHidden(), dialog.cache_button.isHidden()))
        dialog.reject()
        return QtWidgets.QDialog.Rejected
    monkeypatch.setattr(ConnectDialog, 'exec', inspect)
    for state in window.account_button.STATES:
        window.account_state._set(state, 'Synthetic Account', 'https://synthetic.invalid')
        window.account_button.click()
        assert seen[-1] == ('Account', True, True)
    window.export_panel.connect_database()
    assert seen[-1] == ('Database connection', False, False)
    assert not window.account_state.started
