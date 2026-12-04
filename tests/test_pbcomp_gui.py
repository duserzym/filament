"""Offscreen workflow checks; supervisor owns screenshot review."""
import json
import time

import pytest
from numpy.testing import assert_allclose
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
    if w.pb_composition is not None:
        w.pb_composition._timer.stop()
    QtCore.QThreadPool.globalInstance().waitForDone(10000)
    app.processEvents()
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


@pytest.mark.parametrize('size', [(1280, 800), (1440, 900)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_mode_geometry_review_and_measured_run_tables(window, tmp_path, size, theme):
    session = session_pair(tmp_path)
    window.open_paths([r.path for r in session.runs.values()], synchronous=True)
    assert window.reduction_mode == 'pb_composition'
    panel = window.pb_composition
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
    assert panel.pair_table.item(0, 4).text() == 'Confirmed'
    assert [widget.rowCount() for widget in panel.summary_tables] == [1, 1]
    assert panel.summary_tables[0].horizontalHeaderItem(6).text() == '%SE (1σ)'
    assert not hasattr(panel, 'ellipse_plots')
    assert not hasattr(panel, 'result_table')
    assert panel.counts.text().startswith('N1 40')
    assert [panel.tabs.tabText(i) for i in (0, 2)] == ['Import and pairs', 'Run means and export']
    assert window.pb_status_label.text() == '2 runs · 1 pair (1 confirmed)'
    assert 'No runs open' not in window.statusBar().currentMessage()
    for plot in panel.cycle_plots:
        for name in ('left', 'bottom'):
            axis = plot.getAxis(name)
            assert not axis.autoSIPrefix
            assert axis.textPen().color().name() == active_theme().text
            assert axis.labelStyle['color'] == active_theme().text
            assert axis.labelText
            assert axis.label.isVisible()
        assert all(not entry['item'].autoSIPrefix for entry in plot.getPlotItem().axes.values())
    for plot in panel.cycle_plots:
        assert [label.text for _, label in plot.getPlotItem().legend.items] == ['Forced include', 'Intensity filter', '2 SD rejection']
        samples = [sample.item for sample, _ in plot.getPlotItem().legend.items]
        assert samples[1].opts['brush'].color() != samples[2].opts['brush'].color()
    for index in range(panel.tabs.count()):
        panel.tabs.setCurrentIndex(index)
        QtWidgets.QApplication.processEvents()
        assert panel.tabs.width() <= window.width()
        assert panel.tabs.height() < window.height()
    panel.tabs.setCurrentIndex(1)
    QtWidgets.QApplication.processEvents()
    assert not panel.counts.wordWrap()
    assert panel.counts.width() >= panel.counts.fontMetrics().horizontalAdvance(panel.counts.text())
    panel.tabs.setCurrentIndex(2)
    for index, widget in enumerate(panel.summary_tables):
        assert not widget.isHidden()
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
    point = type('Point', (), {'data': lambda self, cycle=cycle: cycle})()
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
    assert not hasattr(panel, 'scheme')
    assert_allclose(restored.result(restored.pairs[0]).ic.means, before.ic.means)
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
    assert panel.pair_table.item(0, 4).text() == 'Confirmed'
    assert '1 pair confirmed, run means ready' in panel.notice.text()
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
        assert panel.pair_table.item(0, 4).text() == ('Confirmed' if confirmed else 'Confirm pairing')
        assert panel._results[0][0].confirmed is confirmed
        # Unconfirmed pairs remain available as a review preview.
        assert [widget.rowCount() for widget in panel.summary_tables] == [1, 1]
        if not confirmed:
            assert 'before export' in panel.notice.text()
    window.set_reduction_mode('idtims')
    assert window.pb_status_label.isHidden()
    assert not window.review_shell.state.isHidden()
    assert window.statusBar().currentMessage() == 'No runs open'
    window.set_reduction_mode('pb_composition')
    assert not window.pb_status_label.isHidden()
    assert window.statusBar().currentMessage() == ''


def test_guidance_measurements_without_spike_and_failure_transition(window, tmp_path):
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    assert 'Drop Phoenix' in panel.notice.text()
    session = session_pair(tmp_path)
    session.spike_index = -1
    panel.restore(session.to_dict())
    panel.recompute(synchronous=True)
    assert '1 pair confirmed, run means ready' in panel.notice.text()
    assert not hasattr(panel, 'spike_picker')
    assert not hasattr(panel, 'scheme')
    assert not hasattr(panel, 'legacy')
    panel.session.assign(0, None)
    panel.refresh()
    panel.edit()
    panel.recompute(synchronous=True)
    assert '1 pair failed' in panel.notice.text()
    assert 'Choose a DS run' in panel.notice.text()
    assert not panel.pair_table.cellWidget(0, 3).isChecked()
    # Even an unpaired run retains its own measured QC summary.
    assert [widget.rowCount() for widget in panel.summary_tables] == [1, 1]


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
    assert 'Save Pb ratio revision' in dialog.message.text()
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


def test_legacy_session_note_and_failed_run_clears_old_values(window, tmp_path):
    session = session_pair(tmp_path)
    legacy = session.to_dict()
    legacy['version'] = 1
    legacy['results'] = [{'composition': 'old stored result'}]
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(legacy)
    panel.recompute(synchronous=True)
    assert 'Stored compositions ignored' in panel.notice.text()
    assert panel.summary_tables[0].item(0, 5) is not None
    run = panel.session.runs[panel.session.pairs[0].ic]
    run.mask = {str(cycle): False for cycle in run.data.cycle_numbers}
    panel.edit()
    panel.recompute(synchronous=True)
    assert panel.summary_tables[0].item(0, 5) is None
    assert 'fewer than two' in panel.summary_tables[0].item(0, 0).text()
    assert panel.summary_tables[1].item(0, 5) is not None


def test_rejected_cycle_click_forces_include_with_visual_history_and_undo(window, tmp_path):
    import pyqtgraph as pg
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session_pair(tmp_path).to_dict())
    panel.recompute(synchronous=True)
    run = panel._selected_run
    initial = panel.session.summary(run)
    for cycle in (1, 3):  # Intensity rejection and 2SD rejection.
        assert not panel._automatic[cycle]
        point = type('Point', (), {'data': lambda self, cycle=cycle: cycle})()
        event = type('Event', (), {'accept': lambda self: None})()
        panel.cycle_clicked(None, [point], event)
        assert panel._accepted[cycle]
        assert run.history[-1]['after_forced'] is True
    assert panel.session.summary(run).N3 == initial.N3 + 2
    assert '2 re-included' in panel.counts.text()
    for plot in panel.cycle_plots:
        scatter = next(i for i in plot.getPlotItem().items if isinstance(i, pg.ScatterPlotItem)
                       and len(i.points()) == initial.N1)
        forced_points = [point for point in scatter.points() if point.data() in (1, 3)]
        assert all(point.symbol() == 'd' and point.size() == 10 for point in forced_points)
    window.undo()
    assert panel.session.summary(run).forced_mask.sum() == 1
    window.redo()
    assert panel.session.summary(run).forced_mask.sum() == 2
    panel.cycle_clicked(None, [point], event)
    assert not panel._accepted[3] and not run.forced.get('3', False)
    assert run.history[-1]['after_forced'] is False


def test_dynamic_timsdp_routes_to_pb_and_ordinary_timsdp_stays_idtims(window, tmp_path):
    from pathlib import Path

    from test_pbcomp_workflow import timsdp_from_workbook
    session = session_pair(tmp_path)
    paths = [timsdp_from_workbook(tmp_path/(Path(run.path).stem + '.TIMSDP'), run.path)
             for run in session.runs.values()]
    ordinary = tmp_path/'Synthetic_ordinary.TIMSDP'
    ordinary.write_text('#HEADER\nVersion,2.0,1.0\nMethodName,Synthetic ordinary\n'
                        '#CYCLES\nCycle,Time,206Pb/204Pb\n1,0,18\n2,1,18.1\n'
                        '#END,AnalysisCompleted\n')
    legacy, imported, problems = gui.MainWindow._read_import_modes([*paths, ordinary])
    assert len(legacy[0]) == 1 and not legacy[1]
    assert len(imported.runs) == 2 and not problems
    assert len(imported.pairs) == 1 and imported.pairs[0].ds
    window.open_paths(paths, synchronous=True)
    assert window.reduction_mode == 'pb_composition'
    assert len(window.pb_composition.session.runs) == 2


def test_published_ratios_remain_pinned_when_exported_offline(window, tmp_path):
    from test_pbcomp_publication import PbServer, Tokens
    from upbdb_fake import LAB

    from rawtims.pbcomp.export import export_composition
    from rawtims.upbdb import Client
    from rawtims.upbdb_pbcomp import prepare_publication, send_publication
    from rawtims_gui.pb_composition_publication import PbCompositionPublishDialog

    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session_pair(tmp_path).to_dict())
    server = PbServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    client.use_token()
    pair = panel.session.pairs[0]
    key = prepare_publication(client, panel.session, pair, {**server.pb_fraction, 'lab_id': LAB,
                                                          'expected_current_id': None})
    outcome = send_publication(client, key)
    dialog = PbCompositionPublishDialog(client, panel)
    dialog.key = key
    dialog.published({'ok': outcome})
    saved = panel.session.export_identities[pair.ic]
    assert saved['revision_id'] == outcome['revision']['revision_id']
    assert 'Pb ratio revision is current' in dialog.message.text()
    record = json.loads(export_composition(panel.session, tmp_path/'published.json').read_text())['records'][0]
    assert record['revision_id'] == saved['revision_id']
    assert record['publication'] == saved['publication']
    dialog.close()


def test_reinclude_can_rescue_insufficient_automatic_set(window, tmp_path):
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session_pair(tmp_path).to_dict())
    panel.session.settings['outlier_sd'] = 1e-9
    panel.review_run()
    assert not any(panel._automatic.values())
    assert 'fewer than two' in panel.counts.text()
    for cycle in (8, 9):
        point = type('Point', (), {'data': lambda self, cycle=cycle: cycle})()
        event = type('Event', (), {'accept': lambda self: None})()
        panel.cycle_clicked(None, [point], event)
    summary = panel.session.summary(panel._selected_run)
    assert summary.N3 == 2 and summary.forced_mask.sum() == 2
    assert '2 re-included' in panel.counts.text()


def test_filter_change_reconciles_forced_cycle_before_save(window, tmp_path):
    window.set_reduction_mode('pb_composition')
    panel = window.pb_composition
    panel.restore(session_pair(tmp_path).to_dict())
    panel.review_run()
    point = type('Point', (), {'data': lambda self: 3})()
    event = type('Event', (), {'accept': lambda self: None})()
    panel.cycle_clicked(None, [point], event)
    assert panel.session.summary(panel._selected_run).forced_mask[2]
    panel.outlier.setValue(5.)
    assert not panel._selected_run.forced and panel._accepted[3]
    window.undo()
    window.redo()
    assert not panel._selected_run.forced and panel._accepted[3]
    reopened = type(panel.session).from_dict(json.loads(json.dumps(panel.session.to_dict())))
    assert reopened.summary(reopened.runs[panel._selected_run.id]).accepted_mask[2]
