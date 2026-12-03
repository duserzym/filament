"""Opt-in real HTTP round trip; writes invented records to a throwaway upbdb."""
import os
from uuid import uuid4

import numpy as np
import pytest
from pbcomp_synthetic import forward, spike_dict, workbook

from rawtims.pbcomp.session import CompositionSession
from rawtims.upbdb import Client
from rawtims.upbdb_pbcomp import (
    api_list,
    create_fraction,
    fraction_payload,
    prepare_publication,
    send_publication,
    spike_versions,
)

pytestmark = [pytest.mark.live, pytest.mark.skipif(
    not (os.environ.get('UPBDB_URL') and os.environ.get('UPBDB_TOKEN')),
    reason='Set UPBDB_URL and UPBDB_TOKEN for a throwaway upbdb server',
)]


class EnvironmentToken:
    """Never persist the test credential in keyring, cache, journal or fixtures."""
    def get(self, _server):
        return os.environ['UPBDB_TOKEN']

    def delete(self, _server):
        pass


@pytest.mark.parametrize('scheme', ['hamelin_linear_2025', 'rudge_exponential'])
def test_live_pb_composition_round_trip(tmp_path, request, scheme):
    # Credentials alone must never turn a regular quick/full run into writes.
    if request.config.getoption('markexpr') != 'live':
        pytest.skip('Explicitly select this test with pytest -m live')
    client = Client(os.environ['UPBDB_URL'], cache_dir=tmp_path/'cache', token_store=EnvironmentToken())
    client.use_token()  # GET /v1/accounts/me, same path as desktop sign-in.
    labs = api_list(client, 'labs')
    requested_lab = os.environ.get('UPBDB_LAB_ID')
    lab = next((lab for lab in labs if lab['id'] == requested_lab), None) if requested_lab else next(
        (lab for lab in labs if lab.get('my_role') in ('owner', 'member') or lab.get('can_manage')), None)
    assert lab, 'Test token needs a writable lab (optionally select it with UPBDB_LAB_ID)'
    lab_id = lab['id']
    invented = 'FILAMENT-SYNTHETIC-' + uuid4().hex
    # Provision an explicitly synthetic calibration so no real calibration or
    # lab specimen is needed and the synthetic forward model stays consistent.
    solution = client._request('POST', 'tims/spikes', payload={
        'lab_id': lab_id, 'registry_id': invented, 'name': invented, 'spike_type': '74',
        'isotopes': ['207Pb', '204Pb'], 'description': 'Invented filament integration test',
        'first_version': {'version': 'synthetic-1', 'composition': {
            'ratios': spike_dict()['spike']['versions'][0]['ratios'], 'concentrations': {}}},
    }).payload
    version_id = solution['subfractions'][0]['versions'][0]['id']
    choices = spike_versions(client, lab_id)
    choice = next(c for c in choices if c['version_id'] == version_id)
    assert choice['current'] and choice['content_hash']
    sample = client._request('POST', 'samples', payload={
        'name': invented, 'comment': 'Invented synthetic Pb composition; no real lab data',
    }).payload
    fraction = create_fraction(client, fraction_payload(
        sample['id'], 'l4', 'apatite', 'leachate', 'L4', lab_id=lab_id,
        notes='Invented filament live test'), confirmed=True)
    # /fractions uses sample=; sample_id= is not a supported filter in c765b67.
    fractions = api_list(client, 'fractions', sample=sample['id'])
    target = next(f for f in fractions if f['id'] == fraction['id'] and f['run_kind'] == 'pb_composition')
    _, mixed, unspiked, _ = forward(lam=.98)
    ic = workbook(tmp_path/'07_B123_F02_XY9_L4_IC-1001.XLSX', unspiked[:3])
    ds = workbook(tmp_path/'07_B122_F15_XY9_L4_DS74_dyn2-0998.XLSX', mixed)
    session = CompositionSession()
    assert session.add_paths([ds, ic]) == []
    pair = session.pairs[0]
    assert pair.ds and not pair.confirmed
    pair.confirmed = True
    session.settings['scheme'] = scheme
    session.spikes, session.spike_index = [choice], 0
    local = session.result(pair)
    key = prepare_publication(client, session, pair, {**target, 'expected_current_id': None})
    outcome = send_publication(client, key)
    revision_id = outcome['revision']['revision_id']
    assert outcome['current']['is_current']
    rows = api_list(client, 'tims/pb-compositions', sample_id=sample['id'])
    stored = next(r for r in rows if r['revision_id'] == revision_id)
    detail = client._request('GET', 'tims/pb-compositions/' + revision_id).payload
    for record in (stored, detail):
        assert record['is_current'] and record['fraction_id'] == fraction['id']
        assert record['spike']['version_id'] == version_id
        np.testing.assert_array_equal([record[k] for k in ('r64', 'r74', 'r84')], local.ratios[:3])
        np.testing.assert_array_equal(record['cov'], local.covariance)
    assert {'ic_acquisition_id', 'ds_acquisition_id', 'ic', 'ds'} <= detail['evidence'].keys()
    assert send_publication(client, key) == outcome
