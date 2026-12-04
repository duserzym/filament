"""Invented portable sessions, mask review, precision, exports and legacy metadata."""
import json

import numpy as np
import pytest
from numpy.testing import assert_allclose
from openpyxl import load_workbook
from pbcomp_synthetic import forward, spike_dict, workbook

from rawtims.pbcomp.export import export_composition
from rawtims.pbcomp.session import CompositionSession, composition_text, name_key


def session_pair(tmp_path):
    _, mixed, unspiked, _ = forward(lam=.98)
    ic = workbook(tmp_path / '01_Synthetic_L3_IC.xlsx', unspiked[:3])
    ds = workbook(tmp_path / '01_Synthetic_L3_DS.xlsx', mixed)
    session = CompositionSession()
    assert session.add_paths([ds, ic]) == []
    assert len(session.pairs) == 1
    assert session.pairs[0].ds
    session.pairs[0].confirmed = True
    session.spikes = [{'label': 'Synthetic DS74', 'data': spike_dict(),
                       'version_id': '00000000-0000-0000-0000-000000000074', 'content_hash': 'a'*64}]
    session.spike_index = 0
    return session


def test_token_pairing_never_sort_order(tmp_path):
    assert name_key('01_Fictional-L3-IC.xlsx') == name_key('01_Fictional_L3_DS.TIMSDP')
    assert name_key('B12_L4_IC.xlsx') != name_key('B13_L4_DS.xlsx')
    assert name_key('07_B123_F02_A1_L4_IC-1001.XLSX') == 'a1 l4'
    _, mixed, unspiked, _ = forward(lam=.98)
    paths = [workbook(tmp_path/'1_Alpha_L1_IC.xlsx', unspiked[:3]),
             workbook(tmp_path/'2_Beta_L2_DS.xlsx', mixed),
             workbook(tmp_path/'2_Beta_L2_IC.xlsx', unspiked[:3], seed=3),
             workbook(tmp_path/'1_Alpha_L1_DS.xlsx', mixed, seed=5)]
    session = CompositionSession()
    session.add_paths(paths[::-1])
    for pair in session.pairs:
        assert name_key(session.runs[pair.ic].data.file_name) == name_key(session.runs[pair.ds].data.file_name)
        assert not pair.confirmed
    # Repeated analysis names must not resolve an ambiguous pair by iteration.
    workbook(tmp_path/'Alpha_L1_DS.xlsx', mixed, seed=7)
    session = CompositionSession()
    session.add_paths([*paths, tmp_path/'Alpha_L1_DS.xlsx'])
    alpha = next(p for p in session.pairs if p.sample == 'alpha l1')
    assert alpha.ds is None


def test_phoenix_positions_dyn_serials_and_sixteen_aliquots(tmp_path):
    _, mixed, unspiked, _ = forward(lam=.98)
    paths = []
    for sample in range(8):
        for step in (3, 4):
            order = sample * 2 + step - 2
            token = f'XY{sample + 9}_L{step}'
            ic = f'{order:02d}_B123_F02_{token}_IC-1001.XLSX'
            dyn = ('dyn', 'dyn2', 'dyn3')[order % 3]
            ds = f'{order:02d}_B122_F15_{token}_DS74_{dyn}-0999.XLSX'
            paths.extend([workbook(tmp_path/ic, unspiked[:3], seed=order),
                          workbook(tmp_path/ds, mixed, seed=order + 30)])
    session = CompositionSession()
    assert session.add_paths(paths[::-1]) == []
    assert len(session.pairs) == 16
    for pair in session.pairs:
        ic, ds = session.runs[pair.ic].data.file_name, session.runs[pair.ds].data.file_name
        assert name_key(ic) == name_key(ds) == pair.sample
        assert ic[:2] == ds[:2]
        assert pair.sample.startswith('xy') and not pair.confirmed


@pytest.mark.parametrize('ds_names,expected', [
    (['08_B122_F15_XY9_L4_DS74_dyn-0999.xlsx'], False),  # Conflicting order.
    (['B122_F15_XY9_L4_DS74_dyn2-0998.xlsx'], True),  # Only one order supplied.
    (['07_B122_F15_XY9_L3_DS74_dyn-0999.xlsx'], False),  # Conflicting leach.
    (['07_B122_F15_ZZ9_L4_DS74_dyn-0999.xlsx'], False),  # Conflicting sample.
    (['07_B122_F15_XY9_L4_DS74_dyn-0999.xlsx',
      '07_B121_F16_XY9_L4_DS74_dyn3-0997.xlsx'], False),  # Ambiguous reruns.
])
def test_phoenix_pairing_guardrails(tmp_path, ds_names, expected):
    _, mixed, unspiked, _ = forward(lam=.98)
    paths = [workbook(tmp_path/'07_B123_F02_XY9_L4_IC-1001.xlsx', unspiked[:3])]
    paths += [workbook(tmp_path/name, mixed, seed=80+i) for i, name in enumerate(ds_names)]
    session = CompositionSession()
    assert session.add_paths(paths) == []
    assert bool(session.pairs[0].ds) == expected
    assert not session.pairs[0].confirmed


def test_added_rerun_revokes_unconfirmed_proposal(tmp_path):
    session = session_pair(tmp_path)
    session.pairs[0].confirmed = False
    _, mixed, _, _ = forward(lam=.98)
    path = workbook(tmp_path/'01_Synthetic_L3_DS74_dyn2-0998.xlsx', mixed, seed=86)
    session.add_paths([path])
    assert session.pairs[0].ds is None


def test_masks_measured_result_and_portable_history(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    before = session.result(pair)
    run = session.runs[pair.ic]
    assert not before.ic.accepted_mask[0]
    run.toggle(1, False, automatic=False)
    assert session.result(pair).ic.accepted_mask[0]
    assert session.result(pair).ic.forced_mask[0]
    run.undo_edit()
    run.toggle(8, True)
    after = session.result(pair)
    assert not after.ic.accepted_mask[7]
    assert after.ic.N3 == before.ic.N3 - 1
    assert after.ic.N3 == np.sum(after.ic.outlier_mask & after.ic.manual_mask)
    run.undo_edit()
    assert_allclose(session.result(pair).ic.means, before.ic.means)
    run.undo_edit(True)
    reopened = CompositionSession.from_dict(json.loads(json.dumps(session.to_dict())))
    assert reopened.runs[pair.ic].history[-1]['cycle'] == 8
    assert_allclose(reopened.result(reopened.pairs[0]).ic.means, after.ic.means)
    assert reopened.settings == session.settings
    assert not hasattr(after, 'inversion') and not hasattr(after, 'covariance')


def test_exports_run_tables_exact_offline_package_and_atomic_failure(tmp_path):
    from rawtims.pbcomp.wire import normalize_publication
    from rawtims.upbdb_transfer import canonical_json, sha256
    session = session_pair(tmp_path)
    result = session.result(session.pairs[0])
    path = export_composition(session, tmp_path/'invented.xlsx')
    book = load_workbook(path)
    assert book.sheetnames == ['Table S1 IC', 'Table S2 DS']
    for role, sheet in (('ic', 'Table S1 IC'), ('ds', 'Table S2 DS')):
        assert [book[sheet].cell(1, i).value for i in range(3, 6)] == ['N1', 'N2', 'N3']
        assert book[sheet]['G2'].value == pytest.approx(getattr(result, role).means[0])
        assert [book[sheet].cell(1, i).value for i in (8, 10, 12)] == ['%SE (1σ)'] * 3
    book.close()
    export = export_composition(session, tmp_path/'invented.json')
    data = json.loads(export.read_text())
    assert set(data) == {'format', 'records'} and data['format'] == 'filament-pb-ratios/1'
    record = data['records'][0]
    assert set(record) == {'revision_id', 'sample_name', 'fraction_name', 'publication', 'parameters', 'files'}
    assert record['revision_id'] is None and record['fraction_name'] == 'l3'
    normalized = normalize_publication(record['publication'])
    assert normalized['canonical_hash'] == sha256(canonical_json(normalized['canonical_row']))
    for role in ('ic', 'ds'):
        original = record['files'][role]
        actual = (tmp_path/original['relative_path']).read_bytes()
        assert len(actual) == original['size_bytes'] and sha256(actual) == original['sha256']
        assert original['file_id'] == record['publication'][role]['file_id']
        assert record['publication'][role]['masks']['manual'] == [True]*result.ic.N1
    repeated = json.loads(export_composition(session, tmp_path/'again.json').read_text())
    assert repeated == data  # Local publication identities are stable.
    assert composition_text(17.523456789, .001234567) == ('17.523457', '0.001235')
    original = path.read_bytes()
    session.pairs[0].ds = None
    with pytest.raises(ValueError):
        export_composition(session, path)
    assert path.read_bytes() == original


def test_legacy_compositions_are_ignored_and_filters_preserved(tmp_path):
    session = session_pair(tmp_path)
    run = session.runs[session.pairs[0].ic]
    run.toggle(8, True)
    run.toggle(9, True)
    run.undo_edit()
    saved = session.to_dict()
    saved.update(version=1, results=[{'ratios': 'untrusted legacy cached result'}])
    saved['settings'].update(scheme='rudge_exponential', legacy_epsilon_mass=True)
    restored = CompositionSession.from_dict(saved)
    assert restored.migration_note.startswith('Stored compositions ignored')
    assert restored.settings == saved['settings'] and restored.pairs[0].confirmed
    assert restored.to_dict() == {key: (3 if key == 'version' else value)
                                  for key, value in saved.items() if key != 'results'}
    assert restored.spike.id == 'TEST-DS74' and restored.spike.version == 'test-1'
    assert restored.result(restored.pairs[0]).to_dict().keys() == {'ic', 'ds', 'parameters', 'engine_version'}
    assert 'scheme' not in restored.result(restored.pairs[0]).parameters


def timsdp_from_workbook(path, source):
    from rawtims.readers import read_phoenix_pb_composition
    from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS
    run = read_phoenix_pb_composition(source)
    lines = ['#HEADER', 'Version,2.0,1.0', 'MethodName,Synthetic dynamic Pb',
             '#SAMPLELIST', 'SampleSerialNo,Synthetic', '#CYCLES',
             'Cycle,Time,' + ','.join(INTENSITY_COLUMNS)]
    for i, cycle in enumerate(run.cycle_numbers):
        lines.append(','.join([str(cycle), str(i), *[repr(float(run.intensities[k][i])) for k in INTENSITY_COLUMNS]]))
    lines += ['#END,AnalysisCompleted']
    path.write_text('\n'.join(lines) + '\n')
    return path


def test_timsdp_cycles_and_xlsx_reduce_identically(tmp_path):
    from rawtims.pbcomp.dynamic import reduce_dynamic
    from rawtims.readers import read_phoenix_pb_composition
    source = workbook(tmp_path/'01_Synthetic_L3_IC.xlsx')
    text = timsdp_from_workbook(tmp_path/'01_Synthetic_L3_IC.TIMSDP', source)
    xlsx, timsdp = map(read_phoenix_pb_composition, (source, text))
    assert_allclose(reduce_dynamic(xlsx).means, reduce_dynamic(timsdp).means, rtol=0, atol=0)
    assert_allclose(reduce_dynamic(xlsx).se_pct, reduce_dynamic(timsdp).se_pct, rtol=0, atol=0)


def test_json_export_refuses_tampered_originals_without_replacing_destination(tmp_path):
    session = session_pair(tmp_path)
    target = export_composition(session, tmp_path/'invented.json')
    original = target.read_bytes()
    Path = __import__('pathlib').Path
    Path(next(iter(session.runs.values())).path).write_bytes(b'changed synthetic bytes')
    with pytest.raises(ValueError, match='original bytes changed'):
        export_composition(session, target)
    assert target.read_bytes() == original


def test_online_identity_is_reused_only_for_exact_review(tmp_path):
    from rawtims.upbdb_transfer import canonical_json
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    output = tmp_path/'ratios.json'
    original = json.loads(export_composition(session, output).read_text())['records'][0]
    session.export_identities[pair.ic] = {**original, 'revision_id': '00000000-0000-0000-0000-000000000001'}
    exact = json.loads(export_composition(session, output).read_text())['records'][0]
    assert exact['revision_id'] == '00000000-0000-0000-0000-000000000001'
    assert exact['publication'] == original['publication']
    run = session.runs[pair.ic]
    run.toggle(8, True)
    run.undo_edit()  # Identical masks/statistics, but new redo audit history.
    changed = json.loads(export_composition(session, output).read_text())['records'][0]
    assert changed['revision_id'] is None
    assert changed['parameters']['canonical_json'] != original['parameters']['canonical_json']
    assert json.loads(changed['parameters']['canonical_json'])['history']['ic']['redo']
    assert canonical_json(changed['publication']['ic']['means']) == canonical_json(original['publication']['ic']['means'])


def test_runtime_measurement_paths_do_not_import_legacy_maths():
    import subprocess
    import sys
    check = subprocess.run([sys.executable, '-c',
        ("import sys, importlib.util; import rawtims.pbcomp.session, rawtims.pbcomp.export, rawtims.upbdb_pbcomp, rawtims_gui.pb_composition; "
        "assert all(importlib.util.find_spec('rawtims.pbcomp.' + name) is None for name in ('inversion','combine','legacy','result','uncertainty'))")],
        check=False, capture_output=True, text=True, timeout=30)
    assert check.returncode == 0, check.stderr


def test_excel_labels_remain_text(tmp_path):
    session = session_pair(tmp_path)
    session.pairs[0].sample = '=1+1'
    book = load_workbook(export_composition(session, tmp_path/'literal.xlsx'))
    assert book['Table S1 IC']['A2'].value == '=1+1'
    assert book['Table S1 IC']['A2'].data_type == 's'
    book.close()


@pytest.mark.parametrize('version,restored', [(1, True), (2, False)])
def test_saved_legacy_includes_restore_only_v060_overrides(tmp_path, version, restored):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    baseline = session.result(pair).ic
    run.toggle(1, False)  # Old include=True; only 0.6 treated it as an override.
    saved = session.to_dict()
    saved['version'] = version
    for record in saved['runs']:
        record.pop('forced')
    reopened = CompositionSession.from_dict(saved)
    result = reopened.result(reopened.pairs[0]).ic
    migrated = reopened.runs[pair.ic]
    assert bool(result.forced_mask[0]) is restored
    assert result.N3 == baseline.N3 + int(restored)
    assert migrated.mask == run.mask
    if restored:
        assert 'restored as forced' in reopened.migration_note
    else:
        assert_allclose(result.means, baseline.means, rtol=0, atol=0)
        assert migrated.history == run.history
    migrated.undo_edit()
    assert not reopened.result(reopened.pairs[0]).ic.forced_mask.any()
    migrated.undo_edit(True)
    assert bool(reopened.result(reopened.pairs[0]).ic.forced_mask[0]) is restored
    again = CompositionSession.from_dict(json.loads(json.dumps(reopened.to_dict())))
    assert_allclose(again.result(again.pairs[0]).ic.means, result.means, rtol=0, atol=0)


def test_forced_history_export_and_clearing_are_consistent(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    for cycle in (1, 3):
        run.toggle(cycle, False, automatic=False)
    before = session.result(pair).ic
    assert before.N3 == 38 and before.forced_mask.sum() == 2
    exported = json.loads(export_composition(session, tmp_path/'forced.json').read_text())
    record = exported['records'][0]
    masks = record['publication']['ic']['masks']
    assert masks['forced'] == before.forced_mask.tolist()
    assert record['publication']['ic']['N3'] == 38
    parameters = json.loads(record['parameters']['canonical_json'])
    assert parameters['forced']['ic'] == {'1': True, '3': True}
    assert parameters['history']['ic']['undo'][-1]['after_forced'] is True
    run.toggle(3, True, automatic=False)
    result = session.result(pair).ic
    assert not result.forced_mask[2] and not result.manual_mask[2]
    run.undo_edit()
    assert_allclose(session.result(pair).ic.means, before.means, rtol=0, atol=0)
    run.undo_edit(True)
    reopened = CompositionSession.from_dict(json.loads(json.dumps(session.to_dict())))
    assert_allclose(reopened.result(reopened.pairs[0]).ic.means, result.means, rtol=0, atol=0)


@pytest.mark.parametrize('cycle,manual,include', [(8, True, True), (1, False, True),
                                                 (999, True, True), (1, True, 1)])
def test_saved_forced_masks_refuse_invalid_state(tmp_path, cycle, manual, include):
    session = session_pair(tmp_path)
    saved = session.to_dict()
    record = next(r for r in saved['runs'] if r['id'] == session.pairs[0].ic)
    record['forced'] = {str(cycle): include}
    record['mask'] = {str(cycle): manual}
    with pytest.raises(ValueError):
        CompositionSession.from_dict(saved)


def test_wider_filters_clear_redundant_forces_and_keep_session_history_portable(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    run.toggle(3, False, automatic=False)
    assert session.summary(run).forced_mask[2]
    history = json.loads(json.dumps(run.history))
    session.set_filters(min_relative_intensity=.2, outlier_sd=5.)
    assert not run.forced and session.summary(run).accepted_mask[2]
    assert run.history == history  # The original explicit analyst choice stays logged.
    for redo in (False, True):
        session.undo_mask(run, redo)
        assert not run.forced and session.summary(run).accepted_mask[2]
    reopened = CompositionSession.from_dict(json.loads(json.dumps(session.to_dict())))
    assert_allclose(reopened.result(reopened.pairs[0]).ic.means, session.result(pair).ic.means,
                    rtol=0, atol=0)
    session.set_filters(min_relative_intensity=.2, outlier_sd=2.)
    assert not session.summary(run).accepted_mask[2]


def test_failed_filter_settings_with_forced_cycles_reopen_for_correction(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    run.toggle(3, False, automatic=False)
    session.set_filters(min_relative_intensity=100., outlier_sd=2.)
    with pytest.raises(ValueError, match='intensity filter'):
        session.summary(run)
    reopened = CompositionSession.from_dict(json.loads(json.dumps(session.to_dict())))
    reopened.set_filters(min_relative_intensity=.2, outlier_sd=2.)
    assert reopened.summary(reopened.runs[pair.ic]).forced_mask[2]


def test_failed_legacy_v060_session_restores_override_intent_for_correction(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    run.toggle(3, False)
    saved = session.to_dict()
    saved['version'] = 1
    saved['settings']['min_relative_intensity'] = 100.
    reopened = CompositionSession.from_dict(json.loads(json.dumps(saved)))
    reopened.set_filters(min_relative_intensity=.2, outlier_sd=2.)
    assert reopened.summary(reopened.runs[pair.ic]).forced_mask[2]
    reopened.undo_mask(reopened.runs[pair.ic])
    assert not reopened.summary(reopened.runs[pair.ic]).forced_mask[2]
    reopened.undo_mask(reopened.runs[pair.ic], True)
    assert reopened.summary(reopened.runs[pair.ic]).forced_mask[2]
