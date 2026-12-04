"""Opt-in real HTTP round trip; writes invented records to a throwaway upbdb."""
import os
from uuid import uuid4

import pytest
from pbcomp_synthetic import forward, workbook

from rawtims.pbcomp.session import CompositionSession
from rawtims.upbdb import Client
from rawtims.upbdb_pbcomp import (
    api_list,
    create_fraction,
    fraction_payload,
    prepare_publication,
    send_publication,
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


def test_live_pb_ratio_round_trip(tmp_path, request):
    # Credentials alone must never turn a regular quick/full run into writes.
    if request.config.getoption('markexpr') != 'live':
        pytest.skip('Explicitly select this test with pytest -m live')
    client = Client(os.environ['UPBDB_URL'], cache_dir=tmp_path/'cache', token_store=EnvironmentToken())
    client.use_token()
    labs = api_list(client, 'labs')
    requested_lab = os.environ.get('UPBDB_LAB_ID')
    lab = next((lab for lab in labs if lab['id'] == requested_lab), None) if requested_lab else next(
        (lab for lab in labs if lab.get('my_role') in ('owner', 'member') or lab.get('can_manage')), None)
    assert lab, 'Test token needs a writable throwaway lab (optionally select UPBDB_LAB_ID)'
    lab_id = lab['id']
    invented = 'FILAMENT-SYNTHETIC-' + uuid4().hex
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
    session.runs[pair.ic].toggle(1, False, automatic=False)
    local = session.result(pair)
    key = prepare_publication(client, session, pair, {**target, 'expected_current_id': None})
    outcome = send_publication(client, key)
    revision_id = outcome['revision']['revision_id']
    assert outcome['current']['is_current']
    rows = api_list(client, 'tims/pb-ratio-revisions', sample_id=sample['id'])
    stored = next(r for r in rows if r['revision_id'] == revision_id)
    detail = client._request('GET', 'tims/pb-ratio-revisions/' + revision_id).payload
    assert stored['is_current'] and detail['is_current']
    assert stored['content_hash'] == detail['content_hash']
    for role in ('ic', 'ds'):
        summary = getattr(local, role)
        assert detail[role]['means'] == summary.to_dict()['means']
        assert detail[role]['se_pct'] == summary.to_dict()['se_pct']
        assert detail[role]['N3'] == sum((a and b) or f for a, b, f in zip(
            detail[role]['masks']['outlier'], detail[role]['masks']['manual'],
            detail[role]['masks'].get('forced', [False]*summary.N1), strict=True))
        if role == 'ic':
            assert detail[role]['masks']['forced'][0] is True
        file = detail['files'][role]
        original = client.download_blob({**file, 'sha256': file['blob_sha256']})
        from rawtims.upbdb_transfer import file_digest
        assert file_digest(original) == (detail[role]['sha256'], file['size_bytes'])
    assert send_publication(client, key) == outcome
    # Publishing a new measured revision changes only the ratio current. A stale
    # preview must preserve that current and return explicit-choice conflict.
    from rawtims.upbdb_pbcomp import PbPublicationError
    run = session.runs[pair.ic]
    accepted = local.ic.accepted_mask
    run.toggle(int(run.data.cycle_numbers[next(i for i, keep in enumerate(accepted) if keep)]), True)
    stale = prepare_publication(client, session, pair, {**target, 'expected_current_id': None})
    with pytest.raises(PbPublicationError) as error:
        send_publication(client, stale)
    assert error.value.status == 409 and error.value.code == 'current_conflict'
    assert api_list(client, 'tims/pb-compositions', sample_id=sample['id']) == []
