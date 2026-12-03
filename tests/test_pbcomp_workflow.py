"""Invented portable sessions, mask review, precision, exports and ML means."""
import json
from types import SimpleNamespace

import numpy as np
import pytest
from numpy.testing import assert_allclose
from openpyxl import load_workbook
from pbcomp_synthetic import forward, spike_dict, workbook

from rawtims.pbcomp.combine import combine
from rawtims.pbcomp.export import export_composition
from rawtims.pbcomp.session import CompositionSession, composition_text, name_key


def session_pair(tmp_path):
    _, mixed, unspiked, _ = forward(lam=.98)
    ic = workbook(tmp_path / '01_Synthetic_L3_IC.xlsx', unspiked[:3])
    ds = workbook(tmp_path / '09_Synthetic_L3_DS.xlsx', mixed)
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
    assert name_key('01_Fictional-L3-IC.xlsx') == name_key('84_Fictional_L3_DS.TIMSDP')
    _, mixed, unspiked, _ = forward(lam=.98)
    paths = [workbook(tmp_path/'1_Alpha_L1_IC.xlsx', unspiked[:3]),
             workbook(tmp_path/'2_Beta_L2_DS.xlsx', mixed),
             workbook(tmp_path/'3_Beta_L2_IC.xlsx', unspiked[:3], seed=3),
             workbook(tmp_path/'4_Alpha_L1_DS.xlsx', mixed, seed=5)]
    session = CompositionSession()
    session.add_paths(paths[::-1])
    for pair in session.pairs:
        assert name_key(session.runs[pair.ic].data.file_name) == name_key(session.runs[pair.ds].data.file_name)
        assert not pair.confirmed
    # Repeated analysis names must not resolve an ambiguous pair by iteration.
    workbook(tmp_path/'5_Alpha_L1_DS.xlsx', mixed, seed=7)
    session = CompositionSession()
    session.add_paths([*paths, tmp_path/'5_Alpha_L1_DS.xlsx'])
    alpha = next(p for p in session.pairs if p.sample == 'alpha l1')
    assert alpha.ds is None


def test_masks_live_result_and_portable_history(tmp_path):
    session = session_pair(tmp_path)
    pair = session.pairs[0]
    before = session.result(pair)
    run = session.runs[pair.ic]
    assert not before.ic.accepted_mask[0]
    run.toggle(1, False)  # Force inclusion of an intensity-filtered cycle.
    after = session.result(pair)
    assert after.ic.accepted_mask[0]
    assert after.ic.N3 == before.ic.N3 + 1
    run.undo_edit()
    assert_allclose(session.result(pair).ratios, before.ratios)
    run.undo_edit(True)
    reopened = CompositionSession.from_dict(json.loads(json.dumps(session.to_dict())))
    assert reopened.runs[pair.ic].history[-1]['cycle'] == 1
    assert_allclose(reopened.result(reopened.pairs[0]).ratios, after.ratios)
    assert reopened.settings == session.settings


def test_exports_table_order_precision_and_atomic_failure(tmp_path):
    session = session_pair(tmp_path)
    result = session.result(session.pairs[0])
    path = export_composition(session, tmp_path/'invented.xlsx')
    book = load_workbook(path)
    assert book.sheetnames == ['Table 1', 'Table S1 IC', 'Table S2 DS']
    assert [book['Table 1'].cell(1, i).value for i in (3, 5, 7, 9, 11)] == ['± 2σ'] * 5
    assert book['Table 1']['L1'].value == 'p'
    assert book['Table 1']['B2'].value == pytest.approx(result.ratios[0])
    assert '2SD' not in str(list(book['Table 1'].values))
    assert 'p = spike proportion' in str(list(book['Table 1'].values))
    assert 'Uncertainties are absolute ± 2σ' in str(list(book['Table 1'].values))
    assert [book['Table S1 IC'].cell(1, i).value for i in range(2, 5)] == ['N1', 'N2', 'N3']
    for sheet in ('Table S1 IC', 'Table S2 DS'):
        assert [book[sheet].cell(1, i).value for i in (7, 9, 11)] == ['%SE (1σ)'] * 3
    book.close()
    data = json.loads(export_composition(session, tmp_path/'invented.json').read_text())
    assert data['results'][0]['covariance'] == result.covariance.tolist()
    assert data['session']['pairs'][0]['confirmed']
    assert composition_text(17.523456789, .001234567) == ('17.523457', '0.001235')
    original = path.read_bytes()
    session.pairs[0].ds = None
    with pytest.raises(ValueError):
        export_composition(session, path)
    assert path.read_bytes() == original


def test_relative_ml_overdispersion_analytic_symmetric_case():
    mu = np.array([18., 15., 38.])
    s, delta = .001, .01
    cov = np.diag((mu*s)**2)
    rows = [SimpleNamespace(ratios=mu*(1+offset), covariance=cov) for offset in (-delta, delta)]
    mean = combine(rows)
    expected = np.sqrt(delta**2 - s**2)
    assert_allclose(mean.value, mu, rtol=1e-12)
    assert_allclose(mean.overdispersion_rel, expected, rtol=3e-7)
    assert_allclose(mean.covariance, np.diag((mu*delta)**2)/2, rtol=3e-7)
    assert mean.MSWD == pytest.approx(200.)
    assert mean.to_dict()['overdispersion_rel'] == mean.overdispersion_rel
    single = combine(rows[:1])
    assert single.overdispersion_rel == 0 and single.MSWD is None
    np.testing.assert_array_equal(single.covariance, cov)
    np.testing.assert_array_equal(single.value, rows[0].ratios)
