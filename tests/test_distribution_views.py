"""Offscreen synthetic coverage of the B wall and C distribution workspace."""

import numpy as np
import pytest
from PySide6 import QtCore, QtGui, QtTest, QtWidgets
from synthetic_distributions import install

from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application


def settle():
    for _ in range(4):
        QtWidgets.QApplication.processEvents()


@pytest.fixture
def window(tmp_path, monkeypatch, qt_settings_folder):
    build_application(['distributions-test'], theme_mode='light')
    settings = QtCore.QSettings(str(tmp_path/'distribution.ini'), QtCore.QSettings.Format.IniFormat)
    monkeypatch.setattr(gui, 'app_settings', lambda: settings)
    w = gui.MainWindow(restore_geometry=False)
    w.resize(1512, 982)
    w.show()
    install(w)
    settle()
    yield w
    w.unsaved_prompt = lambda _: 'discard'
    w.close()
    w.deleteLater()
    QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)


def test_block_alignment_y_scale_cache_and_collapse_persistence(window):
    card = window.plot_wall.cards[0]
    row = card.distribution_row
    assert row.isVisible() and 110 <= row.height() <= 140
    before = row.recomputed
    window.request_toggle(card.plot.key, [0])
    assert row.recomputed == before + 1
    window.plot_wall.refresh_diagnostics()
    assert row.result.run.n == 227
    window.plot_wall.plots[0].setXRange(20, 160, padding=0)
    settle()
    for block in window.analysis.blocks:
        start, end = row.block_span(block)
        cycles = window.analysis.run.cycle[window.analysis.run.block == block]
        expected = card.plot.view_box.mapViewToScene(QtCore.QPointF(float(cycles.min())-.5, 0)).x()
        offset = row.mapFromGlobal(card.plot.viewport().mapToGlobal(QtCore.QPoint())).x()
        assert abs(start-expected-offset) < .01 and end > start
    lo, hi = card.plot.view_box.viewRange()[1]
    assert row.display_y(lo) == pytest.approx(row.axis_rect().bottom())
    assert row.display_y(hi) == pytest.approx(row.axis_rect().top())
    card.row_button.click()
    assert row.isHidden()
    window._rebuild_view()
    assert window.plot_wall.cards[0].distribution_row.isHidden()
    window.plot_wall.set_distribution_rows(True)
    assert all(c.distribution_row.isVisible() for c in window.plot_wall.cards)


def test_engine_flags_numeric_tooltips_and_no_edits(window):
    # The exploratory mixture needs >=50 samples/block; use 60, not mockup's 19.
    a = install(window, n=720)
    before = a.effective.copy()
    card = window.plot_wall.cards[0]
    assert 'drift' in card.distribution_row.result.blocks[5].flags
    assert 'two_clusters' in card.distribution_row.result.blocks[9].flags
    assert 'p=' in card.blocks.cells[5].toolTip()
    assert 'ΔBIC' in card.blocks.cells[9].toolTip()
    assert card.blocks.cells[5].text() != '5'
    np.testing.assert_array_equal(a.effective, before)
    assert not a.history


def test_workspace_open_step_preview_apply_undo_and_discard(window):
    card = window.plot_wall.cards[0]
    card.distributions_button.click()
    c = window.distribution_workspace
    assert window.plot_mode == 'distributions' and c.key == card.plot.key
    assert c.rule.currentData() == 'expected_sigma_k'
    c.next.click()
    assert c.key != card.plot.key
    c.previous.click()
    assert c.key == card.plot.key
    c.plot.selectRequested.emit(c.key, [1, 2], False)
    assert window.selection == {1, 2} and len(c.plot.ring.data) == 2
    c.highlight_block(0, 0)
    assert len(window.selection) == 19 and len(c.plot.ring.data) == 19
    window.request_select(c.key, [], False)
    before = window.analysis.effective.copy()
    c.preview.click()
    c.refresh_heavy()
    proposal = window.current_proposal()
    assert proposal.params['k'] == 4 and proposal.scope == 'run'
    assert proposal.params['preview_hash']
    np.testing.assert_array_equal(window.analysis.effective, before)
    assert c.apply.isEnabled() and 'all affected ratios' in c.comparison.text()
    for key in window.analysis.group_keys:
        assert key in c.comparison.text()
    assert set(c.plot.preview_rows) == set(proposal.cycles)
    assert c.table.cellWidget(0, 5) is None  # sparks are clipped cell delegates
    assert c.table.item(0, 5).data(QtCore.Qt.ItemDataRole.UserRole)[0]
    c.apply.click()
    assert window.analysis.group_consistent()
    assert all(not window.analysis.included_for(k)[proposal.cycles[0]] for k in window.analysis.group_keys)
    window.undo()
    np.testing.assert_array_equal(window.analysis.effective, before)
    c.preview.click()
    c.discard.click()
    assert window.current_proposal() is None
    c.back.click()
    assert window.view_stack.currentWidget() is window.plot_wall
    window.mode_buttons['distributions'].click()
    assert window.view_stack.currentWidget() is c


def test_hidden_wall_preview_clears_before_scrolling(window):
    window.open_distributions()
    window.preview_objective()
    window.set_plot_mode('ratios')
    window.plot_wall.verticalScrollBar().setValue(window.plot_wall.verticalScrollBar().maximum())
    settle()
    card = next(c for c in reversed(window.plot_wall.cards) if c.plot.key in window.analysis.group_keys)
    assert len(card.plot.preview_points.data)
    window.plot_wall.verticalScrollBar().setValue(0)
    window.discard_preview()
    window.plot_wall.verticalScrollBar().setValue(window.plot_wall.verticalScrollBar().maximum())
    settle()
    assert len(card.plot.preview_points.data) == 0


def test_empty_workspace_theme_and_new_run(window):
    window.current = None
    window.open_distributions()
    window.set_theme('dark')
    c = window.distribution_workspace
    assert c.plot is None and not c.preview.isEnabled() and not c.apply.isEnabled()
    assert c.table.rowCount() == 0 and 'No ratio selected' in c.summary.text()
    install(window)
    assert c.plot is not None and c.preview.isEnabled() and c.ratio.isEnabled()


def test_stale_preview_unavailable_rules_and_wheel_guard(window):
    window.open_distributions()
    c = window.distribution_workspace
    c.preview.click()
    window.analysis.toggle_cycles([2], include=False)  # bypass GUI, engine still protects Apply
    assert window.apply_preview() is None
    assert 'stale' in window.statusBar().currentMessage()
    assert window.current_proposal() is None
    install(window, unavailable=True)
    c.open()
    c.refresh_heavy()
    assert not c.preview.isEnabled() and not c.apply.isEnabled()
    assert 'unavailable' in c.summary.text() and 'acquisition' in c.expected.text()
    assert c.table.item(0, 2).text() == '—'
    window.rules_panel.set_rule('expected_sigma_k')
    window.rules_panel.update_panel(window.analysis, None)
    assert not window.rules_panel.preview_button.isEnabled()
    old = c.rule.currentIndex()
    point = c.rule.rect().center()
    wheel = QtGui.QWheelEvent(QtCore.QPointF(point), QtCore.QPointF(c.rule.mapToGlobal(point)),
                             QtCore.QPoint(), QtCore.QPoint(0, -120), QtCore.Qt.MouseButton.NoButton,
                             QtCore.Qt.KeyboardModifier.NoModifier, QtCore.Qt.ScrollPhase.NoScrollPhase, False)
    QtWidgets.QApplication.sendEvent(c.rule, wheel)
    assert c.rule.currentIndex() == old


def test_decoded_synthetic_model_uses_identical_engine_proposal(window, tmp_path):
    from expected_sigma_simulator import simulate

    from rawtims.fractions import Fraction
    a = simulate(tmp_path, n=60, outlier_cycle=7)
    f = Fraction('SYNTHETIC decoded acquisition', pb=a)
    window.workspace.fractions = [f]
    window.fraction_list.set_fractions([f], None)
    window.select_run(f, 'Pb')
    window.open_distributions('206/205 D')
    expected = a.propose_expected_sigma_k()
    proposal = window.preview_objective()
    assert proposal.to_dict() == expected.to_dict()
    window.apply_preview()
    assert not a.included_for('206/205 D')[7]
    window.undo()
    assert a.included_for('206/205 D')[7]


@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('width,height', [(1512, 982), (1440, 900), (1280, 800), (1024, 640)])
def test_fit_and_keyboard_names(window, theme, width, height):
    window.resize(width, height)
    window.set_theme(theme)
    settle()
    assert window.size() == QtCore.QSize(width, height)
    for c in window.plot_wall.cards:
        assert c.distribution_row.height() == (88 if height < 800 else 120)
        assert c.plot.height() >= 152
        assert c.distributions_button.accessibleName()
    window.open_distributions()
    settle()
    c = window.distribution_workspace
    assert window.size() == QtCore.QSize(width, height)
    rects = [q.geometry() for q in (c.back, c.previous, c.ratio, c.next)]
    assert all(not a.intersects(b) for i, a in enumerate(rects) for b in rects[i+1:])
    for q in (c.rule, c.preview, c.apply, c.discard, c.ratio, c.previous, c.next, c.back):
        assert q.accessibleName() and q.width() >= 30 and q.height() >= 19
    assert c.panel.width() <= c.panel.parentWidget().width()
    assert c.content.width() <= c.content.parentWidget().width()
    assert c.plot.width() >= 160 and c.histogram.width() >= 120
    for title, hint in ((c.qq_title, c.qq_subtitle), (c.table_title, c.table_hint)):
        assert title.width() >= title.minimumSizeHint().width()
        assert hint.width() >= hint.minimumSizeHint().width()
        assert not title.geometry().intersects(hint.geometry())
    option = QtWidgets.QStyleOptionComboBox()
    c.rule.initStyleOption(option)
    field = c.rule.style().subControlRect(
        QtWidgets.QStyle.ComplexControl.CC_ComboBox, option,
        QtWidgets.QStyle.SubControl.SC_ComboBoxEditField, c.rule)
    for index in range(c.rule.count()):
        assert c.rule.fontMetrics().horizontalAdvance(c.rule.itemText(index)) <= field.width()
        assert c.rule.itemData(index, QtCore.Qt.ItemDataRole.ToolTipRole)
    c.next.setFocus()
    old = c.key
    QtTest.QTest.keyClick(c.next, QtCore.Qt.Key.Key_Space)
    assert c.key != old


def test_preview_comparison_tracks_theme_without_recalculating(window, monkeypatch):
    from rawtims_gui.plot_palette import plot_palette
    import rawtims_gui.distribution_views as views

    window.open_distributions()
    window.preview_objective()
    c = window.distribution_workspace
    c.refresh_heavy()
    proposal = window.current_proposal()
    text = c.comparison.text()
    masks = window.analysis.effective.copy()

    def unexpected(*args, **kwargs):
        pytest.fail('Changing theme must reuse the staged comparison values')

    monkeypatch.setattr(views, 'PrecisionCache', unexpected)
    for theme in ('dark', 'light'):
        window.set_theme(theme)
        settle()
        assert window.current_proposal() is proposal
        assert c.comparison.text() == text
        np.testing.assert_array_equal(window.analysis.effective, masks)
        pal = plot_palette()
        assert pal.background in c.comparison.card.styleSheet()
        key_label = c.comparison.grid.itemAtPosition(2, 0).widget()
        assert pal.text in key_label.styleSheet()
