"""Sign-in status uses fake transports and stores; no sockets or keychain."""
import threading
import time
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtTest, QtWidgets

from rawtims import upbdb
from rawtims_gui.account_button import AccountButton
from rawtims_gui.account_state import AccountStateController
from rawtims_gui.studio.theme import build_application


class Panel(QtCore.QObject):
    databaseStateChanged = QtCore.Signal()
    databaseInteractionStarted = QtCore.Signal()
    databaseInteractionFinished = QtCore.Signal()
    database_client = None
    _database_dialog = None

    def _refresh_database(self):
        self.databaseStateChanged.emit()

    def connect_database(self):
        self.clicked = True


class Tokens:
    def __init__(self):
        self.token = 'synthetic'
        self.read_threads, self.writes = [], []

    def get(self, server):
        self.read_threads.append(threading.get_ident())
        return self.token

    def set(self, *args):
        self.writes.append(('set', args))

    def delete(self, *args):
        self.writes.append(('delete', args))
        self.token = None


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate() and time.monotonic() < deadline:
        QtTest.QTest.qWait(10)
    assert predicate()


@pytest.fixture
def status(tmp_path, monkeypatch):
    build_application(['account-test'])
    window = QtWidgets.QWidget()
    window.settings = QtCore.QSettings(str(tmp_path / 'status.ini'), QtCore.QSettings.IniFormat)
    window.settings.setValue('database/server', 'https://synthetic.invalid')
    window.export_panel = Panel(window)
    tokens = Tokens()
    calls, request_threads = [], []
    response = SimpleNamespace(status=200, release=None)

    def transport(method, url, headers, body):
        calls.append((method, url))
        request_threads.append(threading.get_ident())
        if response.release:
            response.release.wait(5)
        if response.status == 'offline':
            raise upbdb.ConnectionFailed('synthetic offline')
        if response.status == 'timeout':
            raise TimeoutError('synthetic timeout')
        return upbdb.Response(response.status, {}, {'username': 'example', 'display_name': 'Example User'})

    original = upbdb.Client
    def client(server, **kwargs):
        return original(server, cache_dir=tmp_path / 'cache', transport=transport, **kwargs)
    monkeypatch.setattr(upbdb, 'TOKENS', tokens)
    monkeypatch.setattr(upbdb, 'Client', client)
    controller = AccountStateController(window)
    button = AccountButton(window)
    controller.register(button)
    yield SimpleNamespace(window=window, panel=window.export_panel, controller=controller,
                          tokens=tokens, calls=calls, response=response, button=button,
                          request_threads=request_threads, client=client)
    if response.release:
        response.release.set()
    controller.stop()
    wait_for(lambda: controller.worker is None)
    window.deleteLater()


def test_constructor_is_passive_and_click_uses_export_connection(status):
    s = status
    assert s.controller.state == 'signed_out'
    assert not s.calls and not s.tokens.read_threads and not s.controller.timer.isActive()
    s.button.click()
    assert s.panel.clicked
    s.panel.database_client = s.client('https://synthetic.invalid')
    s.panel.database_client.account = {'username': 'example'}
    s.panel._refresh_database()
    assert s.controller.state == 'signed_in' and s.controller.name == 'example'
    assert not s.calls and not s.tokens.read_threads


@pytest.mark.parametrize(('outcome', 'expected'), [(200, 'signed_in'), (401, 'expired'),
                                                  (500, 'offline'), (503, 'offline'),
                                                  ('offline', 'offline'), ('timeout', 'offline'),
                                                  ('no-token', 'signed_out')])
def test_probe_states_normal_token_policy_and_worker_thread(status, outcome, expected):
    s = status
    cached = s.client('https://synthetic.invalid')
    cached._set_account({'username': 'cached', 'display_name': 'Cached Example'})
    if outcome == 'no-token':
        s.tokens.token = None
    else:
        s.response.status = outcome
    s.controller.start()
    assert s.controller.state == 'checking'
    wait_for(lambda: s.controller.worker is None)
    assert s.controller.state == expected
    assert s.button.state == expected
    if outcome == 401:
        assert s.tokens.writes == [('delete', ('https://synthetic.invalid',))]
        assert s.tokens.token is None
    else:
        assert not s.tokens.writes
        assert s.tokens.token == (None if outcome == 'no-token' else 'synthetic')
    assert all(t != threading.get_ident() for t in s.tokens.read_threads + s.request_threads)
    if expected == 'signed_in':
        assert s.panel.database_client.tokens is s.tokens
        assert s.controller.name == 'Example User'
        assert s.calls == [('GET', 'https://synthetic.invalid/v1/accounts/me')]
    else:
        assert s.panel.database_client is None
    if expected == 'offline':
        assert s.controller.name == 'Cached Example'


@pytest.mark.parametrize('change', ['sign-in', 'sign-out', 'server', 'dialog', 'close'])
def test_late_result_cannot_override_user_or_closed_window(status, change):
    s = status
    s.response.release = threading.Event()
    if change == 'sign-out':
        s.panel.database_client = s.client('https://synthetic.invalid')
        s.panel.database_client.account = {'username': 'existing-example'}
        s.controller.sync()
    s.controller.start()
    wait_for(lambda: bool(s.calls))
    if change == 'sign-in':
        s.panel.databaseInteractionStarted.emit()
        s.panel.database_client = s.client('https://synthetic.invalid')
        s.panel.database_client.account = {'username': 'new-example'}
        s.panel.databaseInteractionFinished.emit()
    elif change == 'sign-out':
        s.panel.databaseInteractionStarted.emit()
        s.panel.database_client = None
        s.panel.databaseInteractionFinished.emit()
    elif change == 'server':
        s.window.settings.setValue('database/server', 'https://other.invalid')
    elif change == 'dialog':
        s.panel._database_dialog = QtWidgets.QDialog(s.window)
        s.panel._database_dialog.show()
    else:
        s.controller.stop()
    s.response.release.set()
    wait_for(lambda: s.controller.worker is None)
    assert s.panel.database_client is None if change != 'sign-in' else s.controller.name == 'new-example'
    if change == 'sign-out':
        assert s.controller.state == 'signed_out'


def test_rechecks_throttled_serial_and_report_adopted_offline_or_expired(status):
    s = status
    s.controller.start()
    s.controller.check()
    wait_for(lambda: s.controller.worker is None)
    adopted = s.panel.database_client
    assert len(s.calls) == 1
    s.controller._active(QtCore.Qt.ApplicationActive)
    assert len(s.calls) == 1
    s.response.status = 'offline'
    s.controller.last_check -= 61
    s.controller._active(QtCore.Qt.ApplicationActive)
    wait_for(lambda: s.controller.worker is None)
    assert s.controller.state == 'offline' and s.panel.database_client is adopted
    s.controller.last_check -= 61
    s.response.status = 401
    s.controller._offline_tick()
    wait_for(lambda: s.controller.worker is None)
    assert s.controller.state == 'expired'
    assert s.tokens.writes == [('delete', ('https://synthetic.invalid',))]
    assert s.tokens.token is None
    s.panel.databaseInteractionStarted.emit()
    s.panel.database_client = None
    s.panel.databaseInteractionFinished.emit()
    assert s.controller.state == 'signed_out'


def test_no_configured_server_never_reads_tokens(status):
    s = status
    s.window.settings.remove('database/server')
    s.controller.start()
    assert s.controller.state == 'signed_out'
    assert not s.tokens.read_threads and not s.calls


def test_malformed_saved_server_opens_signed_out(status):
    s = status
    s.window.settings.setValue('database/server', '://broken server')
    s.window.show()
    s.controller.start()
    assert s.window.isVisible()
    assert s.controller.state == s.button.state == 'signed_out'
    assert s.controller.worker is None
    assert not s.calls and not s.tokens.read_threads


@pytest.mark.parametrize('known', ['signed_in', 'offline', 'expired', 'signed_out'])
def test_recheck_retains_last_known_state_while_transport_is_blocked(status, known):
    s = status
    s.controller.start()
    wait_for(lambda: s.controller.worker is None)
    s.controller._set(known, 'Example User' if known != 'signed_out' else '', s.controller.server)
    s.controller.last_check -= 61
    s.response.release = threading.Event()
    before = len(s.calls)
    s.controller.check()
    wait_for(lambda: len(s.calls) > before)
    # A signed-out state with the cached identity is the one recheck that
    # deliberately displays Checking; all known signed-in outcomes stay put.
    assert s.button.state == ('checking' if known == 'signed_out' else known)
    s.response.release.set()
    wait_for(lambda: s.controller.worker is None)


def test_known_signed_out_without_cached_identity_does_not_flash_checking(status):
    s = status
    s.tokens.token = None
    s.controller.start()
    wait_for(lambda: s.controller.worker is None)
    s.controller.last_check -= 61
    s.controller.check()
    assert s.controller.state == 'signed_out'


def test_hung_transport_does_not_delay_close_or_application_teardown(tmp_path):
    import os
    import subprocess
    import sys
    import textwrap
    script = textwrap.dedent("""
        import gc, sys, threading
        from pathlib import Path
        from PySide6 import QtCore, QtWidgets
        import shiboken6
        from rawtims import upbdb
        from rawtims_gui import main as gui
        from rawtims_gui.studio.theme import build_application
        app = build_application(['daemon-account-test'])
        root = Path(sys.argv[1])
        settings = QtCore.QSettings(str(root / 'settings.ini'), QtCore.QSettings.IniFormat)
        settings.setValue('database/server', 'https://synthetic.invalid')
        gui.app_settings = lambda: settings
        entered, blocked = threading.Event(), threading.Event()
        class Tokens:
            def get(self, server): return 'synthetic'
        def transport(*args):
            entered.set()
            blocked.wait()
        original = upbdb.Client
        upbdb.Client = lambda server, **kw: original(server, cache_dir=root / 'cache',
            transport=transport, token_store=Tokens(), **kw)
        window = gui.MainWindow(restore_geometry=False)
        window.account_state.start()
        assert entered.wait(5)
        print('ready', flush=True)
        sys.stdin.readline()
        assert window.close()
        app.quit()
        shiboken6.delete(window)
        shiboken6.delete(app)
        gc.collect()
    """)
    process = subprocess.Popen([sys.executable, '-c', script, str(tmp_path)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'})
    try:
        assert process.stdout.readline().strip() == 'ready'
        start = time.monotonic()
        _, errors = process.communicate('\n', timeout=1)
        assert process.returncode == 0, errors
        assert time.monotonic() - start < 1
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def test_window_opened_during_first_check_does_not_leave_checking(status):
    s = status
    s.response.release = threading.Event()
    s.controller.start()
    wait_for(lambda: s.calls)
    assert s.controller.state == 'checking'
    s.panel.databaseInteractionStarted.emit()
    s.response.release.set()
    wait_for(lambda: s.controller.worker is None)
    assert s.controller.state == 'checking'
    s.panel.databaseInteractionFinished.emit()
    wait_for(lambda: s.controller.state == 'signed_in')
