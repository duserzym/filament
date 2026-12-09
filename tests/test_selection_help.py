"""Synthetic-only selection help, navigation and packaging coverage."""
from pathlib import Path
import sys

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from rawtims_gui import help_texts, selection_help, user_guide
from test_distribution_views import window  # noqa: F401 - synthetic window fixture


@pytest.mark.parametrize('name', help_texts.HELP_FILES)
def test_real_help_resource_exists_when_available(name):
    path = help_texts.help_path(name)
    if not path.exists():
        pytest.xfail('Gemini owns the help copy; rerun after its files land')
    assert path.is_file() and path.read_text(encoding='utf-8').strip()


def test_frozen_resources_and_checkout_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    assert help_texts.help_path('shared-selection') == tmp_path / 'guide/help/shared-selection.md'
    assert help_texts.help_markdown('shared-selection') == help_texts.FALLBACKS['shared-selection']
    for name in help_texts.HELP_FILES:
        with pytest.raises(RuntimeError, match='bundled help file'):
            help_texts.check_help_resources()
        path = help_texts.help_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Bundled ' + name)
    help_texts.check_help_resources()
    assert help_texts.help_markdown('shared-selection') == '# Bundled shared-selection'
    help_texts.help_path('selection-blocked').write_text('   ')
    with pytest.raises(RuntimeError, match='bundled help file'):
        help_texts.check_help_resources()


def test_checkout_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(help_texts, 'help_path', lambda name: tmp_path / (name + '.md'))
    assert help_texts.help_markdown('selection-blocked') == help_texts.FALLBACKS['selection-blocked']


def test_spec_and_smoke_check_include_help():
    root = Path(__file__).resolve().parents[1]
    spec = (root / 'packaging/rawtims.spec').read_text()
    assert '(str(PROJECT_ROOT / "docs" / "help"), "guide/help")' in spec
    assert 'check_help_resources()' in (root / 'src/rawtims_gui/main.py').read_text()


def test_helper_buttons_always_available_and_dialog_renders(window, monkeypatch):
    monkeypatch.setattr(selection_help, 'help_markdown', lambda name: '# Shared selection\n\n**Strict** ratios stay together.')
    button = window.rules_panel.selection_help_button
    window.rules_panel.update_panel(None, None)
    assert button.isEnabled() and not button.isHidden()
    assert button.accessibleName() == button.toolTip() == selection_help.HELP_TITLE
    assert button.property('quietIcon')
    button.click()
    dialog = window.selection_help_dialog
    assert dialog.isVisible() and not dialog.isModal()
    assert dialog.size().width() <= 660 and dialog.size().height() <= 500
    assert dialog.findChild(QtWidgets.QTextBrowser).toPlainText() == 'Shared selection\nStrict ratios stay together.'
    assert not dialog.grab().isNull()
    button.click()
    assert window.selection_help_dialog is dialog
    dialog.findChild(QtWidgets.QDialogButtonBox).button(QtWidgets.QDialogButtonBox.StandardButton.Close).click()
    assert not dialog.isVisible()
    window.open_distributions()
    other = window.distribution_workspace.selection_help_button
    assert other.isVisible() and other.isEnabled() and other.accessibleName() == selection_help.HELP_TITLE
    other.click()
    assert window.selection_help_dialog is dialog and dialog.isVisible()


def test_guide_link_scrolls_to_heading_and_helper_link_returns(window, tmp_path, monkeypatch):
    path = tmp_path / 'guide.md'
    path.write_text('# Guide\n\n' + 'A paragraph.\n\n' * 90 +
                    '## Shared cycle selection\n\nThe selection explanation.\n\n' + 'Later.\n\n' * 90)
    monkeypatch.setattr(user_guide, 'guide_path', lambda: path)
    dialog = selection_help.show_selection_help(window)
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    browser.anchorClicked.emit(QtCore.QUrl('guide:shared-cycle-selection'))
    QtWidgets.QApplication.processEvents()
    guide_dialog = window.user_guide_dialog
    guide = guide_dialog.findChild(user_guide.GuideBrowser)
    assert guide_dialog.isVisible()
    assert guide.textCursor().block().text() == 'Shared cycle selection'
    assert guide.verticalScrollBar().value() > 0
    assert 0 <= guide.cursorRect().top() < guide.viewport().height()
    assert not guide.scroll_to_heading('A paragraph.')  # body matches are not headings
    dialog.close()
    guide.anchorClicked.emit(QtCore.QUrl('help:shared-selection'))
    assert dialog.isVisible()
    browser.anchorClicked.emit(QtCore.QUrl('guide:shared-cycle-selection'))
    assert window.user_guide_dialog is guide_dialog


def test_https_links_use_system_browser_and_unknown_schemes_are_ignored(window, monkeypatch):
    opened = []
    monkeypatch.setattr(QtGui.QDesktopServices, 'openUrl', lambda url: opened.append(url.toString()))
    dialog = selection_help.show_selection_help(window)
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    for url in ('https://example.org/help', 'file:///tmp/untrusted', 'javascript:alert(1)', 'http://example.org'):
        browser.anchorClicked.emit(QtCore.QUrl(url))
    assert opened == ['https://example.org/help']


@pytest.mark.parametrize('operation', ['manual', 'preview', 'apply', 'table', 'reject', 'block'])
def test_real_gui_refusals_include_copy_engine_reason_and_why(window, monkeypatch, operation):
    from rawtims.analysis import replay
    from dataclasses import replace

    monkeypatch.setattr(selection_help, 'help_markdown', lambda name: '**Selection protected copy**')
    a = window.analysis
    if operation == 'preview':
        window.rules_panel.set_rule('legacy_two_sigma')
        original = window.rules_panel.parameters
        monkeypatch.setattr(window.rules_panel, 'parameters', lambda: {**original(), 'per_ratio': True})
        window.preview_rule()
    elif operation == 'apply':
        proposal = replace(a.propose_legacy_two_sigma(), evaluation='legacy_per_ratio')
        window.preview = (a, proposal)
        window.apply_preview()
    else:
        frozen = replay(a.run, [{'op': 'toggle_cycles', 'cycles': [4], 'keys': [a.group_keys[0]],
                                 'include': False, 'changed': [[4, a.group_keys[0]]]}])
        fraction = window.current[0]
        fraction.pb = frozen
        window.select_run(fraction, 'Pb')
        assert window.analysis.frozen
        assert window.rules_panel.selection_help_button.isEnabled()
        assert window.selection_help_button.isEnabled()
        if operation == 'manual':
            window.request_toggle(a.group_keys[0], [7])
        elif operation == 'table':
            window._table_include(7, False)
        elif operation == 'reject':
            window.selection = {7}
            window.reject_selection()
        else:
            window.toggle_block(1)
    dialog = window.selection_blocked_dialog
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    assert dialog.isVisible() and not dialog.isModal()
    assert 'Selection protected copy' in browser.toPlainText()
    assert ('Strict group selection cannot be split.' in browser.toPlainText()
            or 'Frozen legacy reduction:' in browser.toPlainText())
    assert 'help:shared-selection' in browser.toHtml() and 'Why?' in browser.toPlainText()
    browser.anchorClicked.emit(QtCore.QUrl('help:shared-selection'))
    assert window.selection_help_dialog.isVisible()


def test_blocked_reason_is_literal_and_unrelated_errors_stay_unrelated(window):
    dialog = selection_help.show_selection_blocked(window, '<b>engine</b> & [reason](https://example.org)')
    assert '<b>engine</b> & [reason](https://example.org)' in dialog.findChild(QtWidgets.QTextBrowser).toPlainText()
    assert not selection_help.selection_refusal(ValueError('expected-noise preview is stale; preview again'))


def test_export_refusal_also_includes_explanation_and_why(window, monkeypatch):
    monkeypatch.setattr(selection_help, 'help_markdown', lambda name: '**Blocked selection copy**')
    panel = window.export_panel
    reason = 'invented.xls: per-ratio selection (legacy); use the union of rejections before exporting'
    panel._fill_fractions([(window.current[0], 'attention', [reason])])
    assert not panel.selection_notice.isHidden()
    assert 'Blocked selection copy' in panel.selection_notice.toPlainText()
    assert reason in panel.selection_notice.toPlainText()
    assert 'help:shared-selection' in panel.selection_notice.toHtml()
    panel.selection_notice.anchorClicked.emit(QtCore.QUrl('help:shared-selection'))
    assert window.selection_help_dialog.isVisible()
    panel._fill_fractions([])
    assert panel.selection_notice.isHidden()


@pytest.mark.parametrize('copy', [
    '[Why already?](help:shared-selection)',
    'No link in this fallback copy.',
])
def test_blocked_explanation_has_exactly_one_why_link(window, monkeypatch, copy):
    monkeypatch.setattr(selection_help, 'help_markdown', lambda name: copy)
    reason = '<engine> & [literal](help:shared-selection)'
    dialog = selection_help.show_selection_blocked(window, reason)
    browser = dialog.findChild(QtWidgets.QTextBrowser)
    assert browser.toHtml().count('href="help:shared-selection"') == 1
    assert reason in browser.toPlainText()
    # Reusing the dialog must not accumulate links.
    selection_help.show_selection_blocked(window, reason)
    assert browser.toHtml().count('href="help:shared-selection"') == 1


def test_documented_export_spike_type_choice_changes_engine_membership(window, monkeypatch):
    import runpy
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    capture = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/capture_strict_selection.py'))
    a = capture['install'](window)
    assert '202/205 D' in a.group_keys
    window.inspector_tabs.setCurrentIndex(window.inspector_tabs.indexOf(window.export_panel))
    choice = window.export_panel.spike_type
    choice.setCurrentIndex(choice.findData('535'))
    assert window.current[0].spike_type == '535'
    assert a.spike_evidence() == ('535', 'contract Spike Type')
    assert '202/205 D' not in a.group_keys
    a.toggle_cycles([7], ['202/205 D'], False)
    assert a.included_for('206/205 D')[7] and not a.included_for('202/205 D')[7]
