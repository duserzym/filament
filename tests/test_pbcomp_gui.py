"""Offscreen workflow checks; supervisor owns screenshot review."""
import json
import time

import pytest
from numpy.testing import assert_allclose
from pbcomp_synthetic import spike_toml
from PySide6 import QtCore, QtWidgets
from test_pbcomp_workflow import session_pair

from rawtims_gui import main as gui
from rawtims_gui.studio.theme import active_theme, build_application

# These tests exercise Qt workers and workbook parsing together. A fresh Qt
# process avoids QObject lifetime state inherited from other GUI test modules.
pytestmark = pytest.mark.isolated


@pytest.fixture
def window(qt_settings_folder):
    app = build_application(['test'], theme_mode='light')
    gui.app_settings().clear()
    w = gui.MainWindow(restore_geometry=False)
    w.unsaved_prompt = lambda _: 'discard'
    yield w
    # Let any pending computations finish before deleting their signal receivers.
    w.pb_composition._timer.stop()
    QtCore.QThreadPool.globalInstance().waitForDone(10000)
    app.processEvents()
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize('size', [(1280, 800), (1440, 900)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_mode_geometry_review_tables_and_ellipses(window, tmp_path, size, theme):
    session = session_pair(tmp_path)
    window.open_paths([r.path for r in session.runs.values()], synchronous=True)
    assert window.reduction_mode == 'pb_composition'
    panel = window.pb_composition
    panel.load_registry(spike_toml(tmp_path/'invented.toml'))
    panel.session.pairs[0].confirmed = True
    panel.edit()
    panel.recompute(synchronous=True)
    window.set_theme(theme)
    window.resize(*size)
    window.show()
    QtWidgets.QApplication.processEvents()
    assert window.width() == size[0] and window.height() == size[1]
    assert panel.pair_table.rowCount() == 1
    assert panel.pair_table.cellWidget(0, 3).isChecked()
    assert panel.pair_table.item(0, 6).text() == 'Confirmed'
    assert panel.result_table.rowCount() == 1
    assert panel.result_table.horizontalHeaderItem(2).text() == '± 2σ'
    assert len(panel.ellipse_plots[0].listDataItems()) == 2
    assert panel.counts.text().startswith('N1 40')
    assert [panel.tabs.tabText(i) for i in (0, 2)] == ['Import and pairs', 'Results and export']
    assert window.pb_status_label.text() == '2 runs · 1 pair (1 confirmed)'
    assert 'No runs open' not in window.statusBar().currentMessage()
    for plot in (*panel.cycle_plots, *panel.ellipse_plots):
        for name in ('left', 'bottom'):
            axis = plot.getAxis(name)
            assert not axis.autoSIPrefix
            assert axis.textPen().color().name() == active_theme().text
            assert axis.labelStyle['color'] == active_theme().text
            assert axis.labelText
            assert axis.label.isVisible()
        assert all(not entry['item'].autoSIPrefix for entry in plot.getPlotItem().axes.values())
    for plot in panel.ellipse_plots:
        line, dot = plot.listDataItems()
        assert line.opts['pen'].color().name() == active_theme().accent
        assert dot.opts['brush'].color().name() == active_theme().accent
    for plot in panel.cycle_plots:
        assert [label.text for _, label in plot.getPlotItem().legend.items] == ['Intensity filter', '2 SD rejection']
        samples = [sample.item for sample, _ in plot.getPlotItem().legend.items]
        assert samples[0].opts['brush'].color() != samples[1].opts['brush'].color()
    for index in range(panel.tabs.count()):
        panel.tabs.setCurrentIndex(index)
        QtWidgets.QApplication.processEvents()
        assert panel.tabs.width() <= window.width()
        assert panel.tabs.height() < window.height()
    assert panel.result_table.horizontalScrollBar().maximum() > 0
    panel.disclosure.setChecked(True)
    assert not panel.run_tables.isHidden()
    panel.tabs.setCurrentIndex(1)
    QtWidgets.QApplication.processEvents()
    assert not panel.counts.wordWrap()
    assert panel.counts.width() >= panel.counts.fontMetrics().horizontalAdvance(panel.counts.text())
    panel.tabs.setCurrentIndex(2)
    for index, widget in enumerate(panel.summary_tables):
        panel.run_tables.setCurrentIndex(index)
        QtWidgets.QApplication.processEvents()
        assert widget.horizontalScrollBar().maximum() > 0
        for column in range(widget.columnCount()):
            text = widget.horizontalHeaderItem(column).text()
            assert widget.columnWidth(column) >= widget.horizontalHeader().fontMetrics().horizontalAdvance(text) + 16
            cell = widget.item(0, column)
            assert widget.columnWidth(column) >= widget.fontMetrics().horizontalAdvance(cell.text()) + 6
    # Mask click route carries cycle number, not a plot row or sort position.
    run = panel._selected_run
    cycle = 8
    accepted = panel._accepted[cycle]
    point = type('Point', (), {'data': lambda self: cycle})()
    event = type('Event', (), {'accept': lambda self: None})()
    panel.cycle_clicked(None, [point], event)
    assert run.mask[str(cycle)] is not accepted
    window.undo()
    assert str(cycle) not in run.mask
    window.redo()
    assert run.history[-1]['cycle'] == cycle


def test_save_reopen_mode_pair_masks_settings_offline(window, tmp_path):
    source = session_pair(tmp_path)
    window.open_paths([r.path for r in source.runs.values()], synchronous=True)
    panel = window.pb_composition
    panel.load_registry(spike_toml(tmp_path/'invented.toml'))
    panel.session.pairs[0].confirmed = True
    panel.session.settings['scheme'] = 'rudge_exponential'
    panel.session.runs[panel.session.pairs[0].ic].toggle(8, True)
    panel.edit()
    before = panel.session.result(panel.session.pairs[0])
    path = window.save_session_as(tmp_path/'invented.rawtims')
    assert path is not None and not window.is_modified()
    from pathlib import Path
    original_bytes = {run.data.file_name: Path(run.path).read_bytes() for run in source.runs.values()}
    for run in source.runs.values():
        Path(run.path).unlink()
    window.new_session()
    assert window.reduction_mode == 'idtims'
    window.open_session(path, synchronous=True)
    assert window.reduction_mode == 'pb_composition'
    restored = window.pb_composition.session
    assert restored.pairs[0].confirmed
    assert restored.settings['scheme'] == 'rudge_exponential'
    assert panel.scheme.currentData() == 'rudge_exponential'
    assert panel.scheme.currentText() == 'Rudge exponential (exact)'
    assert_allclose(restored.result(restored.pairs[0]).ratios, before.ratios)
    assert not window.is_modified()
    assert json.loads(path.read_text())['presentation']['reduction_mode'] == 'pb_composition'
    # Reimporting verified identical originals in a new location repairs the
    # publication path while preserving the reviewed pair and its mask history.
    moved = tmp_path/'moved'
    moved.mkdir()
    for name, data in original_bytes.items():
        (moved/name).write_bytes(data)
    window.open_paths([str(moved)], synchronous=True)
    assert restored.pairs[0].confirmed
    assert restored.runs[restored.pairs[0].ic].history[-1]['cycle'] == 8
    assert all(Path(run.path).parent == moved for run in restored.runs.values())


def test_confirmation_toggle_refresh_results_and_mode_status(window, tmp_path):
    session = session_pair(tmp_path)
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session.to_dict())
    panel.recompute(synchronous=True)
    panel.refresh()
    assert window.pb_status_label.text() == '2 runs · 1 pair (1 confirmed)'
    assert panel.pair_table.cellWidget(0, 3).isChecked()
    assert panel.pair_table.item(0, 6).text() == 'Confirmed'
    assert '1 pair confirmed, results ready' in panel.notice.text()
    assert window.review_shell.state.isHidden()
    for confirmed in (False, True):
        panel.pair_table.cellWidget(0, 3).setChecked(confirmed)
        assert panel.session.pairs[0].confirmed is confirmed
        assert window.workspace.presentation['pb_composition']['pairs'][0]['confirmed'] is confirmed
        assert window.pb_status_label.text() == f'2 runs · 1 pair ({int(confirmed)} confirmed)'
        assert panel._timer.isActive()
        deadline = time.monotonic() + 8
        while not panel._results_current and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(.005)
        assert panel._results_current
        assert panel.pair_table.item(0, 6).text() == ('Confirmed' if confirmed else 'Confirm pairing')
        assert panel._results[0][0].confirmed is confirmed
        # Unconfirmed pairs remain available as a review preview.
        assert panel.result_table.rowCount() == 1
        if not confirmed:
            assert 'before export' in panel.notice.text()
    window.set_reduction_mode('idtims')
    assert window.pb_status_label.isHidden()
    assert not window.review_shell.state.isHidden()
    assert window.statusBar().currentMessage() == 'No runs open'
    window.set_reduction_mode('pb_composition')
    assert not window.pb_status_label.isHidden()
    assert window.statusBar().currentMessage() == ''


def test_guidance_scheme_ids_and_failure_transition(window, tmp_path):
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    assert 'Drop Phoenix' in panel.notice.text()
    session = session_pair(tmp_path)
    session.spike_index = -1
    panel.restore(session.to_dict())
    panel.recompute(synchronous=True)
    assert 'No spike selected' in panel.notice.text()
    assert panel.scheme.currentText() == 'Hamelin linear (2025 scheme)'
    assert panel.scheme.currentData() == 'hamelin_linear_2025'
    panel.scheme.setCurrentIndex(1)
    assert panel.session.to_dict()['settings']['scheme'] == 'rudge_exponential'
    exported = json.loads(json.dumps(panel.session.to_dict()))
    assert exported['settings']['scheme'] == 'rudge_exponential'
    panel.restore(exported)
    assert panel.scheme.currentText() == 'Rudge exponential (exact)'
    panel.spike_picker.setCurrentIndex(0)
    panel.recompute(synchronous=True)
    assert '1 pair confirmed, results ready' in panel.notice.text()
    panel.session.assign(0, None)
    panel.refresh()
    panel.edit()
    panel.recompute(synchronous=True)
    assert '1 pair failed' in panel.notice.text()
    assert 'Choose a DS run' in panel.notice.text()
    assert not panel.pair_table.cellWidget(0, 3).isChecked()
    assert panel.result_table.rowCount() == 0


def test_publication_dialog_preview_retry_and_conflict_reload(window, tmp_path):
    from test_pbcomp_publication import PbServer, Tokens
    from upbdb_fake import LAB, SAMPLE

    from rawtims.upbdb import Client
    from rawtims_gui.pb_composition_publication import PbCompositionPublishDialog
    session = session_pair(tmp_path)
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session.to_dict())
    server = PbServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    client.use_token()
    dialog = PbCompositionPublishDialog(client, panel)
    # Explicit choices; no modal dialogs or live data.
    dialog.samples.blockSignals(True)
    dialog.samples.addItem('Synthetic sample', {'id': SAMPLE, 'name': 'Synthetic sample'})
    dialog.samples.blockSignals(False)
    dialog.fractions.addItem('Synthetic L3', server.pb_fraction)
    dialog.lab.setText(LAB)
    dialog.prepare()
    def wait():
        deadline = time.monotonic() + 8
        while dialog.busy and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(.005)
        assert not dialog.busy
    wait()
    assert dialog.key and dialog.publish_button.isEnabled()
    server.fail_revision = True
    dialog.publish()
    wait()
    assert 'Save Pb composition revision' in dialog.message.text()
    assert dialog.retry_button.isEnabled()
    server.pb_current = '00000000-0000-0000-0000-000000000099'
    dialog.retry()
    wait()
    assert dialog.conflict and dialog.reload_button.isEnabled()
    assert not dialog.retry_button.isEnabled()
    assert 'current_id' in dialog.message.text()
    dialog.reload()
    wait()
    assert dialog.key is None and not dialog.publish_button.isEnabled()
    dialog.close()


@pytest.mark.parametrize('step,expected', [('L12', 'l12'), ('L3', ''), ('L1234', '')])
def test_fraction_dialog_suggests_names_and_keeps_invalid_edits_open(window, tmp_path, monkeypatch, step, expected):
    from test_pbcomp_publication import PbServer, Tokens
    from upbdb_fake import LAB, SAMPLE

    from rawtims.upbdb import Client
    from rawtims_gui.pb_composition_publication import PbCompositionPublishDialog
    server = PbServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    client.use_token()
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session_pair(tmp_path).to_dict())
    publish = PbCompositionPublishDialog(client, panel)
    publish.lab.setText(LAB)
    publish.samples.blockSignals(True)
    publish.samples.addItem('Synthetic sample', {'id': SAMPLE, 'name': 'Synthetic sample'})
    publish.samples.blockSignals(False)
    publish.show_fractions(([server.pb_fraction, {**server.pb_fraction, 'name': 'z1', 'run_kind': 'sample'}], []))
    assert publish.fraction_names == ['l3', 'z1']
    def edit(dialog):
        name = dialog.findChild(QtWidgets.QLineEdit, 'fraction_name')
        leach = dialog.findChild(QtWidgets.QLineEdit, 'leach_step')
        buttons = dialog.findChild(QtWidgets.QDialogButtonBox)
        leach.setText(step)
        assert name.text() == expected
        assert '1–3 lowercase letters' in name.toolTip()
        name.setText('Invented invalid name')
        name.textEdited.emit(name.text())
        buttons.accepted.emit()
        assert dialog.result() != QtWidgets.QDialog.DialogCode.Accepted
        assert any('1–3 lowercase letters' in label.text() for label in dialog.findChildren(QtWidgets.QLabel))
        name.setText(expected)
        buttons.accepted.emit()
        return dialog.result()
    monkeypatch.setattr(QtWidgets.QDialog, 'exec', edit)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *_args: QtWidgets.QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(publish, 'start', lambda action, done: done(action()))
    publish.new_fraction()
    assert server.created_fractions[0]['name'] == (expected or 'a1')
    publish.close()
