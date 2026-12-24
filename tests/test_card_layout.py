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
    assert shell.header.height() == shell.inspector.header.height() == 40
    assert shell.header.mapTo(window, QtCore.QPoint()).y() == shell.inspector.header.mapTo(window, QtCore.QPoint()).y()
    assert rect(shell.rail_button, shell.rail).bottom() >= shell.rail.height() - 25
    for widget, menu, _, _ in shell.toolbar.entries:
        if widget is shell.restore_button:
            assert not widget.isVisibleTo(window)
            continue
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
    assert shell.rail_strip.isVisibleTo(window) and shell.inspector.width() == 40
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
    for widget in (window.function_button, shell.options_button):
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


@pytest.mark.parametrize('state', ['signed_out', 'checking', 'signed_in', 'expired', 'offline'])
@pytest.mark.parametrize('connected', [False, True])
def test_account_button_opens_unchanged_connection_window_and_cancel_is_passive(viewer, monkeypatch, state, connected):
    from rawtims import upbdb
    from rawtims_gui.database_dialog import ConnectDialog
    window = viewer()
    window.settings.setValue('database/server', 'https://synthetic.invalid')
    if connected:
        client = upbdb.Client('https://synthetic.invalid')
        client.account = {'username': 'synthetic'}
        window.export_panel.database_client = client
    window.account_state.sync()
    window.account_state._set(state, 'Synthetic Account', 'https://synthetic.invalid')
    snapshot = (window.account_state.state, window.account_state.name, window.account_state.server)
    settings = {key: window.settings.value(key) for key in window.settings.allKeys()}
    before = window.export_panel.database_client
    seen = []
    def inspect(dialog):
        seen.append((dialog.windowTitle(), dialog.connect_button.isHidden(), dialog.cache_button.isHidden()))
        dialog.reject()
        return QtWidgets.QDialog.Rejected
    monkeypatch.setattr(ConnectDialog, 'exec', inspect)
    window.account_button.click()
    assert seen == [('Database connection', False, False)]
    assert window.export_panel.database_client is before
    assert (window.account_state.state, window.account_state.name, window.account_state.server) == snapshot
    assert {key: window.settings.value(key) for key in window.settings.allKeys()} == settings
    assert not window.account_state.started


@pytest.mark.parametrize('size', [(1512, 945), (1440, 900), (1280, 800), (1024, 640)])
def test_view_switch_remains_visible_and_headers_have_uniform_controls(viewer, size):
    window = viewer()
    window.resize(*size)
    settle()
    shell = window.review_shell
    assert window.mode_bar.isVisibleTo(window)
    assert shell.toolbar.isAncestorOf(window.mode_bar)
    assert window.mode_bar.parentWidget() is shell.toolbar
    assert shell.toolbar.rect().contains(rect(window.mode_bar, shell.toolbar))
    assert window.mode_bar.height() == 28
    for button in window.mode_buttons.values():
        assert button.height() == 24
        assert button.width() >= button.fontMetrics().horizontalAdvance(button.text()) + 12
        assert window.mode_bar.rect().contains(rect(button, window.mode_bar))
    for control in (shell.picker, window.function_button, shell.options_button,
                    window.undo_button, window.redo_button, shell.info_button,
                    shell.focus_button, shell.toolbar.overflow):
        assert control.height() == 28
    assert window.function_button.font() == shell.options_button.font()
    for element in ('U', 'Pb'):
        shell.picker.clear()
        shell.picker.addItem('SYNTHETIC extremely long sample identity z1 · ' + element)
        for width in (70, 100, 220):
            text = shell.picker.visible_text(width)
            assert text.endswith(' · ' + element)
            assert shell.picker.fontMetrics().horizontalAdvance(text) <= width
            assert '…' in text
    assert shell.picker.maximumWidth() == 260
    assert not shell.rail_button.styleSheet()
    assert shell.toolbar.overflow.property('headerIcon') is True


def test_import_hides_only_run_controls_and_shortcuts_remain(viewer):
    window = viewer()
    shell = window.review_shell
    window._workflow_step_changed(0)
    settle()
    assert shell.context_title.isVisibleTo(window)
    for widget in (shell.picker, window.mode_bar, window.function_button, shell.options_button,
                   window.undo_button, window.redo_button, shell.info_button):
        assert not widget.isVisibleTo(window)
    assert shell.focus_button.isVisibleTo(window) and shell.toolbar.overflow.isVisibleTo(window)
    window.mode_actions['table'].trigger()
    assert window.plot_mode == 'table'
    assert window.centre_stack.currentWidget() is window.import_page
    window.centre_stack.setCurrentWidget(window.review_page)
    settle()
    assert window.mode_bar.isVisibleTo(window)
    assert not shell.context_title.isVisibleTo(window)


def test_collapsed_strips_match_geometry_and_restore_uses_existing_state(viewer):
    window = viewer()
    shell = window.review_shell
    shell.set_focus(True)
    settle()
    left, right = shell.rail_strip, shell.inspector
    assert left.width() == right.width() == 40
    assert shell.picker.width() == 260
    assert rect(left, shell).top() == rect(right, shell).top()
    assert left.height() == right.height()
    from rawtims_gui.studio.theme import apply_theme
    for theme in ('dark', 'light'):
        apply_theme(QtWidgets.QApplication.instance(), theme)
        settle()
        assert rect(shell.rail_expand_button, shell).top() == rect(right.button, shell).top()
    for control in right.findChildren(QtWidgets.QToolButton):
        if control.isVisibleTo(window):
            assert right.rect().contains(rect(control, right))
            assert abs(rect(control, right).center().x() - right.rect().center().x()) <= 1
    controls = [right.button, window.account_button, window.check_updates_button,
                *right.tabs.findChildren(QtWidgets.QToolButton)]
    for before, after in zip(controls, controls[1:]):
        assert rect(after, right).top() - rect(before, right).bottom() - 1 == 6
    shell.toggle_outer()
    settle()
    assert shell.restore_button.isVisibleTo(window) and shell.restore_button.isChecked()
    assert shell.status_divider.isVisibleTo(window)
    shell.restore_button.click()
    settle()
    assert not shell.outer_maximised
    assert not shell.restore_button.isVisibleTo(window)
    assert not shell.status_divider.isVisibleTo(window)
    shell.toggle_card(window.plot_wall.cards[0])
    settle()
    shell.restore_button.click()
    settle()
    assert not shell.outer_maximised
    assert window.plot_wall.maximised is None


def test_initial_window_does_not_focus_a_control(viewer):
    window = viewer()
    assert QtWidgets.QApplication.focusWidget() in (None, window)


def test_account_label_contrast_follows_live_theme(viewer):
    from rawtims_gui.studio.theme import apply_theme
    window = viewer()
    button = window.account_button
    button.set_account('signed_in', name='Synthetic Account')
    for mode in ('light', 'dark', 'light', 'dark'):
        apply_theme(QtWidgets.QApplication.instance(), mode)
        settle()
        palette = button._app_palette()
        assert button._is_dark(palette) == (mode == 'dark')
        # Measure pixels in the name region, excluding the status dot, to
        # verify the actual painted label as well as its palette inputs.
        image = button.grab().toImage()
        pixels = [image.pixelColor(x, y) for x in range(12, image.width() - 22)
                  for y in range(7, image.height() - 7)]
        if mode == 'light':
            assert sum(c.lightnessF() < .35 for c in pixels) > 10
        else:
            assert sum(c.lightnessF() > .7 for c in pixels) > 10
    apply_theme(QtWidgets.QApplication.instance(), 'light')
