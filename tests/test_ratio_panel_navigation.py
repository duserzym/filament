"""Navigation through the shared panel contract, independent of its painting."""
import math
import sys
from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from shiboken6 import isValid

from rawtims import session as session_io
from rawtims.analysis import Analysis, replay
from rawtims.fractions import Fraction
from rawtims.mapping import propose_mapping
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.readers.functions import build_functions
from rawtims_gui import main as gui
from rawtims_gui.correlations import CorrelationPanel
from rawtims_gui.studio.theme import build_application
from rawtims_gui.workspace import Workspace


def settle():
    for _ in range(5):
        QtWidgets.QApplication.processEvents()


def synthetic_analysis(element, frozen=False):
    keys = (['206/204 D', '206/205 D', '207/205 D', '204/205 D',
             '208/205 D', '206/207 D', '202/205 D'] if element == 'Pb' else
            ['238/235 oxide R18 0.00206', '233/235 oxide R18 0.00206',
             '234/235 D', '236/235 D', '238/233 oxide R18 0.00206',
             '234/233 D', '236/233 D'])
    keys += ['206 D' if element == 'Pb' else '238 D']
    rng = np.random.default_rng(61223)
    n = 24
    values = np.arange(1., 9.) * (1 + rng.normal(0, .001, (n, 8)))
    run = Run('synthetic-navigation',
              RawFile('SYNTHETIC.raw', 'SYNTHETIC.raw', 0, 'ab' * 32, 'ionvantage_xls'),
              element, RunMetadata(), tuple(build_functions(keys)),
              np.arange(1, n + 1), np.repeat([1, 2, 3], n // 3),
              np.arange(n, dtype=float), values, np.zeros(values.shape, dtype=bool))
    analysis = Analysis(run)
    analysis.set_mapping(propose_mapping(analysis))
    if frozen:
        return replay(run, [*analysis.history,
                            {'op': 'toggle_cycles', 'cycles': [0], 'keys': [keys[0]],
                             'include': False, 'changed': [[0, keys[0]]]}])
    return analysis


@pytest.fixture(params=['wall', 'classic'])
def viewer(request, tmp_path, monkeypatch, qt_settings_folder):
    build_application(['ratio-panel-navigation'], theme_mode='light')
    settings = QtCore.QSettings(str(tmp_path / 'navigation.ini'), QtCore.QSettings.Format.IniFormat)
    monkeypatch.setattr(gui, 'app_settings', lambda: settings)
    window = gui.MainWindow(restore_geometry=False, layout=request.param)
    window.resize(1440, 1000)
    window.show()
    QtWidgets.QApplication.setActiveWindow(window)
    yield window
    window.unsaved_prompt = lambda _: 'discard'
    window.close()
    window.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


def install(window, element, tmp_path, *, frozen=False, dirty=False):
    analysis = synthetic_analysis(element, frozen)
    fraction = Fraction('SYNTHETIC navigation', **{'pb' if element == 'Pb' else 'u': analysis})
    window.workspace.fractions = [fraction]
    window.fraction_list.set_fractions([fraction], None)
    window.select_run(fraction, element)
    window.set_plotted(analysis.ratio_keys, 'ratios')
    if not frozen:
        # Keep both undo and redo available during navigation.
        window.request_toggle(analysis.ratio_keys[0], [2])
        window.request_toggle(analysis.ratio_keys[0], [4])
        window.undo()
    window.request_select(analysis.ratio_keys[0], [5, 7], False)
    if not dirty:
        window.session_path = tmp_path / 'synthetic.rawtims'
        window._saved_fingerprint = session_io.session_fingerprint(window.workspace.session_state(), window.session_path)
    settle()
    assert analysis.frozen == frozen
    assert window.is_modified() == dirty
    return analysis


def snapshot(window):
    a = window.analysis
    return {
        'included': a.included.copy(), 'effective': a.effective.copy(),
        'blocks': a.block_included.copy(), 'values': a.values.copy(),
        'history': deepcopy(a.history), 'redo': deepcopy(a.redo_history),
        'history_count': a.history_count, 'revision': a.selection_revision,
        'frozen': a.frozen, 'mapping': deepcopy(a.mapping),
        'selection': set(window.selection), 'last_row': window.last_row,
        'fingerprint': session_io.session_fingerprint(window.workspace.session_state(), window.session_path),
        'dirty': window.is_modified(), 'preview': window.preview,
    }


def assert_unchanged(window, before):
    after = snapshot(window)
    for name in ('included', 'effective', 'blocks', 'values'):
        np.testing.assert_array_equal(after.pop(name), before[name])
    assert after == {key: value for key, value in before.items() if key not in ('included', 'effective', 'blocks', 'values')}


def card(window, key):
    wall = window.plot_wall
    return wall.navigation_widget(wall.plot(key))


def assert_in_view(window, key):
    widget = card(window, key)
    viewport = window.plot_wall.viewport()
    rect = QtCore.QRect(widget.mapTo(viewport, QtCore.QPoint()), widget.size())
    assert widget.isVisibleTo(window)
    assert viewport.rect().contains(rect)


@pytest.mark.parametrize('element', ['Pb', 'U'])
@pytest.mark.parametrize('frozen,dirty', [(False, False), (False, True), (True, False)])
@pytest.mark.parametrize('pair', [False, True])
def test_signals_open_ratios_focus_and_preserve_state(viewer, tmp_path, monkeypatch, element, frozen, dirty, pair):
    a = install(viewer, element, tmp_path, frozen=frozen, dirty=dirty)
    current = []
    monkeypatch.setattr(viewer.correlation_panel, 'set_current', current.append)
    row, column = a.ratio_keys[-2:]
    for mode in ('table', 'intensities', 'distributions', 'ratios'):
        viewer.set_plot_mode(mode)
        before = snapshot(viewer)
        if pair:
            viewer.correlation_panel.pairActivated.emit(row, column)
        else:
            viewer.correlation_panel.ratioActivated.emit(row)
        settle()
        assert viewer.plot_mode == viewer.plot_kind == 'ratios'
        assert viewer.view_stack.currentWidget() is viewer.plot_wall
        assert viewer.focus_key == current[-1] == row
        assert card(viewer, row).hasFocus()
        assert_in_view(viewer, row)
        assert_unchanged(viewer, before)


@pytest.mark.parametrize('element', ['Pb', 'U'])
@pytest.mark.parametrize('pair', [False, True])
def test_hidden_ratios_are_enabled_without_editing(viewer, tmp_path, element, pair):
    a = install(viewer, element, tmp_path, frozen=True)
    row, column = a.ratio_keys[-2:]
    viewer.set_plotted(a.ratio_keys[:-2], 'ratios')
    viewer.set_plot_mode('intensities')
    before = snapshot(viewer)
    if pair:
        viewer.correlation_panel.pairActivated.emit(row, column)
    else:
        viewer.correlation_panel.ratioActivated.emit(row)
    settle()
    assert row in viewer.plotted_keys('ratios')
    if pair:
        assert column in viewer.plotted_keys('ratios')
    assert viewer.focus_key == row
    assert_in_view(viewer, row)
    checked = {viewer.function_list.item(i).data(QtCore.Qt.ItemDataRole.UserRole)
               for i in range(viewer.function_list.count())
               if viewer.function_list.item(i).checkState() == QtCore.Qt.CheckState.Checked}
    assert checked == set(viewer.plotted_keys('ratios'))
    assert_unchanged(viewer, before)


@pytest.mark.parametrize('element', ['Pb', 'U'])
def test_pair_keeps_both_cards_visible_when_they_fit(viewer, tmp_path, element):
    install(viewer, element, tmp_path)
    viewer.resize(1440, 1200)
    settle()
    row, column = viewer.plotted_keys()[-2:]
    pair = card(viewer, row).geometry().united(card(viewer, column).geometry())
    assert pair.height() <= viewer.plot_wall.viewport().height()
    viewer.correlation_panel.pairActivated.emit(row, column)
    settle()
    # This tall viewport fits two adjacent cards in both layouts.
    assert_in_view(viewer, row)
    assert_in_view(viewer, column)
    assert card(viewer, row).hasFocus()


def test_maximised_wall_card_does_not_hide_navigation_target(viewer, tmp_path):
    a = install(viewer, 'Pb', tmp_path)
    viewer.resize(1440, 1200)
    settle()
    row, column = viewer.plotted_keys()[-2:]
    if viewer.layout_name == 'wall':
        viewer.review_shell.toggle_card(card(viewer, a.ratio_keys[0]))
    before = snapshot(viewer)
    viewer.correlation_panel.pairActivated.emit(row, column)
    settle()
    assert_in_view(viewer, row)
    assert_in_view(viewer, column)
    assert_unchanged(viewer, before)


def test_navigation_keeps_preview_prioritises_row_and_allows_scrolling(viewer, tmp_path):
    a = install(viewer, 'Pb', tmp_path)
    row, column = a.ratio_keys[-2:]
    viewer.set_plotted(a.ratio_keys[:-2], 'ratios')
    viewer.preview_rule()
    assert viewer.preview is not None
    viewer.resize(1440, 700)
    settle()
    before = snapshot(viewer)
    viewer.correlation_panel.pairActivated.emit(row, column)
    settle()
    assert_in_view(viewer, row)
    assert_unchanged(viewer, before)
    bar = viewer.plot_wall.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    settle()
    assert bar.value() == 0
    # A later picker edit may remove the companion before a layout update.
    viewer.set_plotted([row])
    settle()
    assert viewer.focus_key == row


def test_current_follows_other_routes_and_clears_without_signal_loops(viewer, tmp_path, monkeypatch):
    a = install(viewer, 'Pb', tmp_path)
    panel = viewer.correlation_panel
    current, activated = [], []
    original = panel.set_current

    def record(key):
        current.append(key)
        original(key)

    monkeypatch.setattr(panel, 'set_current', record)
    panel.ratioActivated.connect(lambda key: activated.append(key))
    panel.pairActivated.connect(lambda row, col: activated.append((row, col)))
    key = a.ratio_keys[2]
    viewer.plot_wall.plot(key).focused.emit(key)
    assert current[-1] == key
    viewer.request_select(a.ratio_keys[3], [5], False)
    assert current[-1] == a.ratio_keys[3]
    viewer.set_plotted([a.ratio_keys[0]])
    assert current[-1] == a.ratio_keys[0]
    viewer.open_distributions(key)
    viewer.distribution_workspace.step(1)
    assert current[-1] == viewer.distribution_workspace.key
    viewer.set_plot_mode('intensities')
    assert current[-1] is None
    viewer.set_plot_mode('ratios')
    viewer.set_plotted(a.ratio_keys)
    target = card(viewer, a.ratio_keys[-1])
    target.setFocus(QtCore.Qt.FocusReason.TabFocusReason)
    settle()
    assert viewer.focus_key == current[-1] == a.ratio_keys[-1]
    before = snapshot(viewer)
    QtTest.QTest.keyClick(target, QtCore.Qt.Key.Key_Tab)
    settle()
    assert_unchanged(viewer, before)
    viewer.set_plotted([])
    assert current[-1] is None
    viewer._install_workspace(Workspace(), None, None)
    assert current[-1] is None
    assert not activated


@pytest.mark.parametrize('element', ['Pb', 'U'])
@pytest.mark.parametrize('height', [700, 1000])
def test_all_seven_rows_and_matrix_match_analysis_and_keep_height(viewer, tmp_path, element, height):
    a = install(viewer, element, tmp_path)
    panel = viewer.correlation_panel
    panel.fit_height(height)
    fixed = panel.height()
    assert len(a.ratio_keys) == 7
    for action in (lambda: None,
                   lambda: a.toggle_cycles([8], [a.ratio_keys[0]], False),
                   lambda: a.set_setting('stat_mode', 'geometric'),
                   lambda: a.toggle_block(2)):
        action()
        panel.refresh(a)
        data = a.correlation_matrix()
        keys = data['keys']
        expected = []
        for key in keys[:7]:
            stats = a.stats(key)
            badge = '●' if key in a.group_keys else '○'
            expected.append((badge + ' ' + key.split(' ')[0],
                             format(stats.mean, '.6g') if math.isfinite(stats.mean) else '—',
                             format(2 * stats.se, '.3g') if math.isfinite(stats.se) else '—',
                             str(stats.n_used)))
        assert panel.summary.rows == expected
        for widget in (panel.summary, panel.matrix):
            assert widget.shown == list(range(7))
            assert widget.data['keys'] == keys
            for name in ('rho', 'n', 'overlap', 'mismatch'):
                np.testing.assert_array_equal(widget.data[name], data[name])
            assert widget.accessibleName()
            assert widget.accessibleDescription()
        panel.set_current(keys[-1])
        QtTest.QTest.mouseMove(panel.summary)
        settle()
        assert panel.height() == panel.minimumHeight() == panel.maximumHeight() == fixed
    panel.refresh(None)
    settle()
    assert panel.height() == fixed
    panel.refresh(a)
    settle()
    assert panel.height() == fixed


def test_set_current_never_emits_activation(viewer):
    panel = CorrelationPanel()
    a = synthetic_analysis('Pb')
    panel.refresh(a)
    activated = []
    panel.ratioActivated.connect(lambda key: activated.append(key))
    panel.pairActivated.connect(lambda row, col: activated.append((row, col)))
    for key in (*a.ratio_keys, None):
        panel.set_current(key)
    assert not activated


def test_activation_keeps_the_open_inspector_tab(viewer, tmp_path):
    a = install(viewer, 'Pb', tmp_path)
    tabs = viewer.inspector_tabs
    index = next(i for i in range(tabs.count()) if tabs.tabText(i) == 'Corrections')
    tabs.setCurrentIndex(index)
    viewer.correlation_panel.ratioActivated.emit(a.ratio_keys[2])
    settle()
    assert viewer.focus_key == a.ratio_keys[2]
    assert tabs.currentIndex() == index


@pytest.mark.parametrize('width', [430, 700, 1100])
@pytest.mark.parametrize('height', [700, 1000])
def test_every_visible_place_sends_its_own_ratio(qt_settings_folder, width, height):
    build_application(['ratio-panel-input'], theme_mode='light')
    a = synthetic_analysis('Pb', frozen=True)
    panel = CorrelationPanel()
    panel.fit_height(height)
    fixed = panel.height()
    panel.resize(width, fixed)
    panel.refresh(a)
    panel.show()
    settle()
    ratios, pairs = [], []
    panel.ratioActivated.connect(ratios.append)
    panel.pairActivated.connect(lambda row, col: pairs.append((row, col)))
    keys = [panel.matrix.data['keys'][i] for i in panel.matrix.shown]
    assert len(keys) == 7

    def click(surface, rect):
        assert surface.rect().contains(rect.toAlignedRect().adjusted(1, 1, -1, -1))
        QtTest.QTest.mouseClick(surface, QtCore.Qt.MouseButton.LeftButton, pos=rect.center().toPoint())

    for i in range(7):
        click(panel.summary, panel.summary._row_rect(i))
        click(panel.matrix, panel.matrix._matrix_row_heading_rect(i))
        click(panel.matrix, panel.matrix._matrix_col_heading_rect(i))
    assert ratios == [key for key in keys for _ in range(3)] and not pairs
    for i in range(7):
        for j in range(7):
            click(panel.matrix, panel.matrix._matrix_cell_rect(i, j))
    assert pairs == [(r, c) for r in keys for c in keys if r != c]
    assert len(ratios) == 21 and panel.height() == fixed
    panel.close()


def test_keyboard_moves_and_activates(qt_settings_folder):
    app = build_application(['ratio-panel-keys'], theme_mode='light')
    a = synthetic_analysis('Pb')
    panel = CorrelationPanel()
    panel.resize(900, panel.height())
    panel.refresh(a)
    panel.show()
    app.setActiveWindow(panel)
    settle()
    ratios, pairs = [], []
    panel.ratioActivated.connect(ratios.append)
    panel.pairActivated.connect(lambda row, col: pairs.append((row, col)))
    keys = [panel.matrix.data['keys'][i] for i in panel.matrix.shown]
    K = QtCore.Qt.Key
    panel.summary.setFocus()
    for key in (K.Key_Home, K.Key_Down, K.Key_Down, K.Key_Return, K.Key_End, K.Key_Space):
        QtTest.QTest.keyClick(panel.summary, key)
    assert ratios == [keys[2], keys[6]]
    panel.matrix.setFocus()
    for key in (K.Key_Home, K.Key_Return, K.Key_Right, K.Key_Right, K.Key_Return):
        QtTest.QTest.keyClick(panel.matrix, key)
    assert ratios[-1] == keys[0] and pairs == [(keys[0], keys[1])]
    QtTest.QTest.keyClick(panel.matrix, K.Key_Escape)
    assert not panel.matrix.hasFocus()
    panel.close()


class PanelSnapshot:
    """Mutable, synthetic statistics without acquisition files or mapping work."""

    mapping = None

    def __init__(self, count=7):
        self.ratio_keys = ['206/204 D', '206/205 D', '207/205 D', '204/205 D',
                           '208/205 D', '206/207 D', '202/205 D'][:count]
        self.group_keys = self.ratio_keys[:4]
        self.mean, self.se, self.n = 1.0, .001, 9

    def stats(self, key):
        return SimpleNamespace(mean=self.mean, se=self.se, n_used=self.n)

    def correlation_matrix(self):
        k = len(self.ratio_keys)
        return {'keys': list(self.ratio_keys), 'rho': np.eye(k), 'n': np.full(k, self.n),
                    'overlap': np.full((k, k), self.n), 'mismatch': np.zeros((k, k), bool)}


@pytest.fixture
def evidence_panel(qt_settings_folder):
    app = build_application(['ratio-panel-regressions'], theme_mode='light')
    panel = CorrelationPanel()
    panel.resize(1200, panel.height())
    panel.refresh(PanelSnapshot())
    panel.show()
    app.setActiveWindow(panel)
    settle()
    yield panel
    if isValid(panel):
        panel.close()


def summary_text(panel, kind='summary'):
    """Record the actual strings and rectangles handed to QPainter."""
    surface = getattr(panel, kind)
    surface._ensure_columns()
    image = QtGui.QImage(surface.size(), QtGui.QImage.Format.Format_ARGB32)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = QtGui.QPainter(image)
    calls = []

    class Recorder:
        def __getattr__(self, name):
            return getattr(painter, name)

        def drawText(self, rect, flags, text):
            calls.append((rect, text))
            painter.drawText(rect, flags, text)

    try:
        getattr(surface, f'_paint_{kind}')(Recorder(), panel._ensure_palette(), panel._ensure_fonts(), surface.rect())
    finally:
        painter.end()
    return calls


@pytest.mark.parametrize('width', [430, 1200])
@pytest.mark.parametrize('mean,se,n', [(1., .001, 10), (1.23456e-105, 1.235e5, 10000)])
def test_numeric_columns_refresh_and_never_silently_clip(evidence_panel, width, mean, se, n):
    panel = evidence_panel
    analysis = PanelSnapshot()
    panel.resize(width, panel.height())
    panel.refresh(analysis)
    summary_text(panel)  # Warm both layout caches before changing only statistics.
    analysis.mean, analysis.se, analysis.n = mean, se, n
    panel.refresh(analysis)
    calls = summary_text(panel)
    metrics = panel._ensure_fonts().fm_numeric
    surface = panel.summary
    y = surface._row_rect(0).y()
    numeric = [(rect, text) for rect, text in calls if rect.y() == y][1:]
    expected = dict(zip(('Mean', '2SE', 'n'), surface.rows[0][1:]))
    for (name, _, _), (rect, text) in zip(surface._summary_cols[1:], numeric):
        raw = expected[name]
        assert metrics.horizontalAdvance(text) <= rect.width()
        assert text == raw or '…' in text
        if width == 1200:
            assert text == raw  # Ample room must preserve exponents and the entire count.
    assert panel.height() == panel.minimumHeight() == panel.maximumHeight() == 176


def test_numeric_columns_keep_grown_widths_on_cycle_edits(evidence_panel):
    panel = evidence_panel
    analysis = PanelSnapshot()
    panel.refresh(analysis)
    summary_text(panel)
    analysis.mean, analysis.se, analysis.n = 1.23456e105, 1.235e5, 10000
    panel.refresh(analysis)
    summary_text(panel)
    grown = (panel.summary.geometry(), list(panel.summary._summary_cols))
    for n in (9, 10, 9):
        analysis.mean, analysis.se, analysis.n = 1., .001, n
        panel.refresh(analysis)
        summary_text(panel)
        assert (panel.summary.geometry(), panel.summary._summary_cols) == grown


@pytest.mark.parametrize('change', ['shrink', 'shrink-in-range', 'full-keys', 'analysis', 'split', 'resize'])
def test_refresh_discards_stale_interaction_targets(evidence_panel, change):
    panel = evidence_panel
    analysis = PanelSnapshot()
    panel.refresh(analysis)
    panel.summary._focus_row = 5
    panel.matrix._focus_cell = (5, 2)
    panel._set_hover('matrix', 'cell', 0 if change == 'shrink-in-range' else 5, 2)
    if change.startswith('shrink'):
        analysis.ratio_keys = analysis.ratio_keys[:3]
    elif change == 'full-keys':
        analysis.ratio_keys = [key + ' replacement' for key in analysis.ratio_keys]
    elif change == 'analysis':
        analysis = PanelSnapshot()
    elif change == 'split':
        analysis.group_keys = analysis.ratio_keys[:2]
    else:
        panel.resize(430, panel.height())
        settle()
    panel.refresh(analysis)
    assert (panel._hover_source, panel._hover_kind, panel._hover_row, panel._hover_col) == (None,) * 4
    if change in ('shrink', 'shrink-in-range', 'full-keys', 'analysis'):
        assert panel.summary._focus_row is None
        assert panel.matrix._focus_cell is None
        activated = []
        panel.ratioActivated.connect(activated.append)
        QtTest.QTest.keyClick(panel.summary, QtCore.Qt.Key.Key_Return)
        assert activated == [analysis.ratio_keys[0]]


def test_keyboard_highlight_is_erased_when_hover_takes_over(evidence_panel):
    panel = evidence_panel
    panel._set_hover(None, None, None, None)
    panel.matrix.setFocus()
    panel.matrix._focus_cell = (0, 1)
    panel._on_focus_changed()
    settle()
    assert panel.matrix.hasFocus()
    panel._set_hover('summary', 'row', 5, None)
    settle()
    screen = QtWidgets.QApplication.primaryScreen()
    incremental = screen.grabWindow(panel.winId()).toImage()
    assert not incremental.isNull()
    panel.summary.repaint()
    panel.matrix.repaint()
    settle()
    assert incremental == screen.grabWindow(panel.winId()).toImage()


def test_deleting_panel_with_focused_child_is_safe(evidence_panel, monkeypatch):
    panel = evidence_panel
    panel.summary.setFocus()
    settle()
    assert panel.summary.hasFocus()
    errors = []
    monkeypatch.setattr(sys, 'excepthook', lambda *error: errors.append(error))
    panel.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    assert not isValid(panel)
    assert not errors


@pytest.mark.parametrize('width', [300, 430, 1200])
@pytest.mark.parametrize('height', [700, 1000])
def test_matrix_numbers_fit_or_elide_visibly(evidence_panel, width, height):
    panel = evidence_panel
    panel.fit_height(height)
    panel.resize(width, panel.height())
    settle()
    calls = summary_text(panel, 'matrix')
    surface = panel.matrix
    first_y = surface._row_rect(0).y()
    numeric = [(rect, text) for rect, text in calls
               if rect.y() >= first_y and rect.x() >= surface._matrix_cell_x0]
    assert len(numeric) == 49
    metrics = panel._ensure_fonts().fm_numeric
    for rect, text in numeric:
        assert metrics.horizontalAdvance(text) <= rect.width()
        assert text in ('+0.00', '+1.00') or '…' in text


def test_ordinary_refresh_preserves_keyboard_and_hover_targets(evidence_panel):
    panel = evidence_panel
    analysis = PanelSnapshot()
    analysis.n = 24
    panel.refresh(analysis)
    panel.summary._focus_row = 5
    panel.matrix._focus_cell = (5, 2)
    panel._set_hover('matrix', 'cell', 0, 2)
    analysis.n = 23
    panel.refresh(analysis)
    assert panel.summary._focus_row == 5
    assert panel.matrix._focus_cell == (5, 2)
    assert panel._effective_target() == ('matrix', 'cell', 0, 2)
