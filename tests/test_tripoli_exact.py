"""Invented values and generated BIFF8 only; never read acquisition fixtures."""
import math
from dataclasses import replace
from datetime import UTC, date, datetime

import numpy as np
import pytest

from rawtims.analysis import Analysis, replay
from rawtims.exports import clipboard_entries, clipboard_text
from rawtims.fractions import Fraction, fraction_row
from rawtims.legacy import legacy_comparison
from rawtims.mapping import propose_mapping
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.parity import (
    KNOWN_EXCEPTIONS,
    ParityResult,
    ProjectResult,
    _add,
    _classify_sheet_acquisitions,
    _compare_sheet,
    compare_project,
    legacy_statistics,
    numeric_tolerance,
    read_sheet_references,
    render_report,
    run_parity,
)
from rawtims.readers.functions import build_functions
from rawtims.readers.trip import TripProject, TripRatio, TripSource
from rawtims.stats import describe
from rawtims.tripoli_exact import (
    analysis_tripoli_statistics,
    is_legacy_replay,
    legacy_e7,
    tripoli_statistics,
)
from rawtims.tripoli_exchange import og_text
from scripts.make_synthetic_fixtures import pb_202_workbook, write_xls


def invented_values():
    # 121 cycles, deliberately ordered: one unit at the eighth significant digit.
    return np.array([1.0 + ((i * 37) % 121 - 60) * 1e-6 for i in range(121)])


def analysis(values=None, *, names=('206/204 D',), source='SYNTHETIC.xls'):
    values = invented_values() if values is None else np.asarray(values, dtype=float)
    matrix = np.column_stack([values for _ in names])
    n = len(values)
    run = Run('SYNTHETIC', RawFile(source, source, 0, '0' * 64, 'synthetic'), 'Pb',
              RunMetadata(sample_id='SYNTHETIC sample', method='SYNTHETIC', cycles_per_block=n, complete=True),
              build_functions(list(names)), np.arange(1, n + 1), np.ones(n, dtype=int),
              np.arange(n, dtype=float), matrix, ~np.isfinite(matrix) | (matrix <= 0))
    return Analysis(run)


def project(tmp_path, values=None, *, source='SYNTHETIC.xls', label='SYNTHETIC.trip', sample='SYNTHETIC sample'):
    values = invented_values() if values is None else np.asarray(values, dtype=float)
    ratio = TripRatio('206/204 D', values, values > 0, len(values), None, {}, {}, None, {}, {})
    settings = {'sampleName': sample, 'fractionName': 'grain-42', 'ratioType': 'Pb',
                'r18O_16O': .00206, 'ChauvenetsThreshold': .5, 'AmOxideCorrected': False}
    return TripProject(tmp_path / label, '4.10.0.3', (TripSource(source, source, {}, {}),), settings, (ratio,), {})


def reference(values=None):
    stat = tripoli_statistics(invented_values() if values is None else values)
    return {('SYNTHETIC sample', 'grain-42', '206/204 D'):
            ('SYNTHETIC_UPbR99XML.xls', float(legacy_e7(stat.mean)), float(legacy_e7(stat.se_pct)))}


def test_legacy_cycle_order_eighth_digit_and_independent_naive_reference():
    values = invented_values()
    total = squares = 0.0
    for item in values:
        x = float(item)
        total = total + x
        squares = squares + x * x
    mean = total / 121
    variance = (squares - total * total / 121) / 120
    sd = math.sqrt(variance)
    se = sd / math.sqrt(121)
    pct = 100 * se / mean
    actual = tripoli_statistics(iter(values))
    assert (actual.mean, actual.sd, actual.se, actual.se_pct) == (mean, sd, se, pct)
    assert legacy_statistics(values)['se_pct'] == pct
    assert legacy_e7(pct) == '3.1885212E-004'
    assert legacy_e7(describe(values).se_pct) == '3.1885211E-004'
    assert tripoli_statistics(values[::-1]).se_pct != pct


@pytest.mark.parametrize('values,mean', [([], 0.0), ([2.5], 2.5), ([2., 2., 2.], 2.0)])
def test_empty_singleton_and_constant(values, mean):
    stat = tripoli_statistics(values)
    assert (stat.mean, stat.sd, stat.se, stat.se_pct, stat.n_used) == (mean, 0., 0., 0., len(values))


@pytest.mark.parametrize('value', [0., -1., math.nan, math.inf, -math.inf])
def test_invalid_accepted_values_are_not_silently_dropped(value):
    with pytest.raises(ValueError, match='finite and positive'):
        tripoli_statistics([1., value])


def test_negative_variance_and_overflow_are_visible():
    stat = tripoli_statistics([100000.1] * 3)
    assert math.isnan(stat.sd) and math.isnan(stat.se) and math.isnan(stat.se_pct)
    stat = tripoli_statistics([1e308, 1e308])
    assert math.isinf(stat.mean) and math.isnan(stat.sd)


@pytest.mark.parametrize('value,expected', [
    (9235.343, '9.2353430E+003'), (.0054346663, '5.4346663E-003'),
    (-.0054346663, '-5.4346663E-003'), (0., '0.0000000E+000'), (-0., '0.0000000E+000'),
    (100000005., '1.0000001E+008'), (-100000005., '-1.0000001E+008'),
    (100000015., '1.0000002E+008'), (999999995., '1.0000000E+009'),
    (9.99999995, '1.0000000E+001'),  # 15-digit conversion before E7 rounding
    (1.23456785, '1.2345679E+000'),
    (5e-324, '4.9406565E-324'), (1e100, '1.0000000E+100'),
    (math.nan, 'NaN'), (math.inf, 'Infinity'), (-math.inf, '-Infinity'),
])
def test_framework_e7_exponent_midpoints_and_special_values(value, expected):
    assert legacy_e7(value) == expected


def test_clipboard_uses_legacy_only_for_replayed_projects_and_keeps_contract_rows():
    names = ('206/204 D', '206/207 D', '206/205 D', '207/205 D', '204/205 D', '208/205 D')
    a = analysis(names=names)
    f = Fraction('grain-42', pb=a, sample='SYNTHETIC sample')
    when = datetime(2026, 12, 2, tzinfo=UTC)
    before = fraction_row(f, when).values
    stable = a.stats(names[0])
    assert clipboard_entries(f, 'Pb')[0][2] == stable.se_pct
    imported = replay(a.run, [{'op': 'set_setting', 'name': 'r18', 'old': a.settings.r18,
                               'new': a.settings.r18, 'label': 'Imported from Tripoli project SYNTHETIC.trip'}], strict=True)
    f.pb = imported
    assert is_legacy_replay(imported)
    assert clipboard_entries(f, 'Pb')[0][2] == tripoli_statistics(invented_values()).se_pct
    assert '3.1885212E-004' in clipboard_text(f)
    assert repr(tripoli_statistics(invented_values()).se_pct) in clipboard_text(f, full_precision=True)
    assert imported.stats(names[0]) == stable
    after = fraction_row(f, when).values
    # Provenance Notes may change; every scientific contract cell stays stable.
    assert {k: v for k, v in before.items() if k not in ('Notes', 'Pb Selection Provenance')} == {k: v for k, v in after.items() if k not in ('Notes', 'Pb Selection Provenance')}
    imported.undo()
    assert not is_legacy_replay(imported)


def test_effective_selection_and_og_e9_use_same_legacy_stats():
    a = analysis([1., 0., np.nan, 2., 3.])
    a.toggle_cycles([3], a.keys, include=False)
    stat = analysis_tripoli_statistics(a, a.keys[0])
    assert stat == tripoli_statistics([1., 3.])
    text = og_text(a, produced_on=date(2026, 12, 2))
    assert '2.000000000E+000\t\r\n5.000000000E+001' in text


def test_legacy_comparison_copy_uses_exact_saved_masks_but_retains_stable_table():
    a = analysis()
    a.legacy_masks[a.keys[0]] = np.ones(a.n_cycles, dtype=bool)
    a.legacy_masks[a.keys[0]][3] = False
    comparison = legacy_comparison(a, propose_mapping(a))
    row = comparison.rows[0]
    selected = invented_values()[a.legacy_masks[a.keys[0]]]
    assert row.stats == describe(invented_values(), a.legacy_masks[a.keys[0]])
    assert row.clipboard_stats == tripoli_statistics(selected)
    assert legacy_e7(tripoli_statistics(selected).se_pct) in comparison.clipboard_text


@pytest.mark.parametrize('filename', ['SYNTHETIC sample_UPbR99XML.xls', 'SYNTHETIC sample_ BSULab_UPbR2XML.xls'])
def test_general_sheet_reader_generated_biff8(tmp_path, filename):
    cells = {(3, 0): 'Fraction ID', (3, 1): 'grain-42', (3, 5): 'arbitrary label / 9',
             (58, 1): '206/204 D  (Mean, %StdErr)', (59, 1): 1.2345678, (60, 1): .003,
             (61, 5): '238/233 oxide (Mean, %StdErr)', (62, 5): '2.0000000E-003', (63, 5): .04}
    write_xls(tmp_path / filename, [('Raw Data Input', cells)])
    assert read_sheet_references(tmp_path) == {
        ('SYNTHETIC sample', 'grain-42', '206/204 D'): (filename, 1.2345678, .003),
        ('SYNTHETIC sample', 'arbitrary label / 9', '238/233 oxide'): (filename, .002, .04)}


def test_sheet_reference_conflicts_are_not_overwritten(tmp_path):
    cells = {(0, 0): 'Fraction ID', (0, 4): 'grain', (1, 4): '206/204 D  (Mean, %StdErr)', (2, 4): 1., (3, 4): .1}
    write_xls(tmp_path / 'SYNTHETIC_UPbR1XML.xls', [('Raw Data Input', cells)])
    write_xls(tmp_path / 'SYNTHETIC_UPbR2XML.xls', [('Raw Data Input', {**cells, (2, 4): 2.})])
    with pytest.raises(ValueError, match='conflicting pasted'):
        read_sheet_references(tmp_path)


def test_incomplete_pasted_pair_is_unmatched_but_empty_template_is_not_a_reference(tmp_path):
    cells = {(0, 0): 'Fraction ID', (0, 4): 'grain-42',
             (1, 4): '206/204 D  (Mean, %StdErr)', (2, 4): 1.,
             (4, 4): '202/205 D  (Mean, %StdErr)', (6, 4): ''}
    write_xls(tmp_path / 'SYNTHETIC sample_UPbR3XML.xls', [('Raw Data Input', cells)])
    refs = read_sheet_references(tmp_path)
    assert len(refs) == 1
    assert math.isnan(next(iter(refs.values()))[2])
    p = project(tmp_path)
    result = ProjectResult(p, 'SYNTHETIC', p.path.name, ['SYNTHETIC.xls'])
    _compare_sheet(result, refs, strict=True)
    assert result.sheet_values == 2 and result.sheet_identical == 1
    assert len(result.failures) == 1 and not result.accounted


def test_generic_uranium_project_does_not_require_bsu_alias_columns(tmp_path):
    a = analysis(names=('238/233 oxide',))
    a.run.element = 'U'
    p = project(tmp_path)
    p = replace(p, settings={**p.settings, 'ratioType': 'U'},
                ratios=(replace(p.ratios[0], name='238/233 oxide'),))
    refs = {('SYNTHETIC sample', 'grain-42', '238/233 oxide'): next(iter(reference().values()))}
    result = compare_project(p, 'SYNTHETIC', tmp_path, {'SYNTHETIC.xls': a.run}, refs, strict=True)
    assert not result.issues and not result.failures
    assert result.sheet_identical == result.sheet_values == 2


def test_strict_rejects_one_eighth_digit_even_with_known_digest(tmp_path):
    p = project(tmp_path)
    result = ProjectResult(p, next(iter(KNOWN_EXCEPTIONS)), 'SYNTHETIC.trip', ['SYNTHETIC.xls'])
    refs = reference()
    key = next(iter(refs))
    filename, mean, _ = refs[key]
    refs[key] = filename, mean, .00031885211  # stable engine's eighth digit
    _compare_sheet(result, refs, strict=True)
    assert result.sheet_values == 2 and result.sheet_identical == 1
    assert len(result.failures) == 1
    assert result.failures[0].actual_text == '3.1885212E-004'
    assert result.failures[0].reference_text == '3.1885211E-004'
    assert not result.failures[0].exception
    report = render_report(ParityResult([result], .1, 1, 1, [], True))
    assert 'identical as 8-digit text: 1 of 2' in report
    assert '3.1885212E-004' in report


def test_strict_only_changes_pasted_clipboard_tolerance(tmp_path):
    p = project(tmp_path)
    result = ProjectResult(p, 'SYNTHETIC', 'SYNTHETIC.trip', [])
    _add(result, 'spread', .00031885211, .00031885212, 'se_pct', invented_values(), strict=True)
    assert result.checks[-1].passed
    assert result.checks[-1].tolerance == numeric_tolerance(.00031885211, 'se_pct', invented_values())
    _add(result, 'sheet spread', .00031885211, .00031885212, 'se_pct', invented_values(), clipboard=True, strict=True)
    assert not result.checks[-1].passed and result.checks[-1].tolerance == 0


def test_strict_project_compares_legacy_arithmetic_and_replayed_masks(tmp_path):
    values = invented_values()
    values[5] *= -1
    a = analysis(np.abs(values))
    p = project(tmp_path, values)
    result = compare_project(p, 'SYNTHETIC', tmp_path, {'SYNTHETIC.xls': a.run}, reference(values[values > 0]), strict=True)
    assert not result.issues and not result.failures
    assert result.sheet_identical == result.sheet_values == 2
    assert is_legacy_replay(result.analysis)


def test_missing_sheet_function_counts_unavailable_values(tmp_path):
    p = project(tmp_path)
    result = ProjectResult(p, 'SYNTHETIC', 'SYNTHETIC.trip', [])
    _compare_sheet(result, {('SYNTHETIC sample', 'grain-42', '208/205 D'): ('SYNTHETIC.xls', 1., .1)}, strict=True)
    assert result.sheet_values == 2 and result.sheet_identical == 0
    assert not result.accounted


def test_unreferenced_project_does_not_invent_a_project_issue(tmp_path):
    p = project(tmp_path)
    result = ProjectResult(p, 'SYNTHETIC', 'SYNTHETIC.trip', [])
    _compare_sheet(result, {}, strict=True)
    assert result.accounted and not result.issues
    assert any('No pasted sheet reference' in note for note in result.notes)
    assert not ParityResult([result], .1, 1, 0, [], strict=True).passed


def test_strict_rejects_known_missing_source_despite_exact_saved_sheet_values(tmp_path):
    digest, issue = next((digest, issue) for digest, issue in KNOWN_EXCEPTIONS.items()
                         if issue.startswith('source workbook absent: '))
    p = project(tmp_path, source=issue.removeprefix('source workbook absent: '))
    result = compare_project(p, digest, tmp_path, {}, reference(), strict=True)
    assert result.issues == [issue]
    assert result.analysis is None
    assert result.sheet_identical == result.sheet_values == 2
    assert not result.failures
    assert result.accounted  # preserve historical default exception semantics
    assert ParityResult([result], .1, 0, 1, []).passed
    assert not ParityResult([result], .1, 0, 1, [], strict=True).passed


@pytest.mark.parametrize('other_sample,complete_witness,expected', [
    ('SYNTHETIC sample', True, True), ('different sample', True, False),
    ('SYNTHETIC sample', False, False),
])
def test_alternate_acquisition_requires_same_sample_and_complete_exact_witness(tmp_path, other_sample, complete_witness, expected):
    a = analysis()
    p = project(tmp_path)
    wrong = project(tmp_path, invented_values() * 2, label='SYNTHETIC earlier.trip', source='SYNTHETIC earlier.xls')
    earlier = ProjectResult(wrong, 'earlier', wrong.path.name, ['SYNTHETIC earlier.xls'], analysis=analysis(invented_values() * 2))
    other = ProjectResult(p, 'later', p.path.name, ['SYNTHETIC.xls'], analysis=a)
    _compare_sheet(earlier, reference(), strict=True)
    _compare_sheet(other, reference(), strict=True)
    other.project = replace(p, settings={**p.settings, 'sampleName': other_sample})
    if not complete_witness:
        other.sheet_text.pop(next(iter(other.sheet_text)))
    _classify_sheet_acquisitions([earlier, other])
    assert bool(earlier.sheet_alternate) == expected
    assert bool(earlier.failures) != expected
    if expected:
        assert 'not the project used in the sheet' in earlier.status
        assert earlier.sheet_identical < earlier.sheet_values  # no invented identical counts


def test_empty_ionvantage_does_not_abort_audit_or_metadata_scan(tmp_path):
    write_xls(tmp_path / 'SYNTHETIC completed.xls', pb_202_workbook())
    write_xls(tmp_path / 'SYNTHETIC aborted.xls', [('CYCLE', {(0, 0): 'CYCLE Data'})])
    audit = run_parity(tmp_path, tmp_path, strict=True)
    assert audit.workbook_count == 1
    assert any('SYNTHETIC aborted.xls' in fact and 'Skipped' in fact for fact in audit.facts)
    assert 'slowest project parse 0.0000' in render_report(audit)
    assert not audit.passed  # an empty strict audit is not proof of parity


def test_cli_strict_is_forwarded_and_prints_text_counts(tmp_path, monkeypatch, capsys):
    from scripts import tripoli_parity as cli
    p = project(tmp_path)
    p.path.write_bytes(b'SYNTHETIC placeholder; reader is replaced')
    result = ProjectResult(p, 'SYNTHETIC', p.path.name, ['SYNTHETIC.xls'], analysis=analysis())
    _compare_sheet(result, reference(), strict=True)
    def audit(folder, sheets, *, strict):
        assert strict is True
        return ParityResult([result], .1, 1, 1, [], strict)
    monkeypatch.setattr(cli, 'run_parity', audit)
    output = tmp_path.parent / (tmp_path.name + '-report.md')
    assert cli.main(['--drive', str(tmp_path), '--sheets', str(tmp_path), '--strict', '--output', str(output)]) == 0
    assert 'identical as 8-digit text: 2 of 2' in capsys.readouterr().out
