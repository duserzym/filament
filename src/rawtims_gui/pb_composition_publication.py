"""Explicit sample/fraction selection and recoverable measured-ratio publication."""
from __future__ import annotations

import json

from PySide6 import QtWidgets

from rawtims.pbcomp.session import CompositionSession
from rawtims.upbdb_pbcomp import (
    FRACTION_NAME_HELP,
    PbPublicationError,
    api_list,
    create_fraction,
    fraction_payload,
    prepare_publication,
    send_publication,
    suggested_fraction_name,
)
from rawtims_gui.database_reduction import TaskDialog
from rawtims_gui.pb_composition import button


class PbCompositionPublishDialog(TaskDialog):
    def __init__(self, client, workspace):
        super().__init__(workspace, 'Publish measured Pb ratios to upbdb')
        self.client, self.workspace = client, workspace
        self.key = None
        self.conflict = False
        self.currents = []
        self.fraction_names = []
        form = QtWidgets.QFormLayout()
        self.body.addLayout(form)
        self.pairs = QtWidgets.QComboBox()
        for index, pair in enumerate(workspace.session.pairs):
            if pair.confirmed:
                self.pairs.addItem(pair.sample, index)
        self.pairs.currentIndexChanged.connect(self.invalidate)
        form.addRow('Confirmed pair', self.pairs)
        self.lab = QtWidgets.QLineEdit()
        self.lab.setText(workspace.window.settings.value('database/pbcomp_lab', ''))
        self.lab.setPlaceholderText('Lab UUID')
        self.lab.textChanged.connect(self.invalidate)
        form.addRow('Lab', self.lab)
        search_row = QtWidgets.QHBoxLayout()
        self.query = QtWidgets.QLineEdit()
        self.query.setPlaceholderText('Search sample names')
        self.query.returnPressed.connect(self.search)
        search_row.addWidget(self.query, 1)
        button(search_row, 'Search', self.search)
        form.addRow('Target sample', search_row)
        self.samples = QtWidgets.QComboBox()
        self.samples.currentIndexChanged.connect(self.sample_changed)
        form.addRow('Sample', self.samples)
        self.fractions = QtWidgets.QComboBox()
        self.fractions.currentIndexChanged.connect(self.invalidate)
        fraction_row = QtWidgets.QHBoxLayout()
        fraction_row.addWidget(self.fractions, 1)
        button(fraction_row, 'Create fraction…', self.new_fraction)
        form.addRow('Pb composition fraction', fraction_row)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setPlainText('Choose a confirmed pair, sample and fraction, then preview. Publication uploads both originals and saves a Pb ratio revision. Making it current checks the previous choice.')
        self.body.addWidget(self.preview, 1)
        controls = QtWidgets.QHBoxLayout()
        button(controls, 'Preview publication', self.prepare)
        self.publish_button = button(controls, 'Publish and make current', self.publish)
        self.retry_button = button(controls, 'Retry saved publication', self.retry)
        self.reload_button = button(controls, 'Reload changed current', self.reload)
        self.body.addLayout(controls)
        self.invalidate()
        # Saved intents include the pair target. Interrupted network work can be
        # resumed after reopening the app, without recomputing or changing bytes.
        self.saved = QtWidgets.QComboBox()
        self.saved.addItem('Choose a saved unfinished publication…', None)
        for key, spec in client.reduction_journal().entries('pbcomp-publication:'):
            if not spec.get('complete'):
                self.saved.addItem(f"{spec.get('sample', spec.get('sample_name', 'Saved pair'))} · {spec.get('failed_step', 'ready')}", key)
        self.saved.currentIndexChanged.connect(self.resume_saved)
        self.body.addWidget(self.saved)

    def invalidate(self, *_):
        self.key = None
        self.conflict = False
        self.publish_button.setEnabled(False)
        self.retry_button.setEnabled(False)
        self.reload_button.setEnabled(False)

    def search(self):
        query = self.query.text().strip()
        if not query:
            self.message.setText('Enter a sample name to search.')
            return
        self.invalidate()
        self.start(lambda: api_list(self.client, 'samples', q=query), self.show_samples)

    def show_samples(self, samples):
        self.samples.blockSignals(True)
        self.samples.clear()
        for sample in samples:
            self.samples.addItem(sample.get('name', sample['id']), sample)
        self.samples.blockSignals(False)
        self.sample_changed()
        if not samples:
            self.message.setText('No matching samples. Try another name.')

    def sample_changed(self, *_):
        self.invalidate()
        self.fraction_names = []
        self.fractions.clear()
        sample = self.samples.currentData()
        if not sample:
            return
        def fetch():
            return (api_list(self.client, 'fractions', sample=sample['id']),
                    api_list(self.client, 'tims/pb-ratio-revisions', sample_id=sample['id']))
        self.start(fetch, self.show_fractions)

    def show_fractions(self, payload):
        fractions, self.currents = payload
        self.fraction_names = [f['name'] for f in fractions]
        self.fractions.clear()
        for fraction in fractions:
            if fraction.get('run_kind') == 'pb_composition':
                self.fractions.addItem(f"{fraction['name']} · {fraction.get('material', '')} {fraction.get('leach_step') or ''}", fraction)
        if not self.fractions.count():
            self.message.setText('No Pb composition fractions. Create one after reviewing its sample, mineral, material and leach step.')

    def new_fraction(self):
        sample = self.samples.currentData()
        if not sample:
            self.message.setText('Search and choose a sample first.')
            return
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle('Create Pb composition fraction')
        layout = QtWidgets.QFormLayout(dialog)
        name, step = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
        name.setObjectName('fraction_name')
        step.setObjectName('leach_step')
        name.setPlaceholderText('e.g. l3; blank = server assigned')
        name.setToolTip(FRACTION_NAME_HELP)
        name_edited = False
        def edited(_):
            nonlocal name_edited
            name_edited = True
        def suggest(text):
            if not name_edited:
                name.setText(suggested_fraction_name(text, self.fraction_names))
        name.textEdited.connect(edited)
        step.textChanged.connect(suggest)
        step.setPlaceholderText('e.g. L3')
        step.setMaxLength(12)
        mineral = QtWidgets.QComboBox()
        mineral.addItems(['apatite', 'k_feldspar', 'plagioclase', 'galena', 'zircon', 'titanite', 'other'])
        material = QtWidgets.QComboBox()
        material.addItems(['leachate', 'residue', 'whole_grain', 'feldspar', 'galena', 'whole_rock', 'other'])
        for label, control in (('Sample', QtWidgets.QLabel(sample.get('name', sample['id']))),
                               ('Fraction name', name), ('Mineral', mineral), ('Material', material), ('Leach step', step)):
            layout.addRow(label, control)
        help_label = QtWidgets.QLabel(FRACTION_NAME_HELP + ' If a name is already in use, upbdb assigns the next mineral name.')
        help_label.setWordWrap(True)
        layout.addRow(help_label)
        error_label = QtWidgets.QLabel()
        error_label.setWordWrap(True)
        error_label.setMinimumHeight(error_label.fontMetrics().height() * 3)
        layout.addRow(error_label)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        def accept():
            try:
                fraction_payload(sample['id'], name.text(), mineral.currentText(), material.currentText(), step.text(),
                                 lab_id=self.lab.text().strip())
            except ValueError as error:
                error_label.setText(str(error))
                return
            dialog.accept()
        buttons.accepted.connect(accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        payload = fraction_payload(sample['id'], name.text(), mineral.currentText(), material.currentText(), step.text(),
                                   lab_id=self.lab.text().strip())
        answer = QtWidgets.QMessageBox.question(self, 'Confirm fraction creation',
            f"Create {payload.get('name', 'a server-named fraction')} under {sample.get('name', sample['id'])}?\n"
            f"{payload['mineral']} · {payload['material']} · {payload['leach_step'] or 'no leach step'}\n"
            f"Leach ordinal: {payload['leach_step_ordinal']}\nThis creates a database fraction.",
            QtWidgets.QMessageBox.StandardButton.Yes | QtWidgets.QMessageBox.StandardButton.No,
            QtWidgets.QMessageBox.StandardButton.No)
        if answer == QtWidgets.QMessageBox.StandardButton.Yes:
            self.start(lambda: create_fraction(self.client, payload, confirmed=True), self.created)

    def created(self, fraction):
        self.fraction_names.append(fraction['name'])
        self.fractions.addItem(fraction['name'], fraction)
        self.fractions.setCurrentIndex(self.fractions.count()-1)

    def target(self):
        fraction, sample = self.fractions.currentData(), self.samples.currentData()
        if not fraction or not sample:
            raise ValueError('Choose a target sample and Pb composition fraction')
        current = next((r for r in self.currents if r['fraction_id'] == fraction['id'] and r.get('is_current', True)), None)
        return {**fraction, 'sample_id': sample['id'], 'lab_id': self.lab.text().strip(),
                'expected_current_id': current.get('revision_id', current.get('id')) if current else None}

    def prepare(self):
        try:
            if self.pairs.currentData() is None:
                raise ValueError('Confirm a pair first')
            target = self.target()
            self.workspace.window.settings.setValue('database/pbcomp_lab', self.lab.text().strip())
            session = CompositionSession.from_dict(self.workspace.session.to_dict())
            pair = session.pairs[self.pairs.currentData()]
            self.start(lambda: prepare_publication(self.client, session, pair, target), self.prepared)
        except ValueError as error:
            self.message.setText(str(error))

    def prepared(self, key):
        self.key, self.conflict = key, False
        spec = self.client.reduction_journal().get(key)
        self.preview.setPlainText(json.dumps(spec['body'], indent=2))
        self.publish_button.setEnabled(True)
        self.retry_button.setEnabled(False)
        self.reload_button.setEnabled(False)
        self.workspace.session.targets[spec.get('sample', spec.get('sample_name', 'Saved pair'))] = {
            'lab_id': spec['lab_id'], 'fraction_id': spec['body']['fraction_id'], 'intent_key': key}
        self.workspace.changed.emit()

    def publish(self):
        if not self.key or self.conflict:
            return
        key = self.key
        def send():
            try:
                return {'ok': send_publication(self.client, key)}
            except PbPublicationError as error:
                return {'error': str(error), 'status': error.status, 'metadata': error.metadata}
        self.start(send, self.published)

    def published(self, outcome):
        if 'ok' in outcome:
            spec = self.client.reduction_journal().get(self.key)
            pair_ic = spec.get('pair_ic')
            if pair_ic in self.workspace.session.runs:
                self.workspace.session.export_identities[pair_ic] = {
                    'revision_id': outcome['ok']['revision']['revision_id'],
                    'publication': spec['publication'],
                    'parameters': spec['export_parameters'],
                    'sample_name': spec['sample'],
                    'fraction_name': spec['fraction_name'],
                }
                self.workspace.changed.emit()
            self.message.setText('Published both measured runs; the Pb ratio revision is current.')
            self.publish_button.setEnabled(False)
            self.retry_button.setEnabled(False)
            self.reload_button.setEnabled(False)
        else:
            self.conflict = outcome['status'] == 409
            self.message.setText(outcome['error'] + ('\nCurrent changed: ' + json.dumps(outcome['metadata']) +
                '\nReload, review the new current and preview again before publishing.' if self.conflict else ''))
            self.publish_button.setEnabled(False)
            self.retry_button.setEnabled(not self.conflict)
            self.reload_button.setEnabled(self.conflict)

    def retry(self):
        self.publish()

    def reload(self):
        # A reload only refreshes metadata. It never replays the old current
        # request with a changed expected pointer; a fresh preview is required.
        self.sample_changed()

    def resume_saved(self, *_):
        key = self.saved.currentData()
        if key:
            self.prepared(key)
