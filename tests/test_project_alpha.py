"""Synthetic source/project checks for Tripoli's unrepresentable negative Alpha."""
from dataclasses import replace
from datetime import UTC, datetime

import numpy as np
import pytest

from rawtims.contract import csv_text
from rawtims.exports import clipboard_text, cycles_csv_text
from rawtims.fractions import Fraction, fraction_row
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.parity import CYCLE_RTOL, _view, compare_project, replay_project
from rawtims.readers.functions import build_functions
from rawtims.readers.trip import TripProject, TripRatio, TripSource


def specimen(tmp_path, element='Pb', *, negative=True, alpha_name='Alpha'):
    names = (['206/204 D', '206/207 D', '206/205 D', '207/205 D', '204/205 D', '208/205 D', '202/205 D']
             if element == 'Pb' else
             ['238/235 oxide R18 0.00206', '233/235 oxide R18 0.00206', '238/233 oxide'])
    names.append(alpha_name)
    n = 12
    values = np.column_stack([(i + 1) * (1 + np.arange(n) * .001) for i in range(len(names))])
    values[:, -1] *= .0001
    signed = values.copy()
    for i in range(len(names) - 1):
        signed[3 if names[i] == '208/205 D' else 1, i] *= -1
    signed[5, -1] *= -1  # A representable, explicit Alpha rejection remains a rejection.
    if negative:
        values[[0, 7], -1] *= -1
        signed[[0, 7], -1] = 0
    run = Run('SYNTHETIC', RawFile('SYNTHETIC.xls', 'SYNTHETIC.xls', 0, '0' * 64, 'synthetic'),
              element, RunMetadata(cycles_per_block=4), build_functions(names), np.arange(1, n + 1),
              np.arange(n) // 4 + 1, np.arange(n, dtype=float), values, np.zeros(values.shape, dtype=bool))
    ratios = tuple(TripRatio(name, signed[:, i], signed[:, i] > 0, 4, None, {}, {}, None, {}, {})
                   for i, name in enumerate(names))
    settings = {'r18O_16O': .00206, 'ChauvenetsThreshold': .5, 'AmOxideCorrected': False,
                'sampleName': 'SYNTHETIC', 'fractionName': 'synthetic-1', 'ratioType': element}
    project = TripProject(tmp_path / 'SYNTHETIC.trip', '4.10.0.3',
                          (TripSource(run.raw.name, run.raw.name, {}, {}),), settings, ratios, {})
    return run, project


@pytest.mark.parametrize('element', ['Pb', 'U'])
@pytest.mark.parametrize('alpha_name', ['Alpha', ' alpha '])
def test_negative_alpha_zero_import_preserves_reduction(tmp_path, element, alpha_name):
    run, project = specimen(tmp_path, element, alpha_name=alpha_name)
    positive_run, positive_project = specimen(tmp_path, element, negative=False, alpha_name=alpha_name)
    expected = replay_project(positive_run, positive_project, workbook=True)
    actual = replay_project(run, project, workbook=True)
    np.testing.assert_array_equal(actual.column(alpha_name), run.column(alpha_name))
    np.testing.assert_array_equal(actual.included, expected.included)
    np.testing.assert_array_equal(actual.effective, expected.effective)
    np.testing.assert_array_equal(actual.block_included, expected.block_included)
    assert actual.included_for(alpha_name)[[0, 7]].all()  # Zero is never a rejection.
    assert not actual.included_for(alpha_name)[5]
    for key in actual.ratio_keys:
        np.testing.assert_array_equal(actual.column(key), expected.column(key))
        assert actual.stats(key) == expected.stats(key)  # Includes SD, SE and percent SE.
        np.testing.assert_array_equal(actual.included_for(key), project.ratios[run.keys.index(key)].accepted)
    if element == 'Pb':
        assert actual.group_consistent() and not actual.frozen
        assert not np.array_equal(actual.included_for('208/205 D'), actual.included_for('206/205 D'))
        np.testing.assert_array_equal(actual.correlation_matrix()['rho'], expected.correlation_matrix()['rho'])
    else:
        assert not actual.included_for(actual.ratio_keys[0])[1]
    fractions = [Fraction('SYNTHETIC', **{element.lower(): a}) for a in (actual, expected)]
    assert clipboard_text(fractions[0]) == clipboard_text(fractions[1])
    stamp = datetime(2020, 1, 1, tzinfo=UTC)
    assert csv_text([fraction_row(fractions[0], stamp)]) == csv_text([fraction_row(fractions[1], stamp)])
    assert cycles_csv_text(actual, actual.ratio_keys) == cycles_csv_text(expected, expected.ratio_keys)
    # Full cycle exports must retain the workbook's negative diagnostic values.
    assert cycles_csv_text(actual) != cycles_csv_text(expected)
    assert 'Alpha' in actual.history[0]['label']
    assert 'rejection sign' in actual.history[0]['label']
    assert 'rejection sign' not in expected.history[0]['label']


@pytest.mark.parametrize('fault', ['nonzero-negative', 'signed-nonzero-negative', 'nonzero-positive', 'zero-positive',
                                  'short', 'nonzero-tail', 'negative-tail', 'other-short'])
def test_other_alpha_mismatches_still_refuse(tmp_path, fault):
    run, project = specimen(tmp_path)
    ratios = list(project.ratios)
    index = 0 if fault == 'other-short' else len(ratios) - 1
    values = ratios[index].values.copy()
    if fault in ('nonzero-negative', 'signed-nonzero-negative'):
        values[0] = abs(run.values[0, -1]) * (-1 if fault == 'signed-nonzero-negative' else 1)
    elif fault == 'nonzero-positive':
        values[2] *= 1 + 4 * CYCLE_RTOL
    elif fault == 'zero-positive':
        values[2] = 0
    elif fault in ('short', 'other-short'):
        values = values[:-1]
    else:
        values = np.append(values, -1 if fault == 'negative-tail' else 1)
    ratios[index] = replace(ratios[index], values=values, accepted=values > 0)
    project = replace(project, ratios=tuple(ratios))
    with pytest.raises(ValueError, match='values differ|row correspondence differs'):
        replay_project(run, project, workbook=True)
    audit = compare_project(project, '0' * 64, tmp_path, {run.raw.name: run}, {})
    assert audit.issues or audit.failures


@pytest.mark.parametrize('name', ['206/204 Alpha', '238/235 oxide R18 0.00206', 'Daly/Faraday Gain',
                                'Alpha gain', 'Alpha oxide'])
def test_exception_never_applies_to_ratios_or_other_functions(tmp_path, name):
    run, project = specimen(tmp_path, alpha_name=name)
    with pytest.raises(ValueError, match='values differ'):
        replay_project(run, project, workbook=True)


@pytest.mark.parametrize('change', ['kind', 'oxide'])
def test_alpha_name_cannot_override_function_classification(tmp_path, change):
    run, project = specimen(tmp_path)
    function = run.functions[-1]
    function = replace(function, **({'kind': 'ratio'} if change == 'kind' else {'metadata': {'oxide_corrected': True}}))
    run = replace(run, functions=(*run.functions[:-1], function))
    with pytest.raises(ValueError, match='values differ'):
        replay_project(run, project, workbook=True)


def test_unaffected_alpha_cycles_keep_tolerance_and_zero_padding(tmp_path):
    run, project = specimen(tmp_path)
    ratios = []
    for ratio in project.ratios:
        values = np.append(ratio.values, [0., 0.])
        if ratio.name == 'Alpha':
            values[2] *= 1 + CYCLE_RTOL / 2
        ratios.append(replace(ratio, values=values))
    replay_project(run, replace(project, ratios=tuple(ratios)), workbook=True)


@pytest.mark.parametrize('value', [np.nan, np.inf, -np.inf])
def test_nonfinite_alpha_source_is_not_a_negative_diagnostic(tmp_path, value):
    run, project = specimen(tmp_path)
    run.values[0, -1] = value
    with pytest.raises(ValueError, match='values differ'):
        replay_project(run, project, workbook=True)


@pytest.mark.parametrize('name', ['207/204 D', '206/204 Alpha', '238/235 oxide R18 0.00206'])
def test_negative_ratio_source_still_refuses_even_with_matching_magnitude(tmp_path, name):
    run, project = specimen(tmp_path, alpha_name=name)
    values = project.ratios[-1].values.copy()
    values[0] = abs(run.values[0, -1])
    ratio = replace(project.ratios[-1], values=values)
    with pytest.raises(ValueError, match='values differ'):
        replay_project(run, replace(project, ratios=(*project.ratios[:-1], ratio)), workbook=True)


def test_audit_cycle_comparison_handles_same_alpha_loss(tmp_path):
    run, project = specimen(tmp_path)
    result = compare_project(project, '0' * 64, tmp_path, {run.raw.name: run}, {})
    cycles = [check for check in result.checks if ': cycle max absolute difference' in check.quantity]
    assert len(cycles) == len(project.ratios)
    assert all(check.passed for check in cycles)
    assert not result.issues and not result.failures
    # The raw replay route retains its audit-view values and exact sign masks.
    raw = replay_project(_view(run, project), project)
    np.testing.assert_array_equal(raw.column('Alpha'), run.column('Alpha'))
    np.testing.assert_array_equal(raw.included[:, raw.index('Alpha')], project.ratios[-1].values >= 0)
    np.testing.assert_array_equal(raw.included_for('Alpha'), project.ratios[-1].accepted)
    assert any('rejection sign' in note for note in result.notes)
