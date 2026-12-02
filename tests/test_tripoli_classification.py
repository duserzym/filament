"""Strict audit classification on invented runs and generated reference sheets only."""
from dataclasses import replace
from decimal import Decimal

import numpy as np
import pytest
from test_tripoli_exact import analysis, invented_values, project, reference

from rawtims.model import RawFile, Run, RunMetadata
from rawtims.oxide import correct
from rawtims.parity import (
    KNOWN_EXCEPTIONS,
    Check,
    ParityResult,
    _classify_sheet_acquisitions,
    _compare_sheet,
    _sheet_requirements,
    compare_project,
    legacy_statistics,
    render_report,
    run_parity,
)
from rawtims.readers.functions import build_functions
from rawtims.readers.trip import TripProject, TripRatio, TripSource
from rawtims.tripoli_exact import legacy_e7, tripoli_statistics
from scripts.make_synthetic_fixtures import write_xls

INACTIVE = '233/235 OxideCor:(265/267)'


def synthetic_uranium(folder):
    """121 raw rows, 130 saved rows, an intensity alias and Decimal oxide data."""
    n = 121
    r265 = np.array([1 + ((i * 37) % 121 - 60) * 1e-7 for i in range(n)])
    intensity = np.array([100 + ((i * 17) % 121 - 60) * .01 for i in range(n)])
    physical = np.array([.4 + ((i * 23) % 121 - 60) * .00001 for i in range(n)])
    active = correct(r265, physical, .00206)
    names = ['265/267', '270/267', '270', '270/265', '233/235 oxide R18 0.00206',
             '238/235 oxide R18 0.00206', '238/233 oxide']
    columns = [r265, intensity, intensity, physical / r265, *active]
    matrix = np.column_stack(columns)
    run = Run('SYNTHETIC', RawFile('SYNTHETIC U.xls', 'SYNTHETIC U.xls', 0, '0' * 64, 'synthetic'),
              'U', RunMetadata(cycles_per_block=10), build_functions(names), np.arange(1, n + 1),
              np.arange(n) // 10 + 1, np.arange(n, dtype=float), matrix, np.zeros(matrix.shape, dtype=bool))
    inactive = np.array([float(Decimal(str(x)) / (1 - 2 * Decimal('.002') * Decimal(str(x)))) for x in r265])
    ratios = []
    for name, col in zip([*names, INACTIVE], [*columns, inactive]):
        values = np.pad(col, (0, 9))
        stats = legacy_statistics(values)
        stored = {key: stats[metric] for key, metric in [
            ('AllMean', 'mean'), ('AllStdDev', 'sd'), ('AllStdErr', 'se'), ('AllPctStdErr', 'se_pct'),
            ('AllCount', 'n_used'), ('AllMissing', 'n_missing')]}
        ratios.append(TripRatio(name, values, values > 0, 10, None, stored, {}, None,
                                {'StatsDetailDisplay': 3, 'active': 'OxideCor:' not in name}, {}))
    settings = {'sampleName': 'SYNTHETIC', 'fractionName': 'grain-9', 'ratioType': 'U',
                'r18O_16O': .002, 'ChauvenetsThreshold': .5, 'AmOxideCorrected': True}
    saved = TripProject(folder / 'SYNTHETIC U.trip', '4.10.0.3',
                        (TripSource(run.raw.name, run.raw.name, {}, {}),), settings, tuple(ratios), {})
    refs = {('SYNTHETIC', 'grain-9', name):
            ('SYNTHETIC_UPbRXML.xls', float(legacy_e7(tripoli_statistics(col).mean)),
             float(legacy_e7(tripoli_statistics(col).se_pct)))
            for name, col in zip(names[4:7], columns[4:7])}
    return run, saved, refs


def siblings(folder, element='Pb'):
    a = analysis()
    p = project(folder, label=f'SYNTHETIC {element} all.trip')
    refs = reference()
    if element == 'U':
        name = '238/233 oxide'
        a = analysis(names=(name,))
        a.run.element = 'U'
        p = replace(p, settings={**p.settings, 'ratioType': 'U'}, ratios=(replace(p.ratios[0], name=name),))
        refs = {('SYNTHETIC sample', 'grain-42', name): next(iter(refs.values()))}
    partial_values = p.ratios[0].values.copy()
    partial_values[3] *= -1
    partial = replace(p, path=folder / f'SYNTHETIC {element} partial.trip',
                      ratios=(replace(p.ratios[0], values=partial_values, accepted=partial_values > 0),))
    results = [compare_project(saved, saved.path.name, folder, {a.run.raw.name: a.run}, refs, strict=True)
               for saved in (p, partial)]
    return results, refs


def audit(results, refs, *, strict=True):
    return ParityResult(results, .1, 1, len(refs), [], strict, _sheet_requirements(refs))


def test_padded_u_decimal_roundoff_reproduces_seven_old_false_failures(tmp_path):
    run, saved, refs = synthetic_uranium(tmp_path)
    result = compare_project(saved, 'SYNTHETIC', tmp_path, {run.raw.name: run}, refs, strict=True)
    assert not result.issues and not result.failures
    assert result.sheet_identical == result.sheet_values == 6
    assert result.analysis.n_cycles == 130 and run.n_cycles == 121
    assert any('9 zero/missing' in note for note in result.notes)
    assert any('270/267 exactly equals' in note for note in result.notes)
    cycle = next(check for check in result.checks if check.quantity == f'{INACTIVE}: cycle max absolute difference')
    assert cycle.reference == 0 and 0 < cycle.actual < cycle.tolerance and cycle.passed
    accepted = result.analysis.column(INACTIVE)
    naive = tripoli_statistics(accepted[accepted > 0])
    # These are the old strict-only 2e-12 checks, before documented cancellation
    # tolerance was restored. The cycle check itself is correctly within bounds.
    old_actual = {
        'stored AllStdDev': naive.sd, 'stored AllStdErr': naive.se, 'stored AllPctStdErr': naive.se_pct,
        'reconstructed accepted sd': naive.sd, 'reconstructed accepted se': naive.se,
        'reconstructed accepted se_pct': naive.se_pct, 'reconstructed accepted 2σ SD (plot band)': 2 * naive.sd,
    }
    reproduced = [check.quantity for check in result.checks
                  if check.quantity.startswith(INACTIVE + ': ')
                  and check.quantity.removeprefix(INACTIVE + ': ') in old_actual
                  and abs(old_actual[check.quantity.removeprefix(INACTIVE + ': ')] - check.reference) > 2e-12 * abs(check.reference)]
    assert reproduced == [f'{INACTIVE}: {quantity}' for quantity in old_actual]
    report = render_report(audit([result], refs))
    assert 'No unexpected check mismatches.' in report and '| no |' not in report
    assert audit([result], refs).passed


def test_genuine_failures_have_visible_consistent_report_rows(tmp_path):
    results, refs = siblings(tmp_path)
    _classify_sheet_acquisitions(results)
    results[1].checks.append(Check('SYNTHETIC bad cycle', 0., 1., .01, 'reader bug'))
    assert len(results[1].failures) == 1 and results[1].status == 'FAIL'
    report = render_report(audit(results, refs))
    visible, _, details = report.partition('## Per-project checks')
    assert visible.count('| no |') == sum(len(result.failures) for result in results) == 1
    assert '| SYNTHETIC Pb partial.trip | SYNTHETIC bad cycle |' in visible
    assert details.count('| no |') == 1
    assert 'Overall audit: **FAIL**' in visible


@pytest.mark.parametrize('element', ['Pb', 'U'])
def test_same_workbook_different_masks_choose_exact_sibling(tmp_path, element):
    results, refs = siblings(tmp_path, element)
    exact, partial = results
    assert exact.sources == partial.sources and partial.failures
    _classify_sheet_acquisitions(results)
    assert partial.status == 'PASS project; not the project used in the sheet'
    assert not partial.failures and partial.sheet_identical < partial.sheet_values
    assert all(check.exception == 'not the project used in the sheet'
               for check in partial.checks if not check.passed)
    assert any('same workbook with a different saved selection' in note for note in partial.notes)
    assert audit(results, refs).passed


@pytest.mark.parametrize('unrelated_issue', ['', 'SYNTHETIC unresolved source alignment'])
def test_nonselected_missing_sheet_function_accounts_only_sheet_issue(tmp_path, unrelated_issue):
    results, refs = siblings(tmp_path)
    partial = results[1]
    partial.project = replace(partial.project, ratios=(replace(partial.project.ratios[0], name='208/204 D'),))
    partial.checks = [check for check in partial.checks if not check.quantity.startswith('sheet ')]
    partial.sheet_text.clear()
    partial.sheet_identical = partial.sheet_values = partial.sheet_matches = 0
    _compare_sheet(partial, refs, strict=True)
    assert partial.issues == ['sheet function not found: 206/204 D']
    if unrelated_issue:
        partial.issues.append(unrelated_issue)
    _classify_sheet_acquisitions(results)
    assert partial.sheet_alternate and any('Nonselected project: sheet function not found:' in note for note in partial.notes)
    assert partial.issues == ([unrelated_issue] if unrelated_issue else [])
    assert audit(results, refs).passed == (not unrelated_issue)


@pytest.mark.parametrize('field,value', [('sampleName', 'OTHER sample'), ('fractionName', 'OTHER grain'), ('ratioType', 'U')])
def test_sibling_witness_cannot_cross_identity(tmp_path, field, value):
    results, refs = siblings(tmp_path)
    results[0].project = replace(results[0].project, settings={**results[0].project.settings, field: value})
    _classify_sheet_acquisitions(results)
    assert results[1].failures and not results[1].sheet_alternate
    assert not audit(results, refs).passed


@pytest.mark.parametrize('bad_index', [0, 1])
def test_sheet_classification_never_exempts_internal_failure(tmp_path, bad_index):
    results, refs = siblings(tmp_path)
    results[bad_index].checks.append(Check('SYNTHETIC internal variance', 1., 2., .001))
    _classify_sheet_acquisitions(results)
    assert any(check.quantity == 'SYNTHETIC internal variance' for check in results[bad_index].failures)
    assert not audit(results, refs).passed
    if bad_index == 0:
        assert not results[1].sheet_alternate
        assert audit(results, refs).missing_sheet_coverage
    else:
        assert results[1].sheet_alternate and not audit(results, refs).missing_sheet_coverage


def test_partial_siblings_cannot_jointly_fake_complete_sheet_witness(tmp_path):
    results, refs = siblings(tmp_path)
    exact, partial = results
    quantity = next(iter(exact.sheet_text))
    ref, _actual = exact.sheet_text[quantity]
    exact.sheet_text[quantity] = ref, 'different'
    exact.sheet_identical -= 1
    exact.checks = [replace(check, actual_text='different') if check.quantity == quantity else check
                    for check in exact.checks]
    partial.sheet_text[quantity] = ref, ref
    partial.sheet_identical = 1
    partial.checks = [replace(check, actual=check.reference, actual_text=ref) if check.quantity == quantity else check
                      for check in partial.checks]
    assert partial.sheet_identical == exact.sheet_identical == 1
    _classify_sheet_acquisitions(results)
    assert not any(result.sheet_alternate for result in results)
    assert audit(results, refs).missing_sheet_coverage and not audit(results, refs).passed


def test_known_unavailable_sibling_cannot_witness_but_does_not_erase_good_coverage(tmp_path):
    results, refs = siblings(tmp_path)
    digest, issue = next((digest, issue) for digest, issue in KNOWN_EXCEPTIONS.items()
                         if issue.startswith('source workbook absent: '))
    source = issue.removeprefix('source workbook absent: ')
    saved = replace(results[0].project, sources=(TripSource(source, source, {}, {}),))
    missing = compare_project(saved, digest, tmp_path, {}, refs, strict=True)
    assert missing.accounted and missing.analysis is None
    assert not audit([missing], refs).passed
    assert audit([results[0], missing], refs).passed
    missing.digest = 'SYNTHETIC unknown unavailable source'
    assert not audit([results[0], missing], refs).passed


def test_run_parity_requires_sheet_group_with_no_project(tmp_path, monkeypatch):
    from rawtims import parity
    folder, sheets = tmp_path / 'data', tmp_path / 'sheets'
    folder.mkdir()
    sheets.mkdir()
    p = project(folder)
    p.path.write_bytes(b'SYNTHETIC placeholder; read_trip is replaced')
    (folder / 'SYNTHETIC.xls').write_bytes(b'SYNTHETIC placeholder; open_run is replaced')
    stats = tripoli_statistics(invented_values())
    cells = {(0, 0): 'Fraction ID', (0, 4): 'grain-42',
             (1, 4): '206/204 D  (Mean, %StdErr)', (2, 4): float(legacy_e7(stats.mean)), (3, 4): float(legacy_e7(stats.se_pct)),
             (4, 4): '238/233 oxide  (Mean, %StdErr)', (5, 4): 1., (6, 4): .1}
    write_xls(sheets / 'SYNTHETIC sample_UPbR9XML.xls', [('Raw Data Input', cells)])
    monkeypatch.setattr(parity, 'read_trip', lambda _path: p)
    monkeypatch.setattr(parity, 'open_run', lambda _path: analysis().run)
    monkeypatch.setattr(parity, 'workbook_facts', lambda _paths: [])
    result = run_parity(folder, sheets, strict=True)
    assert result.projects[0].accounted and result.projects[0].sheet_identical == 2
    assert result.missing_sheet_coverage == [('SYNTHETIC sample', 'grain-42', 'U')]
    assert not result.passed
    assert 'Missing exact sheet coverage:** SYNTHETIC sample / grain-42 / U' in render_report(result)


@pytest.mark.parametrize('condition,exit_code', [('covered', 0), ('missing group', 1), ('internal failure', 1)])
def test_cli_strict_exit_covers_all_sheet_groups_and_internal_checks(tmp_path, monkeypatch, capsys, condition, exit_code):
    from scripts import tripoli_parity as cli
    results, refs = siblings(tmp_path)
    uranium, u_refs = siblings(tmp_path, 'U')
    results += uranium
    refs = {**refs, **u_refs}
    _classify_sheet_acquisitions(results)
    if condition == 'missing group':
        results = results[:2]
    elif condition == 'internal failure':
        results[1].checks.append(Check('SYNTHETIC bad cycle', 0., 1., 0.))
    checked = audit(results, refs)
    (tmp_path / 'SYNTHETIC.trip').write_bytes(b'SYNTHETIC placeholder')
    monkeypatch.setattr(cli, 'run_parity', lambda *args, **kwargs: checked)
    output = tmp_path.parent / (tmp_path.name + '-classification.md')
    assert cli.main(['--drive', str(tmp_path), '--sheets', str(tmp_path), '--strict', '--output', str(output)]) == exit_code
    captured = capsys.readouterr()
    if condition == 'missing group':
        assert 'Missing exact sheet coverage: SYNTHETIC sample / grain-42 / U' in captured.err
    else:
        assert 'Exact sheet coverage: 2 of 2' in captured.out
