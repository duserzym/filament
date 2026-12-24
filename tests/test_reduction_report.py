"""Reduction controls and exact report text that must survive presentation changes."""
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtTest, QtWidgets

from rawtims.reduction_params import (
    Baseline,
    BeamInterpolation,
    IntegrationRejection,
    ReductionParameters,
)
from rawtims_gui.reduction_panel import ReductionPanel
from rawtims_gui.studio.theme import build_application


@pytest.fixture
def panel(qt_settings_folder):
    build_application(['reduction-report'], theme_mode='light')
    widget = ReductionPanel()
    yield widget
    widget.close()


def report_analysis(report=None, *, history=None):
    if history is None:
        history = [{'op': 'set_reduction_parameters', 'diff': report}]
    return SimpleNamespace(_history_view=lambda: history)


def test_normal_report_preserves_exact_text_and_precision(panel):
    ratio = {'ratio': '206/205', 'old_mean': 1.23456789123, 'new_mean': 1.23456891234,
                 'delta_mean': 1.02111e-6, 'mean_ppm': .82709910987,
                 'old_se_pct': .00123456789123, 'new_se_pct': .00123345678912,
                 'delta_se_pct': -1.11110211e-6, 'se_relative_percent': -.09000000123}
    report = {'parameters': ['beam_interpolation.enabled: False → True',
                              'integration_rejection.sigma: 2.0 → 2.5'], 'ratios': [ratio]}
    # Only the last reduction operation supplies the displayed report.
    analysis = report_analysis(history=[
        {'op': 'set_reduction_parameters', 'diff': {'parameters': ['obsolete'], 'ratios': []}},
        {'op': 'set_reduction_parameters', 'diff': report},
        {'op': 'toggle_cycles'},
    ])
    panel.show_diff(analysis)
    assert panel.diff.text() == (
        'Change from previous parameters\n\n'
        'beam_interpolation.enabled: False → True\n\n'
        'integration_rejection.sigma: 2.0 → 2.5\n\n'
        '206/205\nMean 1.23456789 → 1.23456891\n'
        'Δ 1.02111e-06 (0.82709911 ppm)\n'
        '% SE 0.00123456789 → 0.00123345679\n'
        'Δ -1.11110211e-06 percentage points (-0.0900000012% relative)'
    )


def test_none_report_values_are_explicitly_undefined(panel):
    ratio = dict.fromkeys(('old_mean', 'new_mean', 'delta_mean', 'mean_ppm',
                           'old_se_pct', 'new_se_pct', 'delta_se_pct', 'se_relative_percent'))
    ratio['ratio'] = '238/235'
    panel.show_diff(report_analysis({'parameters': [], 'ratios': [ratio]}))
    assert panel.diff.text() == (
        'Change from previous parameters\n\n238/235\nMean undefined → undefined\n'
        'Δ undefined (undefined ppm)\n% SE undefined → undefined\n'
        'Δ undefined percentage points (undefined% relative)'
    )


@pytest.mark.parametrize('parameters,expected', [
    (['baseline.mode: as_acquired → offset'],
     'Change from previous parameters\n\nbaseline.mode: as_acquired → offset'),
    (['future_parameter.unrecognized: None → 1.23456789012345'],
     'Change from previous parameters\n\nfuture_parameter.unrecognized: None → 1.23456789012345'),
])
def test_unmapped_report_and_unknown_parameter_keep_all_text(panel, parameters, expected):
    panel.show_diff(report_analysis({'parameters': parameters, 'ratios': []}))
    assert panel.diff.text() == expected


@pytest.mark.parametrize('analysis', [None, report_analysis(), report_analysis({}),
                                      report_analysis(history=[]),
                                      report_analysis(history=[{'op': 'toggle_cycles'}]),
                                      report_analysis(history=[{'op': 'set_reduction_parameters'}])])
def test_no_report_clears_previous_text(panel, analysis):
    panel.diff.setText('previous report')
    panel.show_diff(analysis)
    assert panel.diff.text() == ''


@pytest.mark.parametrize('element', ['Pb', 'U'])
@pytest.mark.parametrize('route', ['workbook', 'raw'])
def test_staged_parameters_round_trip(panel, element, route):
    params = ReductionParameters(
        route=route, daly_dead_time_ns=22.125 if element == 'Pb' else None,
        multiplier_gain=1.0123456789, faraday_gains={'Low3': .995, 'Axial': 1.005},
        apply_faraday_gains=False, baseline=Baseline('offset', {'Axial': -.0125}),
        beam_interpolation=BeamInterpolation(True, 2),
        integration_rejection=IntegrationRejection(2.75, 7.5),
        oxide_r18=.00206 if element == 'U' else None,
        # Non-form values must survive too.
        apply_baselines=False, correct_dead_time=False,
        faraday_resistors_ohm={'Axial': 1e11}, adc_zero=8388607.,
    )
    panel.analysis = SimpleNamespace(run=SimpleNamespace(element=element, reduction_parameters=params))
    panel.stage(params)
    panel.set_busy(False)
    assert panel.parameters() == params
    assert panel.r18.isEnabled() == (element == 'U')


def test_toggle_opens_and_closes_form(panel):
    panel.show()
    assert panel.form_toggle.isChecked() and panel.form_body.isVisible()
    QtTest.QTest.mouseClick(panel.form_toggle, QtCore.Qt.MouseButton.LeftButton)
    assert not panel.form_toggle.isChecked() and not panel.form_body.isVisible()
    QtTest.QTest.mouseClick(panel.form_toggle, QtCore.Qt.MouseButton.LeftButton)
    assert panel.form_toggle.isChecked() and panel.form_body.isVisible()


@pytest.mark.parametrize('has_analysis', [False, True])
def test_busy_preserves_button_contract(panel, has_analysis):
    panel.analysis = SimpleNamespace() if has_analysis else None
    for busy in (False, True, False):
        panel.set_busy(busy)
        assert panel.form_body.isEnabled() == (has_analysis and not busy)
        assert panel.apply_button.isEnabled() == (has_analysis and not busy)
        assert panel.reset_button.isEnabled() == (has_analysis and not busy)
        assert panel.cancel_button.isEnabled()
        assert panel.apply_button.text() == 'Apply'
        assert panel.apply_button.toolTip() == ''
        assert panel.reset_button.text() == 'Reset'
        assert panel.reset_button.toolTip() == 'Stage the original acquisition parameters; Apply to re-reduce (undoable)'
        assert panel.cancel_button.text() == ('Cancel' if busy else 'Discard')
        assert panel.cancel_button.toolTip() == ('Cancel calculation' if busy else 'Discard staged edits')


def test_buttons_emit_the_three_requests(panel):
    panel.analysis = SimpleNamespace()
    panel.set_busy(False)
    events = []
    panel.applyRequested.connect(lambda: events.append('apply'))
    panel.cancelRequested.connect(lambda: events.append('cancel'))
    panel.resetRequested.connect(lambda: events.append('reset'))
    panel.show()
    for button in (panel.apply_button, panel.cancel_button, panel.reset_button):
        QtTest.QTest.mouseClick(button, QtCore.Qt.MouseButton.LeftButton)
    assert events == ['apply', 'cancel', 'reset']


@pytest.mark.parametrize('element', ['Pb', 'U'])
def test_all_enabled_fields_are_reachable_by_tab(panel, element):
    params = ReductionParameters(oxide_r18=.00206 if element == 'U' else None)
    panel.analysis = SimpleNamespace(run=SimpleNamespace(element=element, reduction_parameters=params))
    panel.stage(params)
    panel.set_busy(False)
    panel.form_toggle.setChecked(True)
    panel.show()
    QtWidgets.QApplication.setActiveWindow(panel)
    QtWidgets.QApplication.processEvents()
    fields = [panel.route, panel.dead_time, panel.multiplier_gain, panel.gains,
              panel.gain_mode, panel.baseline_mode, panel.offsets, panel.bi,
              panel.history, panel.sigma, panel.max_percent, panel.r18]
    expected = set(fields) - ({panel.r18} if element == 'Pb' else set())
    assert all(field.isEnabled() for field in expected)
    panel.form_toggle.setFocus()
    seen = set()
    for _ in range(2 * (len(fields) + 4)):
        QtTest.QTest.keyClick(QtWidgets.QApplication.focusWidget(), QtCore.Qt.Key.Key_Tab)
        seen.add(QtWidgets.QApplication.focusWidget())
    assert expected <= seen
