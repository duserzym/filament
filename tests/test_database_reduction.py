"""Offscreen tests use invented evidence and in-process transports only."""
import time
from urllib.parse import urlencode

import pytest

pytest.importorskip('PySide6')
from PySide6 import QtCore, QtGui
from test_upbdb_reduction import Tokens, outputs, setup_fraction
from upbdb_fake import AUTHOR, BATCH, FRACTION, LAB, FakeServer

from rawtims.upbdb import Client
from rawtims.upbdb_workflow import scan_folders, suggest_runs
from rawtims_gui.database_reduction import (
    AttachDialog,
    LinkEvents,
    OpenDialog,
    PublishDialog,
    SelectRunsDialog,
)
from rawtims_gui.main import MainWindow, parse_arguments
from rawtims_gui.studio.theme import build_application


@pytest.fixture
def window(tmp_path, qt_settings_folder):
    app = build_application(['test'], theme_mode='light')
    window = MainWindow(restore_geometry=False)
    window.unsaved_prompt = lambda _reason: 'discard'
    window.settings.setValue('database/lab_id', LAB)
    server = FakeServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    client.use_token()
    window.export_panel.database_client = client
    window.resize(1280, 800)
    window.show()
    app.processEvents()
    yield window, client, server, app
    QtCore.QThreadPool.globalInstance().waitForDone(5000)
    window.close()
    window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


def finish(dialog, app):
    deadline = time.monotonic() + 5
    while dialog.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    app.processEvents()
    assert not dialog.busy, dialog.message.text()


def test_attach_confirmation_and_compact_dialog(window, tmp_path):
    win, client, server, app = window
    dialog = AttachDialog(client, win)
    dialog.show_rows(suggest_runs(client, LAB, scan_folders([outputs(tmp_path)])))
    dialog.show()
    app.processEvents()
    assert dialog.width() <= 1120 and dialog.height() <= 640
    assert all(dialog.table.item(i, 0).checkState() == QtCore.Qt.CheckState.Unchecked for i in range(2))
    dialog.attach()
    assert not server.acquisitions
    dialog.confirm_unique()
    dialog.attach()
    finish(dialog, app)
    assert len(server.acquisitions) == 2
    dialog.close()


def test_database_load_preview_publish_and_session_context(window, tmp_path):
    win, client, server, app = window
    fraction, context = setup_fraction(client, outputs(tmp_path))
    opener = OpenDialog(client, win)
    opener.install((fraction, context))
    opener.close()
    assert win.current[0] is fraction
    publisher = PublishDialog(client, win)
    assert publisher.author.text() == AUTHOR
    publisher.prepare()
    finish(publisher, app)
    assert publisher.spec is not None, publisher.message.text()
    assert 'Fraction UID' in publisher.preview.toPlainText()
    assert 'SYNTHETIC535/master/v1' in publisher.preview.toPlainText()
    assert publisher.draft.isEnabled()
    publisher.publish(False)
    finish(publisher, app)
    assert len(server.ratios) == 1 and server.current is None
    publisher.prepare()
    finish(publisher, app)
    assert not publisher.draft.isEnabled() and 'Nothing changed' in publisher.draft.text()
    assert publisher.current.isEnabled() and 'existing' in publisher.current.text()
    assert 'Nothing changed' in publisher.message.text()
    publisher.publish(True)
    finish(publisher, app)
    assert server.current
    publisher.prepare()
    finish(publisher, app)
    assert not publisher.draft.isEnabled() and not publisher.current.isEnabled()
    assert len(server.ratios) == 1
    publisher.close()


def test_reruns_require_user_choice_and_trip_offer(window, tmp_path):
    win, client, _server, _app = window
    setup_fraction(client, outputs(tmp_path))
    overview = client.overview(fraction_ids=[FRACTION])[0]
    runs = overview['runs']
    rerun = dict(runs[0], id='synthetic rerun', files=[dict(runs[0]['files'][0], id='another file')])
    dialog = SelectRunsDialog(overview, runs + [rerun], win)
    element = runs[0]['element']
    assert dialog.choices[element].currentData() is None
    dialog.choices[element].setCurrentIndex(1)
    assert dialog.selection()[0][element]
    dialog.close()


def test_multiple_trip_projects_need_explicit_choice_or_skip(window, tmp_path):
    from test_database_shared_round import legacy_projects
    win, client, _server, _app = window
    folder = outputs(tmp_path)
    names = legacy_projects(folder)
    setup_fraction(client, folder)
    overview = client.overview(fraction_ids=[FRACTION])[0]
    dialog = SelectRunsDialog(overview, overview['runs'], win)
    with pytest.raises(ValueError, match='Several legacy'):
        dialog.selection()
    dialog.accept()
    assert 'Choose one' in dialog.message.text()
    assert dialog.result() != dialog.DialogCode.Accepted
    combo = dialog.trips['U']
    assert all(any(name in combo.itemText(i) for i in range(combo.count())) for name in names)
    combo.setCurrentIndex(1)  # Explicitly skip, rather than taking a default.
    assert not dialog.selection()[1]
    combo.setCurrentIndex(3)
    chosen = dialog.selection()[1]['U']
    assert chosen
    dialog.accept()
    assert dialog.result() == dialog.DialogCode.Accepted
    dialog.close()


def test_connection_browser_callback_account_and_sign_out(window, tmp_path, monkeypatch):
    from test_upbdb import MemoryTokens

    from rawtims_gui.database_dialog import ConnectDialog
    from rawtims_gui.database_reduction import handle_deep_link
    win, client, server, app = window
    tokens = MemoryTokens()
    def factory(address, **kw):
        return Client(address, cache_dir=tmp_path / 'auth-cache', transport=server, token_store=tokens, **kw)
    dialog = ConnectDialog(client.server, win.export_panel, client_factory=factory)
    win.export_panel._database_dialog = dialog
    urls = []
    monkeypatch.setattr(QtGui.QDesktopServices, 'openUrl', lambda url: urls.append(url.toString()) or True)
    dialog.sign_in()
    assert len(urls) == 1 and '/app/#/connect?' in urls[0]
    assert 'Not signed in' == dialog.account_label.text()
    assert not hasattr(dialog, 'password') and not hasattr(dialog, 'token')
    assert not handle_deep_link(win, 'filament://auth/callback?code=synthetic-once&state=wrong')
    assert dialog.pending is None and dialog.signin_button.isEnabled()
    dialog.sign_in()
    state = dialog.pending.state
    assert handle_deep_link(win, 'filament://auth/callback?code=synthetic-once&state=' + state)
    finish(dialog, app)
    assert dialog.client.account['id'] == AUTHOR
    assert dialog.width() <= 1050 and dialog.height() <= 580
    signed = ConnectDialog(client.server, win, current_client=dialog.client)
    assert 'synthetic' in signed.account_label.text() and signed.signout_button.isEnabled()
    signed.sign_out()
    finish(signed, app)
    assert not signed.client.account and tokens.get(client.server) is None
    assert signed.account_label.text() == 'Not signed in'
    assert any(r[1] == '/v1/auth/logout' for r in server.requests)
    signed.close()
    dialog.close()


@pytest.mark.parametrize(('outcome', 'message'), [
    ('cancelled', 'cancelled in the browser'), ('orcid_required', 'Create your account with ORCID'),
    ('no_account', 'No UPbDB account'), ('registration_closed', 'registration is closed'),
    ('provider-secret-token', 'could not be completed'), ('expired', 'expired'),
    ('wrong-state', 'not the one'), ('missing-state', 'not the one'),
    ('missing-code', 'not the one'), ('both', 'not the one'), ('expired-code', 'expired or has already been used'),
])
def test_connection_callback_outcomes_clear_waiting_state_and_allow_retry(window, tmp_path, monkeypatch, outcome, message):
    from test_upbdb import MemoryTokens

    from rawtims_gui.database_dialog import ConnectDialog
    from rawtims_gui.database_reduction import handle_deep_link
    win, existing, server, app = window
    tokens = MemoryTokens()
    tokens.set(existing.server, 'synthetic')
    existing.tokens = tokens
    def factory(address, **kw):
        return Client(address, cache_dir=tmp_path / 'auth-outcomes', transport=server, token_store=tokens, **kw)
    dialog = ConnectDialog(existing.server, win.export_panel, client_factory=factory, current_client=existing)
    win.export_panel._database_dialog = dialog
    monkeypatch.setattr(QtGui.QDesktopServices, 'openUrl', lambda _url: True)
    dialog.sign_in()
    old_state = dialog.pending.state
    params = {'error': outcome, 'state': old_state}
    if outcome in ('wrong-state', 'missing-state', 'missing-code', 'both', 'expired-code'):
        params = {'code': 'synthetic-once', 'state': old_state}
        if outcome == 'wrong-state':
            params['state'] = 'wrong'
        elif outcome == 'missing-state':
            del params['state']
        elif outcome == 'missing-code':
            del params['code']
        elif outcome == 'both':
            params['error'] = 'cancelled'
        else:
            params['code'] = 'synthetic-expired'
    before = len(server.requests)
    started_exchange = handle_deep_link(win, 'filament://auth/callback?' + urlencode(params))
    assert started_exchange is (outcome == 'expired-code')
    finish(dialog, app)
    assert dialog.pending is None and dialog.operation is None and not dialog.busy
    assert message in dialog.message.text() and 'Waiting' not in dialog.message.text()
    assert 'provider-secret-token' not in dialog.message.text()
    assert dialog.signin_button.isEnabled() and dialog.server.isEnabled()
    assert dialog.client is existing and dialog.client.account['id'] == AUTHOR
    assert tokens.get(existing.server) == 'synthetic'
    assert len(server.requests) - before == int(outcome == 'expired-code')
    dialog.sign_in()
    assert dialog.pending.state != old_state
    callback = 'filament://auth/callback?' + urlencode({'code': 'synthetic-once', 'state': dialog.pending.state})
    assert handle_deep_link(win, callback)
    finish(dialog, app)
    assert dialog.result() == dialog.DialogCode.Accepted and dialog.client.account['id'] == AUTHOR
    assert dialog.pending is None and dialog.operation is None
    dialog.close()


@pytest.mark.parametrize('stop', ['browser', 'server'])
def test_connection_stopped_browser_attempt_leaves_no_waiting_state(window, monkeypatch, stop):
    from rawtims_gui.database_dialog import ConnectDialog
    win, client, _server, _app = window
    dialog = ConnectDialog(client.server, win.export_panel, current_client=client)
    monkeypatch.setattr(QtGui.QDesktopServices, 'openUrl', lambda _url: True)
    dialog.sign_in()
    assert dialog.pending is not None
    if stop == 'browser':
        monkeypatch.setattr(QtGui.QDesktopServices, 'openUrl', lambda _url: False)
        dialog.sign_in()
    else:
        dialog.server.setText('https://elsewhere.invalid')
        dialog.server_changed()
    assert dialog.pending is None and dialog.operation is None and not dialog.busy
    assert 'Waiting' not in dialog.message.text() and dialog.signin_button.isEnabled()
    dialog.close()


def test_deep_link_arguments_and_macos_events(window, monkeypatch):
    win, _client, _server, app = window
    import rawtims_gui.database_reduction as module
    calls = []
    monkeypatch.setattr(module, 'handle_deep_link', lambda window, link: calls.append((window, link)))
    link = 'filament://batch/' + BATCH
    assert parse_arguments([link]).url == link
    events = LinkEvents(app)
    event = QtGui.QFileOpenEvent(QtCore.QUrl(link))
    assert events.eventFilter(app, event)
    assert events.pending == [link]
    events.window = win
    assert events.eventFilter(app, event)
    app.processEvents()
    assert calls == [(win, link)]
    app.removeEventFilter(events)


def test_windows_scheme_metadata(tmp_path):
    from pathlib import Path

    from scripts.build_desktop import write_windows_url_registration
    output = write_windows_url_registration(Path(r'C:\Program Files\Lab\app.exe'), tmp_path / 'protocol.reg')
    text = output.read_text(encoding='utf-16')
    assert 'HKEY_CURRENT_USER\\Software\\Classes\\filament' in text
    assert '"URL Protocol"=""' in text
    assert r'C:\\Program Files\\Lab\\app.exe' in text
    assert r'\"%1\"' in text


def test_publication_version_uses_running_checkout_with_stale_install(monkeypatch):
    from rawtims import _version
    from scripts.build_desktop import project_version
    monkeypatch.setattr(_version.metadata, 'version', lambda _distribution: '0.0.1')
    assert _version.package_version() == project_version()


def test_outbox_compact_status_and_movable_windows_registration(window, tmp_path):
    from pathlib import Path

    from rawtims_gui.database_reduction import OutboxDialog
    from scripts.build_desktop import write_windows_url_script
    win, client, _server, app = window
    dialog = OutboxDialog(client, win)
    dialog.show()
    app.processEvents()
    assert dialog.width() <= 1120 and dialog.height() <= 640
    dialog.close()
    output = write_windows_url_script(tmp_path / 'app.exe')
    text = output.read_text(encoding='utf-8-sig')
    assert '$PSScriptRoot' in text and 'HKCU:' in text and '@URL_SCHEME@' not in text
    assert '"%1"' in text
    assert Path(output).parent == tmp_path
