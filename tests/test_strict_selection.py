"""Synthetic state-machine coverage of the public strict-selection boundaries."""
from dataclasses import replace
from datetime import UTC, datetime
import json

import numpy as np
import pytest
from reader_fixtures import SYNTHETIC_PB, read
from synthetic_distributions import synthetic_analysis

from rawtims.analysis import Analysis, replay
from rawtims.contract import csv_text
from rawtims.exports import clipboard_text, cycles_csv_text
from rawtims.fractions import Fraction, FractionError, fraction_row
from rawtims.readers.functions import build_functions
from rawtims.session import SessionState, load_session, save_session


def specimen():
    a = synthetic_analysis()
    names = a.keys + ['202/205 D', '204/206 D', '207/206 D', '205/204 D', '206/204 D duplicate']
    rng = np.random.default_rng(1208)
    extra = np.column_stack([1+rng.normal(0,.0002,a.n_cycles), 1/a.column(a.keys[0]),
                             1/a.column(a.keys[-1]), 1/a.column(a.keys[3]), a.column(a.keys[0])])
    values = np.column_stack([a.values, extra])
    return Analysis(replace(a.run, functions=tuple(build_functions(names)), values=values, invalid=np.zeros(values.shape, dtype=bool)))


def invariant(a):
    if not a.frozen:
        masks = [a.included_for(k) for k in a.group_keys]
        assert all(np.array_equal(masks[0], mask) for mask in masks)
    assert not a.included.flags.writeable


@pytest.mark.parametrize('seed', range(8))
def test_random_public_state_machine(seed, tmp_path):
    a = Analysis(read(SYNTHETIC_PB))
    f = Fraction('synthetic state machine', pb=a, spike_type='2535')
    rng = np.random.default_rng(seed)
    for step in range(45):
        action = int(rng.integers(10))
        if action < 3:
            a.toggle_cycles([int(rng.integers(a.n_cycles))], [a.ratio_keys[int(rng.integers(len(a.ratio_keys)))]], bool(rng.integers(2)))
        elif action == 3:
            a.toggle_block(int(rng.choice(a.blocks)))
        elif action == 4:
            a.undo()
        elif action == 5:
            a.redo()
        elif action == 6:
            a.reset()
        elif action == 7:
            a.apply_selection([(int(rng.integers(a.n_cycles)), a.index(a.group_keys[0]))], False, provenance='synthetic API')
        elif action == 8:
            a.set_mapping(a.mapping)
        else:
            path = save_session(SessionState([f]), tmp_path/'state.rawtims')
            state, problems = load_session(path)
            assert not problems
            f, a = state.fractions[0], state.analyses()[0]
        invariant(a)
        restored = replay(a.run, a.history, spike_type='2535')
        invariant(restored)
        np.testing.assert_array_equal(a.included, restored.included)


@pytest.mark.parametrize('method', ['propose_legacy_two_sigma', 'propose_legacy_chauvenet', 'propose_chauvenet', 'propose_k_sigma', 'propose_expected_sigma_k', 'propose_expected_chauvenet'])
def test_every_detector_union_from_snapshot(method):
    a = synthetic_analysis()
    before = a.included.copy()
    proposal = getattr(a, method)()
    np.testing.assert_array_equal(a.included, before)
    flags = {r for key, rows in proposal.rejected.items() if key in a.group_keys for r in rows}
    a.apply_rule(proposal)
    invariant(a)
    for key in a.group_keys:
        assert set(np.flatnonzero(~a.included[:, a.index(key)])) == flags
    a.undo()
    np.testing.assert_array_equal(a.included, before)
    a.redo()
    invariant(a)


def test_spike_rule_inverse_duplicate_and_direct_write_refusal():
    a = specimen()
    assert {'202/205 D','204/206 D','207/206 D','205/204 D','206/204 D duplicate'} <= set(a.group_keys)
    a.toggle_cycles([3], ['205/204 D'], False)
    invariant(a)
    for array in (a.included, a.included[:, a.index(a.group_keys[0])], a.block_included):
        with pytest.raises(ValueError):
            array[0] = False
        with pytest.raises(ValueError):
            array.setflags(write=True)
    with pytest.raises(AttributeError):
        a.included = np.ones_like(a.included)
    with pytest.raises(ValueError, match='cannot be split'):
        a.propose_legacy_two_sigma(per_ratio=True)
    a.set_spike_type('535')
    assert '202/205 D' not in a.group_keys
    a.toggle_cycles([7], ['202/205 D'], False)
    assert not a.frozen and a.included_for('206/205 D')[7]
    a.set_spike_type('2535')
    assert a.frozen


def test_metadata_spike_and_conservative_unknown():
    a = specimen()
    a.run.metadata.extra['Tracer'] = 'ET2535'
    assert '202/205 D' in a.group_keys
    a.run.metadata.extra['Tracer'] = 'ET535'
    assert '202/205 D' not in a.group_keys
    a.set_spike_type('2535')
    assert '202/205 D' in a.group_keys


def test_loose_mismatch_overlap_rho_and_contract():
    a = specimen()
    f = Fraction('synthetic loose', pb=a, spike_type='535')
    a.toggle_cycles([0,1,2], ['208/205 D'], False)
    a.toggle_cycles([3,4], ['202/205 D'], False)
    invariant(a)
    matrix = a.correlation_matrix()
    for i, ka in enumerate(matrix['keys']):
        for j, kb in enumerate(matrix['keys']):
            mask = a.included_for(ka) & a.included_for(kb)
            expected = np.corrcoef(a.column(ka)[mask], a.column(kb)[mask])[0,1]
            assert matrix['rho'][i,j] == pytest.approx(expected, abs=2e-12)
            assert matrix['overlap'][i,j] == mask.sum()
    assert a.correlation_matrix() is matrix
    row = fraction_row(f, datetime.now(UTC))
    assert row.values['Pb Cycle Selection'] == 'per_ratio'
    assert row.values['Pb Strict Group Consistent'] == 'true'
    assert row.values['Pb Loose Selection Mismatch'] == 'true'
    evidence = json.loads(row.values['Pb Selection Provenance'])
    hashes = {evidence['members'][k]['retained_rows_sha256'] for k in a.group_keys}
    assert len(hashes) == 1
    assert csv_text([row]) and clipboard_text(f) and cycles_csv_text(a)


def historical_split(run):
    key = run.keys[0]
    op = {'op': 'toggle_cycles', 'cycles': [0], 'keys': [key], 'include': False, 'changed': [[0,key]]}
    return replay(run, [op])


def test_frozen_archive_migration_parent_undo_and_save(tmp_path):
    a = historical_split(read(SYNTHETIC_PB))
    f = Fraction('synthetic archive', pb=a)
    original = a.included.copy()
    assert a.frozen
    with pytest.raises(ValueError):
        a.values[0,0] = 42
    for edit in (lambda: a.toggle_cycles([3]), lambda: a.toggle_block(1), a.reset,
                 lambda: a.set_setting('stat_mode','geometric'), lambda: a.set_mapping(a.mapping),
                 lambda: a.propose_chauvenet(), lambda: a.restore_mapping(None), a.undo):
        with pytest.raises(ValueError, match='Frozen'):
            edit()
    for export in (lambda: fraction_row(f, datetime.now(UTC)), lambda: clipboard_text(f), lambda: cycles_csv_text(a)):
        with pytest.raises(FractionError):
            export()
    archive = fraction_row(f, datetime.now(UTC), allow_legacy_per_ratio=True)
    assert 'archive' in archive.values['Selection Archive']
    assert archive.values['Pb Cycle Selection'] == 'per_ratio'
    assert archive.values['Pb Strict Group Consistent'] == 'false'
    revision = a.selection_revision
    preview = a.unify_preview()
    assert a.selection_revision == revision
    np.testing.assert_array_equal(a.included, original)
    assert preview['newly_rejected_rows'] and preview['before']['rho']
    parent = a.reduction_version
    op = a.unify_selection()
    assert not a.frozen and a.parent_reduction == parent and a.reduction_version != parent
    a.undo()
    assert a.frozen and a.reduction_version == parent
    np.testing.assert_array_equal(a.included, original)
    a.redo()
    restored, problems = load_session(save_session(SessionState([f]), tmp_path/'unified.rawtims'))
    assert not problems
    b = restored.analyses()[0]
    assert b.parent_reduction == parent and b.reduction_version == a.reduction_version
    np.testing.assert_array_equal(a.included, b.included)
    b.undo()
    assert b.frozen
    np.testing.assert_array_equal(original, b.included)


def test_publish_default_refuses_legacy():
    import inspect
    from rawtims.upbdb_publish import attach_and_publish
    assert inspect.signature(attach_and_publish).parameters['allow_legacy'].default is False


def test_mapping_join_leave_and_history_remain_atomic():
    from rawtims.mapping import MethodMapping
    base = specimen()
    names = ['R65' if k == '202/205 D' else k for k in base.keys]
    a = Analysis(replace(base.run, functions=tuple(build_functions(names))))
    a.set_spike_type('535')
    assert 'R65' not in a.group_keys
    a.toggle_cycles([4], ['206/205 D'], False)
    a.toggle_cycles([8], ['R65'], False)
    before = a.included.copy()
    # A mapping joins a formerly unmapped shorthand function to the strict group.
    mapping = MethodMapping('synthetic remap', 'Pb', {'206Pb/205Pb': {'function':'R65'}}).apply(a)
    a.set_mapping(mapping)
    invariant(a)
    assert not a.included_for('R65')[4] and a.included_for('R65')[8]
    a.undo()
    np.testing.assert_array_equal(a.included, before)
    a.redo()
    invariant(a)
    b = replay(a.run, a.history, spike_type='535')
    invariant(b)
    np.testing.assert_array_equal(a.included, b.included)


@pytest.mark.parametrize('spike', ['535', '2535', None])
def test_writer_to_sibling_idtims_reader(tmp_path, spike):
    """Paired-worktree integration; each repo also tests its standalone boundary."""
    import os
    from pathlib import Path
    import subprocess
    sibling = Path(__file__).resolve().parents[2]/'IDTIMS_UPbRPy-strict'
    python = sibling.parent/'IDTIMS_UPbRPy'/'.venv/bin/python'
    if not (sibling/'src/IDTIMS_UPbRPy/selection_policy.py').exists() or not python.exists():
        pytest.skip('paired ID-TIMS worktree/interpreter is unavailable')
    a = specimen()
    f = Fraction('SYNTHETIC writer-reader', pb=a, spike_type=spike)
    a.toggle_cycles([0, 2], ['208/205 D'], False)
    path = tmp_path/'synthetic-handoff.csv'
    path.write_text(csv_text([fraction_row(f, datetime.now(UTC))]))
    code = '''import sys
from IDTIMS_UPbRPy.fractions import read_fractions
from IDTIMS_UPbRPy.selection_policy import validate_selection
row=read_fractions(sys.argv[1]).frame.iloc[0]
notes=validate_selection(row)
assert row['Pb Selection Policy']=='filament-strict/1'
assert str(row['Pb Strict Group Consistent']).lower()=='true'
assert any('overlap' in note for note in notes)
print('synthetic filament writer -> ID-TIMS reader: passed')
'''
    result = subprocess.run([str(python), '-c', code, str(path)], capture_output=True, text=True,
                            env={**os.environ, 'PYTHONPATH':str(sibling/'src'), 'PYTHONDONTWRITEBYTECODE':'1'})
    assert result.returncode == 0, result.stdout+result.stderr


def test_strict_shared_validity_and_provenance_include_log_domain():
    a = specimen()
    a.values[0, a.index('206/205 D')] = -1
    a.values[1, a.index('206/204 D')] = np.nan
    a.set_setting('stat_mode', 'geometric')
    invariant(a)
    assert all(not a.included_for(k)[:2].any() for k in a.group_keys)
    evidence = a.selection_provenance()
    assert len({evidence['members'][k]['n'] for k in a.group_keys}) == 1
    assert len({evidence['members'][k]['retained_rows_sha256'] for k in a.group_keys}) == 1
    for key in a.group_keys:
        assert a.stats(key).n_used == evidence['members'][key]['n']


@pytest.mark.parametrize('row,make_current', [
    ({'Pb Cycle Selection':'per_ratio'}, False),
    ({'Pb Selection Policy':'filament-strict/1', 'Pb Strict Group Consistent':'false'}, False),
    ({'Selection Archive':'frozen per_ratio archive'}, True),
])
def test_publication_and_pending_outbox_cannot_bypass_archive_guard(row, make_current):
    from rawtims.upbdb_workflow import queue_publication, send_publication
    from rawtims.upbdb_transfer import canonical_json
    spec = {'canonical_row':canonical_json(row), 'session':{}}
    class Client:
        def reduction_journal(self): return self
        def get(self, key): return {'state':'pending', 'spec':spec, 'make_current':make_current}
    for call in (lambda: queue_publication(Client(), spec, make_current=make_current),
                 lambda: send_publication(Client(), 'synthetic-pending-entry')):
        with pytest.raises(ValueError, match='archive'):
            call()


def test_repeated_migration_undo_preserves_parent_lineage(tmp_path):
    a = Analysis(read(SYNTHETIC_PB))
    f = Fraction('SYNTHETIC nested lineage', pb=a, spike_type='535')
    a.toggle_cycles([3], ['206/205 D'], False)
    a.toggle_cycles([7], ['202/205 D'], False)
    f.spike_type = '2535'
    root = a.reduction_version
    a.unify_selection()
    child = a.reduction_version
    f.spike_type = '535'
    a.toggle_cycles([9], ['202/205 D'], False)
    f.spike_type = '2535'
    assert a.frozen and a.parent_reduction == root
    a.unify_selection()
    assert a.parent_reduction == child
    state, problems = load_session(save_session(SessionState([f]), tmp_path/'nested.rawtims'))
    assert not problems
    b = state.analyses()[0]
    b.undo()
    assert b.frozen and b.reduction_version == child and b.parent_reduction == root
    b.redo()
    assert not b.frozen and b.parent_reduction == child
