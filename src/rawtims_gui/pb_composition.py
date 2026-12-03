"""Pb composition workspace: explicit pairs, cycle review and publication."""
from __future__ import annotations

import tomllib
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

from rawtims.pbcomp import load_spike
from rawtims.pbcomp.combine import combine
from rawtims.pbcomp.dynamic import cycle_ratios
from rawtims.pbcomp.export import export_composition
from rawtims.pbcomp.session import (
    RUN_HEADERS,
    TABLE1_HEADERS,
    CompositionSession,
    composition_text,
    result_row,
    run_row,
)
from rawtims_gui.plot_palette import plot_palette
from rawtims_gui.plots import style_plot_axes
from rawtims_gui.studio.theme import active_theme, theme_color
from rawtims_gui.studio.widgets import RoundedPlotWidget
from rawtims_gui.studio.workers import FunctionWorker


def table(headers):
    widget = QtWidgets.QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setAlternatingRowColors(True)
    widget.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.verticalHeader().hide()
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setMinimumSize(0, 100)
    return widget


def item(value):
    cell = QtWidgets.QTableWidgetItem(str(value))
    cell.setToolTip(str(value))
    return cell


def fit_columns(widget):
    """Keep full headers and values readable; overflow scrolls horizontally."""
    header = widget.horizontalHeader()
    header.setStretchLastSection(False)
    header.setResizeContentsPrecision(-1)
    widget.resizeColumnsToContents()
    for column in range(widget.columnCount()):
        title_width = header.fontMetrics().horizontalAdvance(widget.horizontalHeaderItem(column).text()) + 24
        widget.setColumnWidth(column, max(widget.columnWidth(column), header.sectionSizeHint(column), title_width))


def button(layout, label, slot):
    control = QtWidgets.QPushButton(label)
    control.clicked.connect(slot)
    layout.addWidget(control)
    return control


class PbCompositionWidget(QtWidgets.QWidget):
    changed = QtCore.Signal()
    state_changed = QtCore.Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.session = CompositionSession()
        self._updating = False
        self._generation = 0
        self._workers = set()
        self._results = []
        self._results_current = False
        self._import_errors = ''
        self._selected_run = None
        layout = QtWidgets.QVBoxLayout(self)
        header = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel('Pb composition · 207Pb–204Pb double spike')
        header.addWidget(title, 1)
        button(header, 'Choose files…', self.choose_files)
        button(header, 'Choose folder…', self.choose_folder)
        layout.addLayout(header)
        self.notice = QtWidgets.QLabel('Drop Phoenix 208Pb Dyn XLSX runs here. Confirm each IC / DS pair and choose a 74 spike.')
        self.notice.setWordWrap(True)
        self.notice.setMaximumHeight(72)
        self.notice.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self.notice)
        self.tabs = QtWidgets.QTabWidget()
        layout.addWidget(self.tabs, 1)
        self._build_pairs()
        self._build_review()
        self._build_results()
        self._build_settings()
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(90)
        self._timer.timeout.connect(self.recompute)
        self.refresh()

    def _build_pairs(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        self.pair_table = table(['Aliquot', 'IC run', 'DS run', 'Confirm', 'p', 'lambda', 'Status'])
        self.pair_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Interactive)
        self.pair_table.setColumnWidth(1, 230)
        self.pair_table.setColumnWidth(2, 230)
        self.pair_table.setColumnWidth(6, 230)
        layout.addWidget(self.pair_table, 2)
        label = QtWidgets.QLabel('Runs · role is inferred from mean 206Pb/204Pb (< 5 = DS); change it here. Unpaired runs remain visible.')
        label.setWordWrap(True)
        layout.addWidget(label)
        self.run_table = table(['Run', 'Role', 'Pairing', 'Analysis name'])
        self.run_table.setColumnWidth(0, 350)
        layout.addWidget(self.run_table, 1)
        self.tabs.addTab(page, 'Import and pairs')

    def _build_review(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        row = QtWidgets.QHBoxLayout()
        self.run_picker = QtWidgets.QComboBox()
        self.run_picker.setMinimumWidth(150)
        self.run_picker.currentIndexChanged.connect(self.review_run)
        row.addWidget(self.run_picker, 1)
        button(row, 'Undo mask', lambda: self.undo_mask())
        button(row, 'Redo mask', lambda: self.undo_mask(True))
        self.counts = QtWidgets.QLabel()
        self.counts.setWordWrap(False)
        layout.addLayout(row)
        layout.addWidget(self.counts)
        hint = QtWidgets.QLabel('Click a cycle to include or exclude it. Shading: intensity filter / 2 SD rejection. Overrides and undo/redo are saved in session history.')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.cycle_plots = [RoundedPlotWidget(), RoundedPlotWidget()]
        for plot in self.cycle_plots:
            plot.setMinimumHeight(120)
            layout.addWidget(plot, 1)
        self.history = QtWidgets.QLabel()
        self.history.setWordWrap(True)
        layout.addWidget(self.history)
        self.tabs.addTab(page, 'Review')

    def _build_results(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(page)
        self.result_table = table(TABLE1_HEADERS)
        self.result_table.itemSelectionChanged.connect(self.selection_mean)
        layout.addWidget(self.result_table, 2)
        self.mean_label = QtWidgets.QLabel('Select rows for a multivariate weighted mean (display only).')
        self.mean_label.setWordWrap(True)
        layout.addWidget(self.mean_label)
        self.ellipse_plots = [RoundedPlotWidget(), RoundedPlotWidget()]
        row = QtWidgets.QHBoxLayout()
        for plot in self.ellipse_plots:
            plot.setMinimumSize(0, 120)
            row.addWidget(plot, 1)
        layout.addLayout(row, 2)
        self.disclosure = QtWidgets.QToolButton()
        self.disclosure.setText('▸ Run tables · S1 IC / S2 DS')
        self.disclosure.setCheckable(True)
        self.disclosure.toggled.connect(self.show_run_tables)
        layout.addWidget(self.disclosure)
        self.run_tables = QtWidgets.QTabWidget()
        self.summary_tables = [table(RUN_HEADERS), table(RUN_HEADERS)]
        for name, widget in zip(('Table S1 · IC', 'Table S2 · DS'), self.summary_tables):
            self.run_tables.addTab(widget, name)
        self.run_tables.setMaximumHeight(190)
        self.run_tables.hide()
        layout.addWidget(self.run_tables)
        row = QtWidgets.QHBoxLayout()
        button(row, 'Export Excel…', lambda: self.export('.xlsx'))
        button(row, 'Export JSON…', lambda: self.export('.json'))
        row.addStretch()
        button(row, 'Publish to upbdb…', self.publish)
        layout.addLayout(row)
        self.tabs.addTab(page, 'Results and export')

    def _build_settings(self):
        page = QtWidgets.QWidget()
        layout = QtWidgets.QFormLayout(page)
        self.spike_picker = QtWidgets.QComboBox()
        self.spike_picker.setMinimumWidth(150)
        self.spike_picker.currentIndexChanged.connect(self.spike_changed)
        layout.addRow('74 spike version', self.spike_picker)
        row = QtWidgets.QHBoxLayout()
        button(row, 'Load local registry TOML…', self.load_registry)
        button(row, 'Fetch lab spikes from upbdb…', self.fetch_spikes)
        layout.addRow(row)
        self.scheme = QtWidgets.QComboBox()
        self.scheme.addItem('Hamelin linear (2025 scheme)', 'hamelin_linear_2025')
        self.scheme.addItem('Rudge exponential (exact)', 'rudge_exponential')
        self.scheme.currentIndexChanged.connect(self.settings_changed)
        layout.addRow('Uncertainty scheme', self.scheme)
        self.legacy = QtWidgets.QCheckBox('Legacy epsilon mass (reference comparison)')
        self.legacy.toggled.connect(self.settings_changed)
        layout.addRow(self.legacy)
        self.intensity = QtWidgets.QDoubleSpinBox()
        self.intensity.setRange(0, 10)
        self.intensity.setDecimals(4)
        self.intensity.setSingleStep(.05)
        self.intensity.setValue(.2)
        self.intensity.valueChanged.connect(self.settings_changed)
        layout.addRow('Minimum relative intensity', self.intensity)
        self.outlier = QtWidgets.QDoubleSpinBox()
        self.outlier.setRange(.01, 100)
        self.outlier.setDecimals(3)
        self.outlier.setValue(2)
        self.outlier.valueChanged.connect(self.settings_changed)
        layout.addRow('Outlier threshold (SD)', self.outlier)
        note = QtWidgets.QLabel('Both uncertainty schemes are retained in every result. Default: Hamelin linear 2025, corrected epsilon mass, intensity 0.2 and 2 SD. Local registries and saved sessions work offline.')
        note.setWordWrap(True)
        layout.addRow(note)
        self.tabs.addTab(page, 'Settings')

    def choose_files(self):
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(self, 'Phoenix Pb composition runs', '', 'Phoenix (*.xlsx *.XLSX)')
        if paths:
            self.window.open_paths(paths)

    def choose_folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Phoenix run folder')
        if path:
            self.window.open_paths([path])

    def restore(self, data):
        self.session = CompositionSession.from_dict(data)
        self._results = []
        self._results_current = False
        self._import_errors = ''
        self._updating = True
        self.scheme.setCurrentIndex(self.scheme.findData(self.session.settings['scheme']))
        self.intensity.setValue(self.session.settings['min_relative_intensity'])
        self.outlier.setValue(self.session.settings['outlier_sd'])
        self.legacy.setChecked(self.session.settings['legacy_epsilon_mass'])
        self.fill_spikes()
        self._updating = False
        self.refresh()
        self.recompute()

    def install_runs(self, imported, errors=()):
        for key, run in imported.runs.items():
            if key in self.session.runs:
                self.session.runs[key].path = run.path
                self.session.runs[key].data = run.data
            else:
                self.session.runs[key] = run
        self.session.propose_pairs()
        self._import_errors = '; '.join(f'{Path(p).name}: {e}' for p, e in errors)
        self.refresh()
        self.edit()

    def run_label(self, run):
        duplicates = sum(r.data.file_name == run.data.file_name for r in self.session.runs.values())
        return (run.data.file_name if duplicates == 1 else
                f'{run.data.file_name} · {Path(run.path).parent.name} · {run.id[:8]}')

    def edit(self):
        if self._updating:
            return
        self._generation += 1
        self._results_current = False
        self.sync_pairs()
        self.update_notice()
        self.changed.emit()
        self._timer.start()

    def sync_pairs(self):
        results = {pair.ic: (result, error) for pair, result, error in self._results} if self._results_current else {}
        for row, pair in enumerate(self.session.pairs):
            confirm = self.pair_table.cellWidget(row, 3)
            if confirm is not None:
                with QtCore.QSignalBlocker(confirm):
                    confirm.setChecked(pair.confirmed)
            result, error = results.get(pair.ic, (None, None))
            warning = error or ('⚠ p outside 0.05–0.95' if result and not .05 <= result.inversion.p <= .95 else '')
            status = warning or ('Choose a DS run' if not pair.ds else
                                 'Confirmed' if pair.confirmed else 'Confirm pairing')
            self.pair_table.setItem(row, 6, item(status))

    def update_notice(self):
        pairs = self.session.pairs
        if not self.session.runs:
            text = 'Drop Phoenix 208Pb Dyn XLSX runs here. Confirm each IC / DS pair and choose a 74 spike.'
        elif self.session.spike is None:
            text = '⚠ No spike selected. Choose a versioned 74 spike in Settings to calculate results.'
        elif not pairs:
            text = 'Review run roles and choose an IC run to create a pair.'
        elif not self._results_current:
            text = 'Updating pair results…'
        elif failures := [(p, e) for p, r, e in self._results if r is None]:
            pair, error = failures[0]
            text = f'⚠ {len(failures)} pair{"s" if len(failures) != 1 else ""} failed · {pair.sample}: {error}'
        else:
            confirmed = sum(p.confirmed for p in pairs)
            if confirmed:
                text = f'{confirmed} pair{"s" if confirmed != 1 else ""} confirmed, results ready.'
                if remaining := len(pairs) - confirmed:
                    text += f' {remaining} pair{"s" if remaining != 1 else ""} still to confirm.'
            else:
                text = f'{len(pairs)} pair{"s" if len(pairs) != 1 else ""} ready to review. Confirm the pairing before export.'
        if self._import_errors:
            text += f' Import warnings: {self._import_errors}'
        self.notice.setText(text)
        self.notice.setToolTip(text)

    def fill_spikes(self):
        self.spike_picker.clear()
        for spike in self.session.spikes:
            self.spike_picker.addItem(spike['label'])
        self.spike_picker.setCurrentIndex(self.session.spike_index)

    def spike_changed(self, index):
        if not self._updating:
            self.session.spike_index = index
            self.edit()

    def settings_changed(self, *_):
        if self._updating:
            return
        self.session.settings.update(scheme=self.scheme.currentData(), min_relative_intensity=self.intensity.value(),
                                     outlier_sd=self.outlier.value(), legacy_epsilon_mass=self.legacy.isChecked())
        self.edit()

    def load_registry(self, path=None):
        if not isinstance(path, (str, Path)):
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Local 74 spike registry', '', 'Registry (*.toml)')
        if not path:
            return
        try:
            with Path(path).open('rb') as handle:
                raw = tomllib.load(handle)
            spike = raw.get('spike', raw)
            versions = spike.get('versions') or [spike]
            choices = []
            for version in versions:
                data = {**spike, **version}
                data.pop('versions', None)
                parsed = load_spike(data)
                choices.append({'label': f'{parsed.id} / {parsed.version} · local', 'data': data,
                                'version_id': version.get('version_id'), 'content_hash': version.get('content_hash')})
            self.session.spikes = choices
            self.session.spike_index = len(choices) - 1
            self._updating = True
            self.fill_spikes()
            self._updating = False
            self.edit()
        except (OSError, ValueError) as error:
            self.notice.setText(str(error))

    def fetch_spikes(self):
        from rawtims.upbdb_pbcomp import spike_versions
        from rawtims_gui.database_reduction import TaskDialog, connected
        client = connected(self.window)
        if not client:
            return
        lab, ok = QtWidgets.QInputDialog.getText(self, 'Lab spikes', 'Lab UUID',
                                                text=self.window.settings.value('database/pbcomp_lab', ''))
        if not ok or not lab.strip():
            return
        self.window.settings.setValue('database/pbcomp_lab', lab.strip())
        dialog = TaskDialog(self, 'Load 74 spike versions')
        def loaded(choices):
            self.session.spikes = choices
            self.session.spike_index = next((i for i, s in enumerate(choices) if s.get('current')), len(choices)-1)
            self._updating = True
            self.fill_spikes()
            self._updating = False
            self.edit()
            dialog.accept()
        dialog.start(lambda: spike_versions(client, lab.strip()), loaded)
        dialog.exec()

    def refresh(self):
        self._updating = True
        previous_run = self.run_picker.currentData()
        self.run_picker.clear()
        self.run_table.setRowCount(len(self.session.runs))
        paired = {r for p in self.session.pairs if p.ds for r in (p.ic, p.ds)}
        for row, run in enumerate(self.session.runs.values()):
            self.run_picker.addItem(f'{run.role} · {self.run_label(run)}', run.id)
            self.run_table.setItem(row, 0, item(self.run_label(run)))
            role = QtWidgets.QComboBox()
            role.addItems(['IC', 'DS'])
            role.setCurrentText(run.role)
            role.currentTextChanged.connect(lambda value, k=run.id: self.change_role(k, value))
            self.run_table.setCellWidget(row, 1, role)
            self.run_table.setItem(row, 2, item('Paired' if run.id in paired else 'Unpaired'))
            self.run_table.setItem(row, 3, item(run.data.analysis_filename))
        self.run_picker.setCurrentIndex(max(0, self.run_picker.findData(previous_run)))
        self.pair_table.setRowCount(len(self.session.pairs))
        for row, pair in enumerate(self.session.pairs):
            name = QtWidgets.QLineEdit(pair.sample)
            name.editingFinished.connect(lambda r=row, w=name: self.rename_pair(r, w.text()))
            self.pair_table.setCellWidget(row, 0, name)
            for column, role, selected in ((1, 'IC', pair.ic), (2, 'DS', pair.ds)):
                choice = QtWidgets.QComboBox()
                if role == 'DS':
                    choice.addItem('Unpaired', None)
                for run in self.session.runs.values():
                    if run.role == role:
                        choice.addItem(self.run_label(run), run.id)
                        choice.setItemData(choice.count()-1, run.path, QtCore.Qt.ItemDataRole.ToolTipRole)
                choice.setCurrentIndex(choice.findData(selected))
                choice.currentIndexChanged.connect(lambda _, r=row, w=choice, kind=role: self.assign(r, kind, w.currentData()))
                self.pair_table.setCellWidget(row, column, choice)
            confirm = QtWidgets.QCheckBox()
            confirm.setChecked(pair.confirmed)
            confirm.setEnabled(bool(pair.ds))
            confirm.toggled.connect(lambda checked, r=row: self.confirm(r, checked))
            self.pair_table.setCellWidget(row, 3, confirm)
        self._updating = False
        self.sync_pairs()
        self.update_notice()
        self.review_run()
        self.state_changed.emit()

    def rename_pair(self, row, text):
        self.session.pairs[row].sample = text.strip()
        self.edit()

    def change_role(self, run_id, value):
        self.session.runs[run_id].role = value
        self.session.propose_pairs()
        self.refresh()
        self.edit()

    def assign(self, row, role, value):
        if self._updating:
            return
        try:
            if role == 'DS':
                self.session.assign(row, value)
            else:
                pair = self.session.pairs[row]
                other = next(p for p in self.session.pairs if p.ic == value)
                pair.ic, other.ic = other.ic, pair.ic
                pair.confirmed = other.confirmed = False
            self.notice.setText('Pair assignment changed. Confirm the reviewed pairing.')
        except ValueError as error:
            self.notice.setText(str(error))
        self.refresh()
        self.edit()

    def confirm(self, row, value):
        self.session.pairs[row].confirmed = value
        self.edit()

    def recompute(self, synchronous=False):
        self._timer.stop()
        self._generation += 1
        generation = self._generation
        snapshot = CompositionSession.from_dict(self.session.to_dict())
        def install(results):
            if generation == self._generation:
                self.show_results(results)
        if synchronous:
            install(snapshot.results())
            return
        worker = FunctionWorker(snapshot.results)
        worker.signals.succeeded.connect(install)
        worker.signals.failed.connect(lambda message, _: self.notice.setText(message))
        worker.signals.finished.connect(lambda w=worker: self._workers.discard(w))
        self._workers.add(worker)
        QtCore.QThreadPool.globalInstance().start(worker)

    def show_results(self, results):
        live_pairs = {pair.ic: pair for pair in self.session.pairs}
        results = [(live_pairs[pair.ic], result, error) for pair, result, error in results]
        self._results = results
        self._results_current = True
        self.result_table.setRowCount(sum(r is not None for _, r, _ in results))
        self._result_rows = []
        result_row_index = 0
        for row, (pair, result, error) in enumerate(results):
            if row < self.pair_table.rowCount():
                self.pair_table.setItem(row, 4, item(f'{result.inversion.p:.6g}' if result else '—'))
                self.pair_table.setItem(row, 5, item(f'{result.inversion.lambda_:.6g}' if result else '—'))
            if result is None:
                continue
            values = result_row(pair.sample, result)
            texts = [values[0]]
            for index in range(1, 11, 2):
                texts.extend(composition_text(values[index], values[index + 1]))
            texts.extend(f'{value:.8g}' for value in values[11:])
            for column, text in enumerate(texts):
                self.result_table.setItem(result_row_index, column, item(text))
            self._result_rows.append((pair, result))
            result_row_index += 1
        for role, widget in zip(('ic', 'ds'), self.summary_tables):
            runs = [r for r in self.session.runs.values() if r.role.lower() == role]
            widget.setRowCount(len(runs))
            for row, run in enumerate(runs):
                try:
                    values = run_row(run.data.file_name, self.session.summary(run))
                    for column, value in enumerate(values):
                        widget.setItem(row, column, item(f'{value:.10g}' if isinstance(value, float) else value))
                except ValueError as error:
                    widget.setItem(row, 0, item(f'{run.data.file_name}: {error}'))
            fit_columns(widget)
        fit_columns(self.result_table)
        self.sync_pairs()
        self.update_notice()
        self.review_run()
        self.plot_ellipses()
        self.selection_mean()
        self.state_changed.emit()

    def review_run(self, *_):
        if self._updating:
            return
        run = self.session.runs.get(self.run_picker.currentData())
        self._selected_run = run
        palette = plot_palette()
        for i, plot in enumerate(self.cycle_plots):
            plot.clear()
            plot.setBackground(palette.background)
            plot.setLabel('left', ('206Pb/204Pb', '207Pb/204Pb')[i])
            plot.setLabel('bottom', 'Cycle')
            self.style_axes(plot)
            legend = plot.addLegend(offset=(8, 8), colCount=2, labelTextColor=palette.text,
                                    brush=pg.mkBrush(palette.background), pen=pg.mkPen(None))
            legend.clear()
            legend.setBrush(pg.mkBrush(palette.background))
            legend.setLabelTextColor(palette.text)
            for color, name in ((palette.band2sigma, 'Intensity filter'), (palette.preview, '2 SD rejection')):
                brush = theme_color(color)
                brush.setAlpha(65)
                sample = pg.ScatterPlotItem([], [], symbol='s', size=10, brush=brush, pen=pg.mkPen(None))
                legend.addItem(sample, name)
        if run is None:
            self.counts.clear()
            return
        n = len(run.data.cycle_numbers)
        try:
            summary = self.session.summary(run)
            accepted, intensity = summary.accepted_mask, summary.intensity_mask
            automatic = np.zeros(n, bool)
            automatic[intensity] = summary.outlier_mask
            self.counts.setText(f'N1 {summary.N1} · N2 {summary.N2} · N3 {summary.N3}')
        except ValueError as error:
            accepted = np.array([run.mask.get(str(c), True) for c in run.data.cycle_numbers])
            intensity, automatic = np.ones(n, bool), np.ones(n, bool)
            self.counts.setText(str(error))
        values = cycle_ratios(run.data, intensity)
        self._accepted = dict(zip(map(int, run.data.cycle_numbers), map(bool, accepted)))
        for i, plot in enumerate(self.cycle_plots):
            for mask, color in ((~intensity, palette.band2sigma), (intensity & ~automatic, palette.preview)):
                # Coalesce adjacent rejected cycles, keeping rendering bounded.
                indices = np.flatnonzero(mask)
                groups = np.split(indices, np.flatnonzero(np.diff(indices) > 1) + 1)
                for group in groups:
                    if len(group):
                        brush = theme_color(color)
                        brush.setAlpha(65)
                        region = pg.LinearRegionItem([run.data.cycle_numbers[group[0]]-.45,
                                                      run.data.cycle_numbers[group[-1]]+.45],
                                                     movable=False, brush=brush, pen=pg.mkPen(None))
                        region.setZValue(-5)
                        plot.addItem(region)
            scatter = pg.ScatterPlotItem([{'pos': (int(cycle), float(value)), 'data': int(cycle),
                'brush': pg.mkBrush(palette.included if keep else palette.excluded), 'pen': pg.mkPen(None), 'size': 7}
                for cycle, value, keep in zip(run.data.cycle_numbers, values[i], accepted) if np.isfinite(value)])
            scatter.sigClicked.connect(self.cycle_clicked)
            plot.addItem(scatter)
        last = run.history[-1] if run.history else None
        self.history.setText(f'{len(run.mask)} manual overrides · {len(run.history)} history edits' +
                             (f" · last: cycle {last['cycle']} {'included' if last['after'] else 'excluded'}" if last else ''))

    def cycle_clicked(self, _, points, event):
        if points and self._selected_run:
            cycle = points[0].data()
            self._selected_run.toggle(cycle, self._accepted[cycle])
            self.review_run()
            self.edit()
            event.accept()

    def undo_mask(self, redo=False):
        if self._selected_run:
            self._selected_run.undo_edit(redo)
            self.review_run()
            self.edit()

    def plot_ellipses(self):
        palette = plot_palette()
        accent = active_theme().accent
        angle = np.linspace(0, 2*np.pi, 121)
        circle = np.array([np.cos(angle), np.sin(angle)])
        for plot, indices, labels, rho_index in zip(self.ellipse_plots, ((0, 1), (4, 5)),
                (('206Pb/204Pb', '207Pb/204Pb'), ('207Pb/206Pb', '208Pb/206Pb')), (0, 2)):
            plot.clear()
            plot.setBackground(palette.background)
            plot.setLabel('bottom', labels[0])
            plot.setLabel('left', labels[1])
            self.style_axes(plot)
            for pair, result, _ in self._results:
                if result is None:
                    continue
                center = result.ratios[list(indices)]
                sigmas = result.sigma2[list(indices)] / 2
                covariance = np.diag(sigmas**2)
                covariance[0, 1] = covariance[1, 0] = result.rhos[rho_index] * np.prod(sigmas)
                eig, vec = np.linalg.eigh(covariance)
                if np.min(eig) < 0:
                    continue
                ellipse = center[:, None] + 2 * vec @ np.diag(np.sqrt(eig)) @ circle
                color = accent if pair.confirmed else palette.muted
                plot.plot(*ellipse, pen=pg.mkPen(color, width=1.5))
                dot = pg.ScatterPlotItem([center[0]], [center[1]], size=5, brush=color, pen=pg.mkPen(None))
                dot.setToolTip(pair.sample)
                plot.addItem(dot)

    @staticmethod
    def style_axes(plot):
        style_plot_axes(plot, text_color=plot_palette().text)
        for axis in plot.getPlotItem().axes.values():
            axis['item'].enableAutoSIPrefix(False)

    def selection_mean(self):
        if not hasattr(self, '_result_rows'):
            return
        selected = sorted({i.row() for i in self.result_table.selectedIndexes()})
        rows = [self._result_rows[i][1] for i in selected if i < len(self._result_rows)]
        if not rows:
            self.mean_label.setText('Select rows for a multivariate weighted mean (display only).')
            return
        try:
            mean = combine(rows)
            values = [f'{v} ± {s}' for v, s in (composition_text(x, 2*np.sqrt(var))
                       for x, var in zip(mean.value, np.diag(mean.covariance)))]
            self.mean_label.setText(f"Weighted mean of selected ({mean.n}) · " + '; '.join(values) +
                                   f' · MSWD {mean.MSWD if mean.MSWD is not None else "—"} · relative overdispersion {mean.overdispersion_rel:.5g}')
        except ValueError as error:
            self.mean_label.setText(str(error))

    def show_run_tables(self, visible):
        self.run_tables.setVisible(visible)
        self.disclosure.setText(('▾' if visible else '▸') + ' Run tables · S1 IC / S2 DS')

    def export(self, suffix, path=None):
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, 'Export confirmed Pb compositions',
                                                          'pb-composition' + suffix, f'Composition (*{suffix})')
        if path:
            try:
                export_composition(self.session, path)
                self.notice.setText(f'Exported confirmed pairs to {Path(path).name}')
            except (ValueError, OSError) as error:
                self.notice.setText(str(error))

    def publish(self):
        from rawtims_gui.database_reduction import connected
        from rawtims_gui.pb_composition_publication import PbCompositionPublishDialog
        client = connected(self.window)
        if client:
            PbCompositionPublishDialog(client, self).exec()
