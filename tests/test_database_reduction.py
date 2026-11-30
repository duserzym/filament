"""Offscreen tests use invented evidence and in-process transports only."""
import time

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
