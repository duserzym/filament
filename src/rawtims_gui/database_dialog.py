"""Database sign-in and explicit fraction confirmation, with cancellable workers."""
from __future__ import annotations

import importlib
from datetime import datetime
from html import escape
from threading import Event

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims import branding
from rawtims.fractions import Fraction, apply_link
from rawtims.upbdb import (
    Candidate,
    Client,
    ConnectionFailed,
    DatabaseError,
    MatchResult,
    TokenStore,
    KEYRING_SERVICE,
    applied_chemistry_steps,
    cache_age,
    parse_fraction_id,
)
from rawtims_gui.studio.theme import active_theme
from rawtims_gui.studio.workers import FunctionWorker

# Keep worker/signal wrappers alive if a dialog is closed during a request.
_WORKERS = set()


def _mark_session_only(client):
    """Check persistence in the auth worker; never alter the normal token store."""
    client._ui_session_only = False
    if not isinstance(client.tokens, TokenStore):
        return
    token = client.tokens.memory.get(client.server)
    if token is None:
        return  # A saved token read from the keychain is already persistent.
    try:
        saved = importlib.import_module('keyring').get_password(KEYRING_SERVICE, client.server)
        client._ui_session_only = saved != token
    except Exception:  # Keychain backends have platform-specific exceptions.
        client._ui_session_only = True

_METHOD_NAMES = {
    "SP-TIMS-ANNEAL": "Anneal", "SP-TIMS-CA": "Chemical abrasion", "SP-TIMS-LEACH": "Leach",
    "SP-TIMS-WASH": "Wash", "SP-TIMS-SPIKE": "Spike", "SP-TIMS-DISS": "Dissolution",
    "SP-TIMS-CHLOR": "Chloride conversion", "SP-TIMS-COL": "Column chemistry", "SP-TIMS-LOAD": "Load",
}


class _CandidateDetails(QtWidgets.QTextBrowser):
    """Theme-aware, selectable details with a local clipboard action."""

    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setOpenLinks(False)
        self.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QtGui.QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.anchorClicked.connect(self._copy_uid)
        self.fraction_uid = ""

    def _copy_uid(self, url):
        if url.toString() == "copy-uid" and self.fraction_uid:
            QtWidgets.QApplication.clipboard().setText(self.fraction_uid)

    def show_candidate(self, candidate: Candidate, *, offline: bool):
        theme = active_theme()
        f = candidate.fraction
        self.fraction_uid = f["id"]
        c = candidate.chemistry
        # Match the studio SectionTitle, SecondaryText and label typography.
        self.document().setDefaultStyleSheet(f"""
            body {{ color: {theme.text}; font-size: 12px; }}
            p {{ margin-top: 4px; margin-bottom: 4px; }}
            .heading {{ font-size: 16px; font-weight: 700; }}
            .section {{ color: {theme.muted}; font-size: 10px; font-weight: 600;
                        margin-top: 12px; margin-bottom: 5px; }}
            .muted {{ color: {theme.muted}; font-size: 11px; }}
            .outcome {{ color: {theme.danger}; font-weight: 600; }}
            a {{ color: {theme.accent}; text-decoration: none; }}
        """)
        header = escape(f"{candidate.sample['name']} {f['name']}")
        metadata = " · ".join(str(v) for v in (f.get("capsule_label"), f.get("capsule_set_name"),
                                                   candidate.batch.get("started_on"), f.get("status")) if v)
        parts = [f'<p class="heading">{header}</p>', f'<p class="muted">{escape(metadata)}</p>',
                 '<p class="section">Sources</p>']
        sources = [s for s in f.get("sources", []) if not s.get("retired_at")]
        for source in sources:
            labels = " · ".join(str(v) for v in (source.get("mount_name") or source.get("mount_label"),
                                                       source.get("spot_label"), source.get("grain_label")) if v)
            note = source.get("fragment_note") or "Fragment"
            fragment = f' <i class="muted">— {escape(note)}</i>' if source.get("is_fragment") else ""
            parts.append(f'<p>{escape(labels or "Source labels unavailable")}{fragment}</p>')
        if not sources:
            parts.append('<p class="muted">No LA source (sample-only fraction)</p>')
        parts.append('<p class="section">Chemistry</p>')
        steps = applied_chemistry_steps(candidate.batch, f["id"])
        for number, step in enumerate(steps, 1):
            name = _METHOD_NAMES.get(step.code, step.method_name)
            override = ' <i class="muted">(this capsule)</i>' if step.overridden else ""
            parameters = f' — {escape(step.text)}' if step.text else ""
            outcome = f' <span class="outcome">⚠ {escape(step.outcome.replace("_", " "))}</span>' if step.outcome else ""
            parts.append(f'<p>{number}. <b>{escape(name)}</b>{override}{parameters}{outcome}</p>')
        if not steps:
            parts.append('<p class="muted">No chemistry steps recorded</p>')
        parts.append('<p class="section">Spike</p>')
        if c.spike_solution or c.spike_weight_g is not None:
            spike = [escape(c.spike_solution or "Solution not recorded")]
            if c.spike_weight_g is not None:
                spike.append(f"{c.spike_weight_g:g} g")
            parts.append(f'<p>{" · ".join(spike)}</p>')
        else:
            parts.append('<p class="muted">No spike recorded yet</p>')
        try:
            stamp = datetime.fromisoformat(candidate.read_at).astimezone().strftime("%Y-%m-%d %H:%M")
            stamp += f" ({cache_age(candidate.read_at)})"
        except ValueError:
            stamp = candidate.read_at
        parts += ['<p class="section">Database</p>',
                  f'<p class="muted">Read {escape(stamp)}{" · from offline cache" if offline else ""}</p>',
                  (f'<p class="muted">Fraction UID: <span>{escape(self.fraction_uid[:8])}</span>'
                   ' &nbsp; <a href="copy-uid">Copy UID</a></p>')]
        if candidate.chemistry_message:
            parts.append(f'<p class="muted">{escape(candidate.chemistry_message)}</p>')
        self.setHtml("<body>" + "".join(parts) + "</body>")
        # QTextCharFormat tooltips work reliably in Qt rich text, including
        # when the UID is shortened or the surrounding paragraph wraps.
        uid_cursor = self.document().find(self.fraction_uid[:8], self.document().find("Fraction UID:").selectionEnd())
        uid_format = QtGui.QTextCharFormat()
        uid_format.setToolTip(self.fraction_uid)
        uid_cursor.mergeCharFormat(uid_format)
        self.verticalScrollBar().setValue(0)


class _AsyncDialog(QtWidgets.QDialog):
    workFinished = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cancelled = Event()
        self.busy = False
        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.message.setTextFormat(QtCore.Qt.TextFormat.PlainText)

    def run(self, function):
        self.busy = True
        self.set_busy(True)
        self.message.setText("Connecting… Cancel stops the lookup after the current request.")
        worker = FunctionWorker(function)
        worker.signals.succeeded.connect(self._succeeded)
        worker.signals.failed.connect(self._failed)
        worker.signals.finished.connect(self._finished)
        worker.signals.finished.connect(lambda w=worker: _WORKERS.discard(w))
        _WORKERS.add(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    @QtCore.Slot()
    def _finished(self):
        self.busy = False
        self.workFinished.emit()

    @QtCore.Slot(str, str)
    def _failed(self, message, _trace):
        self.busy = False
        if not self.cancelled.is_set():
            self.set_busy(False)
            self.message.setText(message)

    def reject(self):
        self.cancelled.set()
        super().reject()

    def closeEvent(self, event):
        self.cancelled.set()
        super().closeEvent(event)


class ConnectDialog(_AsyncDialog):
    """Studio's browser handoff, sharing the existing connection and settings."""
    accountChecked = QtCore.Signal(object)

    def __init__(self, server: str = "", parent=None, *, client_factory=Client, current_client=None,
                 account_only=False, account_status=None):
        super().__init__(parent)
        self.account_only = account_only
        self.account_status = account_status if account_only else None
        self.setWindowTitle("Account" if account_only else "Database connection")
        self.resize(520, 280)
        self.client_factory, self.client = client_factory, current_client
        self.pending = None
        self.operation = None
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QFormLayout()
        self.server = QtWidgets.QLineEdit(server)
        form.addRow("Server" if account_only else "Server address", self.server)
        layout.addLayout(form)
        self.account_label = QtWidgets.QLabel()
        self.account_label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        if account_only:
            form.addRow('Account', self.account_label)
        else:
            layout.addWidget(self.account_label)
        self.state_label = QtWidgets.QLabel()
        self.state_label.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.state_label.setWordWrap(True)
        self.state_label.setVisible(account_only)
        layout.addWidget(self.state_label)
        self.session_label = QtWidgets.QLabel('This sign-in lasts until the app closes.')
        self.session_label.setWordWrap(True)
        self.session_label.hide()
        layout.addWidget(self.session_label)
        intro = QtWidgets.QLabel(f"Sign in opens UPbDB in your browser. Use ORCID, Google, GitHub or a password there, then approve {branding.APP_NAME}. Return here to finish connecting.")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addWidget(self.message)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Close)
        self.signin_button = buttons.addButton("Sign in…", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        self.connect_button = buttons.addButton("Use saved sign-in", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.signout_button = buttons.addButton("Sign out", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        self.cache_button = buttons.addButton("Use offline cache", QtWidgets.QDialogButtonBox.ButtonRole.ActionRole)
        self.connect_button.setVisible(not account_only)
        self.cache_button.setVisible(not account_only)
        self.signin_button.clicked.connect(self.sign_in)
        self.connect_button.clicked.connect(self.connect_database)
        self.signout_button.clicked.connect(self.sign_out)
        self.cache_button.clicked.connect(self.use_cache)
        self.server.textEdited.connect(self.server_changed)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh_account()

    def server_changed(self):
        if self.pending is not None:
            self.message.setText('The server address changed. Start Sign in again.')
        self.pending = None
        if self.account_only:
            self.account_status = None
        self.refresh_account()

    def refresh_account(self):
        from rawtims.upbdb import normalize_server
        try:
            same = self.client is not None and self.client.server == normalize_server(self.server.text())
        except DatabaseError:
            same = False
        account = self.client.account if same else {}
        self.account_label.setText("Signed in as " + (account.get('display_name') or account['username']) if account else "Not signed in")
        self.signout_button.setEnabled(bool(account) and not self.busy)
        if self.account_only:
            state, name = self.account_status or (
                ('offline' if self.client.offline_only else 'signed_in',
                 account.get('display_name') or account['username']) if account else ('signed_out', ''))
            self.account_label.setText(name or ('Signed in' if state in ('signed_in', 'offline') else
                                               'Checking…' if state == 'checking' else 'Not signed in'))
            self.state_label.setText({
                'signed_out': 'Not signed in.', 'checking': 'Checking the connection…',
                'signed_in': 'Signed in.',
                'offline': 'Offline or server unavailable. You are still signed in.',
                'expired': 'Your sign-in expired. Please sign in again.',
            }[state])
            self.signout_button.setEnabled(bool(account) and state in ('signed_in', 'offline') and not self.busy)
            self.session_label.setVisible(bool(account) and state in ('signed_in', 'offline')
                                          and getattr(self.client, '_ui_session_only', False))

    def check_account(self):
        if self.busy or self.pending is not None or not self.server.text().strip():
            return
        server = self.server.text()
        name = self.account_status[1] if self.account_status else ''
        self.account_status = ('checking', name)
        self.operation = 'check'
        def check():
            client = self.client_factory(server, cancelled=self.cancelled.is_set)
            cached = client.account or {}
            cached_name = name or cached.get('display_name') or cached.get('username') or ''
            if not client.tokens.get(client.server):
                return 'signed_out', '', client
            _mark_session_only(client)
            try:
                client.use_token()
            except ConnectionFailed:
                return 'offline', cached_name, client
            except DatabaseError as error:
                return ('expired', '', client) if error.status == 401 else ('offline', cached_name, client)
            return 'signed_in', client.account.get('display_name') or client.account['username'], client
        self.run(check)
        self.refresh_account()

    def set_busy(self, busy):
        for widget in (self.server, self.signin_button, self.connect_button, self.signout_button, self.cache_button):
            widget.setEnabled(not busy)
        if not busy:
            self.refresh_account()

    def sign_in(self):
        from rawtims.upbdb_auth import BrowserSignIn
        self.pending, self.operation = None, None
        try:
            pending = BrowserSignIn(self.server.text())
        except DatabaseError as error:
            self.message.setText(str(error))
            return
        self.pending = pending
        self.message.setText(f"Waiting for the browser to return the sign-in to {branding.APP_NAME}…")
        if not QtGui.QDesktopServices.openUrl(QtCore.QUrl(pending.url())):
            self.pending = None
            self.message.setText("Could not open the browser. Check the system browser and try again.")

    def complete_sign_in(self, link):
        if self.busy or self.pending is None:
            self.message.setText(f"{branding.APP_NAME} was not waiting for this sign-in. Start Sign in again.")
            return False
        pending, self.pending = self.pending, None
        self.operation = None
        try:
            code = pending.consume(link)
        except ValueError as error:
            self.message.setText(str(error))
            self.set_busy(False)
            return False
        server = pending.server
        self.operation = 'connect'
        def exchange():
            client = self.client_factory(server, cancelled=self.cancelled.is_set)
            client.exchange_code(code)
            _mark_session_only(client)
            return client
        self.run(exchange)
        return True

    def connect_database(self):
        server = self.server.text()
        self.pending, self.operation = None, 'connect'
        def connect():
            client = self.client_factory(server, cancelled=self.cancelled.is_set)
            client.use_token()
            _mark_session_only(client)
            return client
        self.run(connect)

    def sign_out(self):
        if self.client is None:
            return
        self.pending, self.operation = None, 'signout'
        client = self.client
        def logout():
            client.logout()
            return client
        self.run(logout)

    def use_cache(self):
        server = self.server.text()
        self.pending, self.operation = None, 'connect'
        def cached():
            client = self.client_factory(server, cancelled=self.cancelled.is_set)
            if not client.account.get("username"):
                raise DatabaseError("No previously signed-in account is cached for this server. Sign in first.")
            client.offline_only = True
            client.status = "offline · using cache"
            return client
        self.run(cached)

    @QtCore.Slot(object)
    def _succeeded(self, client):
        self.busy = False
        operation, self.operation = self.operation, None
        if self.cancelled.is_set():
            return
        if operation == 'check':
            state, name, candidate = client
            self.account_status = (state, name)
            if state in ('signed_in', 'offline'):
                self.client = candidate
            if state == 'signed_in':
                candidate.cancelled = lambda: False
                self.accountChecked.emit(candidate)
            self.set_busy(False)
            self.message.clear()
            return
        self.client = client
        if self.account_only:
            account = client.account or {}
            self.account_status = ('signed_in', account.get('display_name') or account['username']) if account else ('signed_out', '')
        if operation == 'signout':
            if self.account_only:
                self.accountChecked.emit(None)
            self.set_busy(False)
            self.message.setText("Signed out. The local sign-in token was forgotten.")
        else:
            client.cancelled = lambda: False
            if self.account_only:
                self.accountChecked.emit(client)
                self.set_busy(False)
                self.message.clear()
            else:
                self.accept()

    @QtCore.Slot(str, str)
    def _failed(self, message, trace):
        checking = self.operation == 'check'
        self.pending, self.operation = None, None
        if checking:
            self.account_status = ('offline', self.account_status[1])
        super()._failed(message, trace)

    def reject(self):
        self.pending = None
        super().reject()

    def closeEvent(self, event):
        self.pending = None
        super().closeEvent(event)


class LinkDialog(_AsyncDialog):
    def __init__(self, client: Client, fraction_id: str, parent=None, *, fraction: Fraction | None = None):
        super().__init__(parent)
        self.setWindowTitle("Link fraction to database")
        self.resize(900, 640)
        self.setMaximumSize(900, 640)
        self.client = client
        self.fraction = fraction
        self.link = None
        self.match_result = MatchResult(reason="not_parsed")
        layout = QtWidgets.QVBoxLayout(self)
        form = QtWidgets.QHBoxLayout()
        parsed = parse_fraction_id(fraction_id)
        self.sample = QtWidgets.QLineEdit(parsed[0] if parsed else "")
        self.name = QtWidgets.QLineEdit(parsed[1] if parsed else "")
        self.lookup_button = QtWidgets.QPushButton("Find candidates")
        form.addWidget(QtWidgets.QLabel("Sample"))
        form.addWidget(self.sample, 2)
        form.addWidget(QtWidgets.QLabel("Fraction"))
        form.addWidget(self.name, 1)
        form.addWidget(self.lookup_button)
        layout.addLayout(form)
        layout.addWidget(self.message)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Sample / project / UUID", "Fraction", "Capsule / set", "Batch start", "Status", "Sources"])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 240)
        self.table.setColumnWidth(5, 230)
        self.table.setMinimumHeight(self.table.horizontalHeader().height() + 4 * self.table.verticalHeader().defaultSectionSize() + 30)
        layout.addWidget(self.table, 2)
        self.summary = _CandidateDetails()
        layout.addWidget(self.summary, 3)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.link_button = buttons.addButton("Link", QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.link_button.setEnabled(False)
        self.link_button.setVisible(False)
        layout.addWidget(buttons)
        buttons.rejected.connect(self.reject)
        self.lookup_button.clicked.connect(self.lookup)
        self.link_button.clicked.connect(self.confirm)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.sample.textChanged.connect(self.invalidate)
        self.name.textChanged.connect(self.invalidate)
        self.show_result(self.match_result)

    def invalidate(self):
        self.show_result(MatchResult(reason="not_parsed"))

    def set_busy(self, busy):
        for widget in (self.sample, self.name, self.lookup_button, self.table):
            widget.setEnabled(not busy)
        self.link_button.setEnabled(False)

    def lookup(self):
        sample, name = self.sample.text(), self.name.text()
        self.show_result(MatchResult())
        self.cancelled.clear()
        self.client.cancelled = self.cancelled.is_set
        self.run(lambda: self.client.lookup(sample=sample, name=name))

    @QtCore.Slot(object)
    def _succeeded(self, result):
        self.busy = False
        if not self.cancelled.is_set():
            self.set_busy(False)
            self.show_result(result)

    def show_result(self, result: MatchResult):
        self.match_result = result
        self.table.clearSelection()
        self.table.setRowCount(len(result.candidates))
        self.summary.clear()
        self.message.setText(result.message)
        for row, candidate in enumerate(result.candidates):
            f = candidate.fraction
            sources = []
            for source in f.get("sources", []):
                if source.get("retired_at"):
                    continue
                sources.append(" · ".join(str(v) for v in (
                    source.get("mount_name") or source.get("mount_label"), source.get("spot_label"),
                    source.get("grain_label"), source.get("fragment_note") if source.get("is_fragment") else "") if v))
            values = [candidate.sample_label, f["name"],
                      " ".join(v for v in (f.get("capsule_label"), f.get("capsule_set_name")) if v),
                      candidate.batch.get("started_on", ""), f.get("status", ""), "; ".join(sources)]
            for column, value in enumerate(values):
                item = QtWidgets.QTableWidgetItem(value)
                item.setToolTip(value + (f"\nSample UUID: {candidate.sample['id']}" if column == 0 else ""))
                self.table.setItem(row, column, item)
        self.table.clearSelection()  # A single result still requires a deliberate click.
        self.link_button.setVisible(bool(result.candidates))
        self.link_button.setEnabled(False)

    def selection_changed(self):
        selected = self.table.selectionModel().selectedRows()
        self.link_button.setEnabled(len(selected) == 1 and not self.busy)
        if len(selected) != 1:
            self.summary.clear()
            return
        candidate = self.match_result.candidates[selected[0].row()]
        self.summary.show_candidate(candidate, offline=self.match_result.offline)

    def confirm(self):
        selected = self.table.selectionModel().selectedRows()
        if len(selected) != 1 or self.busy:
            return
        try:
            self.link = self.match_result.candidates[selected[0].row()].confirm(self.client.server, self.client.account.get("username", ""))
        except DatabaseError as error:
            self.message.setText(str(error))
            return
        if self.fraction is not None:
            apply_link(self.fraction, self.link)
        self.accept()
