"""Account-window persistence notices and stable header slots, with fake stores."""
import sys
import threading
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from test_account_state import status, wait_for  # noqa: F401
from test_card_layout import rect, settle, viewer, visible_account  # noqa: F401

from rawtims import upbdb
from rawtims_gui.database_dialog import ConnectDialog


@pytest.mark.parametrize('persistence', ['saved', 'memory', 'unavailable'])
def test_account_window_sign_in_notice_and_sign_out_use_normal_store(status, monkeypatch, persistence):
    s = status
    store = upbdb.TokenStore()
    server = 'https://synthetic.invalid'
    store.memory[server] = 'synthetic'
    reads = []

    def get_password(*_args):
        reads.append(threading.get_ident())
        if persistence == 'unavailable':
            raise RuntimeError('Synthetic keychain unavailable')
        return 'synthetic' if persistence == 'saved' else None

    monkeypatch.setitem(sys.modules, 'keyring', SimpleNamespace(
        get_password=get_password, delete_password=lambda *_: None))

    def client(address, **kwargs):
        candidate = s.client(address, **kwargs)
        candidate.tokens = store
        return candidate

    dialog = ConnectDialog(server, s.window, client_factory=client, account_only=True)
    adopted = QtTest.QSignalSpy(dialog.accountChecked)
    finished = QtTest.QSignalSpy(dialog.workFinished)
    assert reads == [] and s.calls == []
    dialog.connect_database()
    wait_for(lambda: finished.count() == 1)
    assert dialog.account_status == ('signed_in', 'Example User')
    assert dialog.result() != QtWidgets.QDialog.Accepted  # State/notice remain in view.
    assert adopted.count() == 1 and adopted.at(0)[0] is dialog.client
    assert dialog.session_label.isHidden() == (persistence == 'saved')
    assert dialog.session_label.text() == 'This sign-in lasts until the app closes.'
    assert reads and all(thread != threading.get_ident() for thread in reads)
    dialog.sign_out()
    wait_for(lambda: finished.count() == 2)
    assert dialog.account_status == ('signed_out', '')
    assert adopted.count() == 2 and adopted.at(1)[0] is None
    assert store.get(server) is None and dialog.session_label.isHidden()
    dialog.close()


@pytest.mark.parametrize('size', [(1024, 640), (1512, 945)])
def test_uncached_checking_name_does_not_move_version_or_collapse(viewer, size):
    window = viewer()
    window.resize(*size)
    shell = window.review_shell
    for state, name in [('checking', ''), ('signed_in', 'Synthetic Account ' + 'X' * 27),
                        ('offline', 'Synthetic Account ' + 'X' * 27), ('expired', '')]:
        window.account_button.set_account(state, name=name)
        settle()
        visible_account(window)
        positions = (rect(window.check_updates_button, window), rect(shell.inspector.button, window))
        if state == 'checking':
            initial = positions
        else:
            assert positions == initial


def test_shared_button_uses_application_palette_across_themes_and_reparenting(viewer):
    window = viewer()
    for theme in ('light', 'dark', 'light'):
        window.set_theme(theme)
        for compact in (False, True, False):
            window.review_shell.inspector.set_collapsed(compact, animate=False)
            settle()
            expected = QtWidgets.QApplication.palette()
            palette = window.account_button.palette()
            assert palette.color(QtGui.QPalette.Window) == expected.color(QtGui.QPalette.Window)
            assert palette.color(QtGui.QPalette.Window).alpha() == 255
            assert palette.color(QtGui.QPalette.ButtonText) == expected.color(QtGui.QPalette.ButtonText)


def test_opening_account_waits_for_startup_probe_and_adopts_only_its_own_result(status, viewer, monkeypatch):
    from rawtims_gui import export_panel
    s = status
    window = viewer()
    server = 'https://synthetic.invalid'
    window.settings.setValue('database/server', server)
    s.response.release = threading.Event()
    dialogs = []

    def account_dialog(*args, **kwargs):
        dialog = ConnectDialog(*args, client_factory=s.client, **kwargs)
        dialog.workFinished.connect(dialog.reject)
        QtCore.QTimer.singleShot(3000, dialog, dialog.reject)
        dialogs.append(dialog)
        return dialog

    monkeypatch.setattr(export_panel, 'ConnectDialog', account_dialog)
    window.account_state.start()
    wait_for(lambda: len(s.calls) == 1)
    assert window.account_state.worker is not None
    QtCore.QTimer.singleShot(30, window, s.response.release.set)
    window.account_button.click()
    wait_for(lambda: window.account_state.worker is None)
    assert len(dialogs) == 1 and dialogs[0].account_status == ('signed_in', 'Example User')
    assert len(s.calls) == 2  # One startup check, then one account-window check.
    assert window.export_panel.database_client is dialogs[0].client
    assert window.account_button.state == 'signed_in'
