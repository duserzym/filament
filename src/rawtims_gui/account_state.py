"""Presentation-only sign-in status. Background probes never mutate credentials."""
from __future__ import annotations

import threading
import time

from PySide6 import QtCore, QtWidgets

from rawtims import upbdb
from rawtims_gui.studio.workers import FunctionWorker


class ReadOnlyTokens:
    def __init__(self, store):
        self.store = store

    def get(self, server):
        return self.store.get(server)

    def set(self, server, token):
        pass

    def delete(self, server):
        pass


def account_name(client):
    account = client.account or {}
    return account.get('display_name') or account.get('username') or ''


class AccountStateController(QtCore.QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.panel = window.export_panel
        self.buttons = []
        self.state, self.name, self.server = 'signed_out', '', ''
        self.started = self.stopped = self.interacting = False
        self.generation = 0
        self.worker = None
        self.cancelled = threading.Event()
        self.last_check = float('-inf')
        self._snapshot = None
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(60_000)
        self.timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._offline_tick)
        self.panel.databaseStateChanged.connect(self.sync)
        self.panel.databaseInteractionStarted.connect(self.begin_interaction)
        self.panel.databaseInteractionFinished.connect(self.end_interaction)
        self.sync()

    def register(self, button):
        self.buttons.append(button)
        button.clicked.connect(self.panel.connect_database)
        self._render()

    def _render(self):
        for button in self.buttons:
            button.set_account_state(self.state, name=self.name, server=self.server)

    def _set(self, state, name='', server=''):
        self.state, self.name, self.server = state, name, server
        self._render()

    def _server(self):
        return self.window.settings.value('database/server', '', type=str)

    def sync(self):
        client = self.panel.database_client
        offline = bool(client and client.offline_only)
        snapshot = (id(client), repr(client.account) if client else '', offline, self._server())
        if snapshot != self._snapshot:
            self.generation += 1
            self._snapshot = snapshot
            state = ('offline' if offline else 'signed_in') if client and client.account else 'signed_out'
            self._set(state,
                      account_name(client) if client else '', client.server if client else self._server())

    def begin_interaction(self):
        self.generation += 1
        self.interacting = True

    def end_interaction(self):
        self.interacting = False
        self._snapshot = None
        self.sync()

    def start(self):
        if self.started or self.stopped:
            return
        self.started = True
        QtWidgets.QApplication.instance().applicationStateChanged.connect(self._active)
        self.timer.start()
        self.check()

    def _active(self, state):
        if state == QtCore.Qt.ApplicationState.ApplicationActive:
            self.check()

    def _offline_tick(self):
        if self.state == 'offline':
            self.check()

    def check(self):
        self.sync()
        if (not self.started or self.stopped or self.worker is not None or self.interacting
                or time.monotonic() - self.last_check < 60):
            return
        server = self._server()
        if not server:
            self._set('signed_out')
            return
        self.last_check = time.monotonic()
        self.timer.start()
        generation = self.generation
        current = self.panel.database_client
        client = upbdb.Client(server, token_store=ReadOnlyTokens(upbdb.TOKENS),
                              cancelled=self.cancelled.is_set)
        name = account_name(current) if current else account_name(client)
        self._set('checking', name, server)

        def probe():
            # Both keychain access and the authenticated request run here.
            if not client.tokens.get(client.server):
                return 'signed_out'
            try:
                client.use_token()
                return 'signed_in'
            except upbdb.ConnectionFailed:
                return 'offline'
            except upbdb.DatabaseError as error:
                return 'expired' if error.status == 401 else 'offline'

        worker = FunctionWorker(probe)
        self.worker = worker
        worker.signals.succeeded.connect(
            lambda state: self._result(generation, server, current, client, name, state))
        worker.signals.failed.connect(
            lambda *_: self._result(generation, server, current, client, name, 'offline'))
        worker.signals.finished.connect(self._finished)
        QtCore.QThreadPool.globalInstance().start(worker)

    def _result(self, generation, server, current, client, name, state):
        if self.stopped:
            return
        self.sync()
        dialog = self.panel._database_dialog
        if (self.stopped or generation != self.generation or server != self._server()
                or self.panel.database_client is not current or self.interacting
                or (dialog is not None and dialog.isVisible())):
            return
        if state == 'signed_in':
            if current is None:
                client.tokens = upbdb.TOKENS
                self.panel.database_client = client
                self.panel._refresh_database()
                self.sync()
            name = account_name(client)
        self._set(state, name if state in ('signed_in', 'offline', 'checking') else '', server)

    def _finished(self):
        self.worker = None

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        self.generation += 1
        self.cancelled.set()
        self.timer.stop()
        if self.started:
            QtWidgets.QApplication.instance().applicationStateChanged.disconnect(self._active)
