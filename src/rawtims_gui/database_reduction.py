"""Database workflow dialogs, using the existing engine and window styling."""
from __future__ import annotations

import json

from PySide6 import QtCore, QtGui, QtWidgets

from rawtims.upbdb import remember_connection
from rawtims.upbdb_transfer import parse_canonical, parse_deep_link, uid
from rawtims.upbdb_workflow import (
    attach_runs,
    bind_session_evidence,
    flush_outbox,
    fraction_runs,
    load_fraction,
    prepare_database_publication,
    publication_changes,
    publication_details,
    queue_publication,
    read_parent,
    scan_folders,
    send_publication,
    suggest_runs,
    workbook_choices,
)
from rawtims_gui.database_dialog import _AsyncDialog
from rawtims_gui.workspace import Workspace


class TaskDialog(_AsyncDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1050, 580)
        self.layout = QtWidgets.QVBoxLayout(self)
        self.controls = QtWidgets.QWidget()
        self.body = QtWidgets.QVBoxLayout(self.controls)
        self.layout.addWidget(self.controls, 1)
        self.layout.addWidget(self.message)
        self.cancel = QtWidgets.QPushButton('Close')
        self.cancel.clicked.connect(self.reject)
        self.layout.addWidget(self.cancel)
        self.callback = lambda value: None
        self.pending_work = 0

    def set_busy(self, busy):
        self.controls.setEnabled(not busy)
        self.cancel.setEnabled(not busy)

    def start(self, function, callback):
        self.callback = callback
        self.pending_work += 1
        self.run(function)

    def _finished(self):
        self.pending_work -= 1
        self.busy = self.pending_work > 0
        self.set_busy(self.busy)
        self.workFinished.emit()

    def _succeeded(self, result):
        self.set_busy(False)
        self.message.clear()
        self.callback(result)

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)


def _button(layout, text, slot):
    button = QtWidgets.QPushButton(text)
    button.clicked.connect(slot)
    layout.addWidget(button)
    return button


class AttachDialog(TaskDialog):
    def __init__(self, client, parent):
        super().__init__(parent, 'Attach runs to upbdb')
        self.client, self.paths, self.rows = client, [], []
        line = QtWidgets.QHBoxLayout()
        self.lab = QtWidgets.QLineEdit(str(parent.settings.value('database/lab_id', '')))
        self.lab.setPlaceholderText('Lab UUID')
        line.addWidget(self.lab, 1)
        _button(line, 'Add folder…', self.add_folder)
        _button(line, 'Add files…', self.add_files)
        _button(line, 'Scan / suggest', self.scan)
        self.body.addLayout(line)
        label = QtWidgets.QLabel('Check each run to confirm attachment. Choose a fraction or leave unlinked. Reruns remain separate evidence.')
        label.setWordWrap(True)
        self.body.addWidget(label)
        self.table = QtWidgets.QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels(['Confirm', 'Run', 'Barrel / position', 'Sample / fraction', 'Element', 'Proposed fraction', 'Match', 'Files', 'State', 'Note'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.body.addWidget(self.table, 1)
        actions = QtWidgets.QHBoxLayout()
        _button(actions, 'Confirm unique matches', self.confirm_unique)
        _button(actions, 'Upload confirmed runs', self.attach)
        self.body.addLayout(actions)

    def add_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Choose IsoprobeT run folder or parent folder')
        if path:
            self.paths.append(path)
            self.message.setText(f'{len(self.paths)} selected paths; scan when ready.')

    def add_files(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Choose loose exports / projects', '', 'Evidence (*.xls *.XLS *.trip *.TRIP)')
        self.paths.extend(paths)
        self.message.setText(f'{len(self.paths)} selected paths; scan when ready.')

    def scan(self):
        try:
            lab = uid(self.lab.text().strip())
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.parent().settings.setValue('database/lab_id', lab)
        paths = list(self.paths)
        self.start(lambda: suggest_runs(self.client, lab, scan_folders(paths)), self.show_rows)

    def show_rows(self, rows):
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            check = QtWidgets.QTableWidgetItem()
            check.setFlags(check.flags() | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(QtCore.Qt.CheckState.Unchecked)
            self.table.setItem(i, 0, check)
            p = row.parsed
            for col, value in ((1, row.run_name), (2, f"{p.get('barrel') or ''} / {p.get('position') or ''}"),
                               (3, f"{p.get('sample_token') or p.get('sample') or ''} / {p.get('fraction_label') or p.get('fraction') or ''}"),
                               (6, row.match_status + (' (more matches)' if row.candidates_truncated else '')),
                               (7, ', '.join(f['original_name'] for f in row.files)),
                               (8, row.state), (9, row.note)):
                self.table.setItem(i, col, QtWidgets.QTableWidgetItem(value))
            element = QtWidgets.QComboBox()
            element.addItems(['', 'Pb', 'U'])
            element.setCurrentText(row.element or '')
            self.table.setCellWidget(i, 4, element)
            combo = QtWidgets.QComboBox()
            combo.setEditable(True)
            combo.addItem('Unlinked', None)
            for c in row.candidates:
                combo.addItem(f"{c['sample_name']} / {c['fraction_name']} [{c['fraction_id']}]", c['fraction_id'])
            if row.match_status == 'unique' and len(row.candidates) == 1:
                combo.setCurrentIndex(1)
            combo.setToolTip('Choose a candidate, leave Unlinked, or enter an explicitly chosen fraction UUID')
            self.table.setCellWidget(i, 5, combo)
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(1, 230)
        self.table.setColumnWidth(5, 240)
        self.table.setColumnWidth(7, 240)
        self.message.setText(f'{len(rows)} runs found. Nothing is attached until checked and uploaded.')

    def confirm_unique(self):
        for i, row in enumerate(self.rows):
            if row.match_status == 'unique' and len(row.candidates) == 1:
                self.table.cellWidget(i, 5).setCurrentIndex(1)
                self.table.item(i, 0).setCheckState(QtCore.Qt.CheckState.Checked)

    def attach(self):
        try:
            lab = uid(self.lab.text().strip())
            for i, row in enumerate(self.rows):
                row.confirmed = self.table.item(i, 0).checkState() == QtCore.Qt.CheckState.Checked
                if not row.confirmed:
                    continue
                combo = self.table.cellWidget(i, 5)
                value = combo.currentData() if combo.currentText() == combo.itemText(combo.currentIndex()) else combo.currentText().strip()
                row.fraction_id = uid(value) if value else None
                row.element = self.table.cellWidget(i, 4).currentText() or None
            if not any(r.confirmed for r in self.rows):
                raise ValueError('Check at least one run to confirm attachment')
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.start(lambda: attach_runs(self.client, lab, self.rows), lambda records: self.message.setText(
            'Offline: attachment queued. Preserve the selected originals and use Send outbox when connected.' if any(r.get('queued') for r in records)
            else f'{len(records)} acquisitions attached or already present.'))


class SelectRunsDialog(QtWidgets.QDialog):
    def __init__(self, overview, runs, parent):
        super().__init__(parent)
        self.setWindowTitle('Choose evidence for ' + overview['name'])
        self.resize(780, 340)
        layout = QtWidgets.QVBoxLayout(self)
        text = QtWidgets.QLabel('Choose the workbook feeding each element. Import a Tripoli project only to replay its exact source and masks.')
        text.setWordWrap(True)
        layout.addWidget(text)
        self.message = QtWidgets.QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.choices, self.trips = {}, {}
        for element in ('Pb', 'U'):
            layout.addWidget(QtWidgets.QLabel(element))
            combo, trip = QtWidgets.QComboBox(), QtWidgets.QComboBox()
            combo.addItem('No run', None)
            for a, f in workbook_choices(runs, element):
                combo.addItem(f"{a['run_name']} / {f['original_name']} [{f['id'][-8:]}]", (a, f))
            self.choices[element], self.trips[element] = combo, trip
            combo.currentIndexChanged.connect(lambda _i, e=element: self.update_trips(e))
            # Even a unique run is only accepted by the explicit Open button.
            combo.setCurrentIndex(1 if combo.count() == 2 else 0)
            self.update_trips(element)
            layout.addWidget(combo)
            layout.addWidget(trip)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Open | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_trips(self, element):
        trip = self.trips[element]
        trip.clear()
        trip.addItem('Keep workbook selection; do not import legacy rejections', None)
        chosen = self.choices[element].currentData()
        if chosen:
            for f in chosen[0]['files']:
                if f['kind'] == 'trip':
                    trip.addItem('Import ' + f['original_name'], f['id'])
        if trip.count() > 2:
            trip.insertItem(0, 'Choose a legacy project, or explicitly skip replay…', '__choose_trip__')
            trip.setCurrentIndex(0)

    def selection(self):
        if any(c.currentData() == '__choose_trip__' for c in self.trips.values()):
            raise ValueError('Several legacy projects are attached. Choose one for each element or explicitly skip replay.')
        return ({e: c.currentData()[1]['id'] for e, c in self.choices.items() if c.currentData()},
                {e: c.currentData() for e, c in self.trips.items() if c.currentData()})

    def accept(self):
        try:
            self.selection()
        except ValueError as error:
            self.message.setText(str(error))
            return
        super().accept()


class OpenDialog(TaskDialog):
    def __init__(self, client, parent, selector=None):
        super().__init__(parent, 'Open runs from upbdb')
        self.client, self.rows = client, []
        row = QtWidgets.QHBoxLayout()
        self.kind = QtWidgets.QComboBox()
        self.kind.addItems(['fraction', 'sample', 'batch'])
        self.identifier = QtWidgets.QLineEdit()
        self.identifier.setPlaceholderText('Fraction, sample or chemistry batch UUID')
        row.addWidget(self.kind)
        row.addWidget(self.identifier, 1)
        _button(row, 'Fetch overview', self.fetch)
        self.body.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(['Fraction', 'UUID', 'Runs', 'Current / date status'])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.body.addWidget(self.table, 1)
        _button(self.body, 'Choose runs and open', self.choose)
        if selector:
            self.kind.setCurrentText(selector[0])
            self.identifier.setText(selector[1])
            QtCore.QTimer.singleShot(0, self.fetch)

    def fetch(self):
        try:
            identifier, kind = uid(self.identifier.text().strip()), self.kind.currentText()
        except ValueError as e:
            self.message.setText(str(e))
            return
        selector = {'fraction_ids': [identifier]} if kind == 'fraction' else {kind + '_id': identifier}
        self.start(lambda: self.client.overview(**selector), self.show_rows)

    def show_rows(self, rows):
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            current = row.get('current_ratio')
            for j, value in enumerate((row['name'], row['fraction_id'], str(len(row['runs'])) + ('+' if row['runs_truncated'] else ''),
                                       ('Ratio ' + current['id'][-8:] if current else 'No ratio') + (' · date stale' if row.get('date_stale') else ''))):
                self.table.setItem(i, j, QtWidgets.QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        if rows:
            self.table.selectRow(0)
        self.message.setText(f'{len(rows)} fractions. Choose one to open its runs.')

    def choose(self):
        index = self.table.currentRow()
        if index < 0:
            return
        overview = self.rows[index]
        self.start(lambda: fraction_runs(self.client, overview), lambda runs: self.choose_runs(overview, runs))

    def choose_runs(self, overview, runs):
        dialog = SelectRunsDialog(overview, runs, self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        choices, trips = dialog.selection()
        overview = {**overview, 'runs': runs, 'runs_truncated': False}
        self.start(lambda: load_fraction(self.client, overview, choices, trip_selections=trips), self.install)

    def install(self, result):
        fraction, context = result
        window = self.parent()
        workspace = Workspace(window.workspace.remembered)
        workspace.fractions = [fraction]
        workspace.presentation['upbdb_reduction'] = {context['fraction_id']: context}
        window._install_workspace(workspace, None, None)
        window._session_changed()
        self.message.setText('Verified evidence opened in the normal review session. Close this dialog to reduce.')


class PublishDialog(TaskDialog):
    def __init__(self, client, window):
        super().__init__(window, 'Publish ratio revision')
        self.client, self.spec = client, None
        self.author = QtWidgets.QLineEdit(client.account.get('id', ''))
        self.author.setPlaceholderText('Authenticated author UUID')
        self.body.addWidget(self.author)
        self.legacy = QtWidgets.QCheckBox('Explicitly publish strict legacy per-ratio masks')
        self.body.addWidget(self.legacy)
        _button(self.body, 'Choose attached evidence for this local session…', self.bind_local)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.body.addWidget(self.preview, 1)
        _button(self.body, 'Preview / refresh changes', self.prepare)
        self.buttons = QtWidgets.QHBoxLayout()
        self.draft = _button(self.buttons, 'Publish draft', lambda: self.publish(False))
        self.current = _button(self.buttons, 'Publish and make current', lambda: self.publish(True))
        self.body.addLayout(self.buttons)
        self.draft.setEnabled(False)
        self.current.setEnabled(False)
        self.author.textChanged.connect(self.invalidate)
        self.legacy.toggled.connect(self.invalidate)

    def invalidate(self, *_args):
        self.spec = None
        self.draft.setEnabled(False)
        self.current.setEnabled(False)
        self.draft.setText('Publish draft')
        self.current.setText('Publish and make current')

    def bind_local(self):
        window = self.parent()
        if not window.current:
            self.message.setText('Open a session first')
            return
        fraction = window.current[0]
        text, ok = QtWidgets.QInputDialog.getText(self, 'Choose database fraction', 'Fraction UUID',
            text=fraction.database_link.fraction_uid if fraction.database_link else '')
        if not ok:
            return
        try:
            fraction_id = uid(text.strip())
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.start(lambda: self.client.overview(fraction_ids=[fraction_id]), lambda rows: self.bind_choices(fraction, rows))

    def bind_choices(self, fraction, rows):
        if len(rows) != 1:
            self.message.setText('Database fraction was not found or is not visible')
            return
        overview = rows[0]
        self.start(lambda: fraction_runs(self.client, overview), lambda runs: self.bind_runs(fraction, overview, runs))

    def bind_runs(self, fraction, overview, runs):
        dialog = SelectRunsDialog(overview, runs, self)
        # Pin original project evidence without replacing later local mask edits.
        for trip in dialog.trips.values():
            for i in range(1, trip.count()):
                trip.setItemText(i, trip.itemText(i).replace('Import ', 'Pin original project: '))
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        choices, trips = dialog.selection()
        self.start(lambda: bind_session_evidence(self.client, {**overview, 'runs': runs, 'runs_truncated': False},
                                                 fraction, choices, trip_selections=trips), self.bound_context)

    def bound_context(self, context):
        self.parent().workspace.presentation.setdefault('upbdb_reduction', {})[context['fraction_id']] = context
        self.parent()._session_changed()
        self.invalidate()
        self.message.setText('Session bound to explicitly chosen attached evidence. Preview to continue.')

    def prepare(self):
        try:
            window = self.parent()
            fraction = window.current[0] if window.current else None
            if fraction is None:
                raise ValueError('Open a database fraction first')
            contexts = window.workspace.presentation.get('upbdb_reduction', {})
            matches = [c for c in contexts.values() if all(fraction.analysis(e) is None or
                       fraction.analysis(e).run.raw.sha256 == s['raw_sha256'] for e, s in c['selections'].items())]
            if len(matches) != 1:
                raise ValueError('Open this fraction from the database to pin its run choices and parent revision')
            context = matches[0]
            if context['server'] != self.client.server:
                raise ValueError('Connect to the database from which this session was opened')
            window.workspace.sync_mappings(fraction)
            state = window.workspace.session_state()
            author, legacy = self.author.text().strip(), self.legacy.isChecked()
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.invalidate()
        self.start(lambda: self.build_preview(fraction, context, state, author, legacy),
                   lambda result: self.show_preview(*result))

    def build_preview(self, fraction, context, state, author, legacy):
        rows = self.client.overview(fraction_ids=[context['fraction_id']])
        if len(rows) != 1:
            raise ValueError('Fraction is missing or no longer visible. Refresh before publishing.')
        details = publication_details(self.client, rows, parent_ids=[context['parent_id']])
        spec = prepare_database_publication(self.client, fraction, context, state, author_id=author,
                                            allow_legacy=legacy, overview=rows[0], details=details)
        row, parameters, session = read_parent(self.client, spec['parent_id'], detail=details.get(spec['parent_id']))
        return spec, publication_changes(spec, row, parameters, session)

    def show_preview(self, spec, changes):
        self.spec = spec
        preview = {'fraction_id': spec['fraction_id'], 'parent': spec['parent_id'], 'expected_current': spec['expected_current_id'],
                       'row': parse_canonical(spec['canonical_row']), 'changes': changes, 'evidence': spec['evidence']}
        self.preview.setPlainText(json.dumps(preview, ensure_ascii=False, indent=2, allow_nan=False))
        self.publication_buttons()

    def publication_buttons(self):
        comparison = self.spec.get('comparison', {})
        existing = comparison.get('existing_revision')
        self.draft.setEnabled(existing is None)
        self.current.setEnabled(existing is None or existing['id'] != comparison.get('current_id'))
        self.draft.setText('Nothing changed — already published' if existing else 'Publish draft')
        self.current.setText('Make existing revision current' if existing else 'Publish and make current')
        self.draft.setToolTip('Nothing changed: the current or latest revision already contains this row, parameters, masks and evidence.' if existing else '')
        self.message.setText(f"Nothing changed; ratio revision {existing['id']} already contains this publication."
                             if existing else 'Draft creation does not change current. Making this ratio current makes an older dependent date stale.')

    def publish(self, make_current):
        if self.spec is None:
            return
        key = queue_publication(self.client, self.spec, make_current=make_current)
        self.start(lambda: send_publication(self.client, key), lambda result: self.published(result, make_current))

    def published(self, result, make_current):
        if result.get('queued'):
            self.message.setText('Offline: revision queued. Use Send outbox when connected.')
            return
        self.spec['comparison'] = {'existing_revision': result,
                                   'current_id': result['id'] if make_current else self.spec['comparison']['current_id']}
        self.publication_buttons()
        self.message.setText(('Nothing changed; reused' if result.get('unchanged') else 'Published') +
                             f" ratio revision {result['id']}" + (' and made current.' if make_current else '.'))


def connected(window):
    panel = window.export_panel
    if panel.database_client is None or not panel.database_client.account:
        panel.connect_database()
    client = panel.database_client
    if client is not None and client.account:
        remember_connection(client.server)
        return client
    return None


def open_database(window, selector=None):
    if not window.maybe_save('open database fraction'):
        return
    client = connected(window)
    if client:
        OpenDialog(client, window, selector).exec()


def handle_deep_link(window, link):
    from urllib.parse import urlsplit

    from rawtims import branding
    try:
        parsed = urlsplit(link)
    except ValueError:
        parsed = None
    if parsed and parsed.scheme == branding.URL_SCHEME and parsed.netloc == 'auth':
        dialog = getattr(window.export_panel, '_database_dialog', None)
        from rawtims_gui.database_dialog import ConnectDialog
        if isinstance(dialog, ConnectDialog) and dialog.pending is not None:
            return dialog.complete_sign_in(link)
        QtWidgets.QMessageBox.warning(window, 'Database sign-in', f'{branding.APP_NAME} was not waiting for a sign-in. Open Database connection and start Sign in again.')
        return False
    try:
        selector = parse_deep_link(link)
    except ValueError as e:
        QtWidgets.QMessageBox.warning(window, 'Database link', str(e))
        return False
    open_database(window, selector)
    return True


class OutboxDialog(TaskDialog):
    def __init__(self, client, window):
        super().__init__(window, 'Database outbox')
        self.client = client
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Operation', 'Fraction / runs', 'State', 'Saved draft UUID', 'Message'])
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.body.addWidget(self.table)
        _button(self.body, 'Send pending work', self.send)
        self.refresh()

    def refresh(self):
        entries = self.client.reduction_journal().entries('outbox:')
        self.table.setRowCount(len(entries))
        for i, (key, intent) in enumerate(entries):
            ratio = key.startswith('outbox:ratio:')
            values = ('Ratio' if ratio else 'Attachment', intent['spec']['fraction_id'] if ratio else str(len(intent['rows'])) + ' runs',
                      intent['state'], (intent.get('revision') or {}).get('id', ''), intent.get('error', ''))
            for j, value in enumerate(values):
                self.table.setItem(i, j, QtWidgets.QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(4, 300)

    def send(self):
        self.start(lambda: flush_outbox(self.client), self.sent)

    def sent(self, results):
        self.refresh()
        self.message.setText(f'{len(results)} operations processed. Conflicts retain their saved draft for explicit review.')

    def _failed(self, message, trace):
        super()._failed(message, trace)
        self.refresh()


def build_menu(window):
    menu = window.menuBar().addMenu('Database')
    def attach():
        client = connected(window)
        if client:
            AttachDialog(client, window).exec()
    def publish():
        client = connected(window)
        if client:
            PublishDialog(client, window).exec()
    def flush():
        client = connected(window)
        if client:
            OutboxDialog(client, window).exec()
    menu.addAction('Connection / Sign in…', lambda: window.export_panel.connect_database())
    menu.addAction('Sign out', lambda: window.export_panel.signout_database())
    menu.addSeparator()
    menu.addAction('Attach runs…', attach)
    menu.addAction('Open fraction / sample / batch…', lambda: open_database(window))
    menu.addAction('Publish ratios…', publish)
    menu.addAction('Send outbox…', flush)
    return menu


class LinkEvents(QtCore.QObject):
    """macOS FileOpen events, including those delivered before window construction."""
    def __init__(self, app):
        super().__init__(app)
        self.window = None
        self.pending = []
        app.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QtCore.QEvent.Type.FileOpen and isinstance(event, QtGui.QFileOpenEvent):
            link = event.url().toString()
            from rawtims import branding
            if link.startswith(branding.URL_SCHEME + '://'):
                if self.window is None:
                    self.pending.append(link)
                else:
                    QtCore.QTimer.singleShot(0, lambda: handle_deep_link(self.window, link))
                return True
        return super().eventFilter(obj, event)
