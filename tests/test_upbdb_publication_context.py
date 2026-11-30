"""Synthetic clarification-10 handoff and unchanged-publication regression checks."""
import json
from copy import copy, deepcopy
from datetime import UTC, datetime
from uuid import UUID

import pytest
from test_upbdb_reduction import Tokens, outputs, setup_fraction
from upbdb_fake import AUTHOR, BATCH, FRACTION, LAB, SAMPLE, FakeServer

from rawtims.fractions import apply_link, database_link_values, fraction_row
from rawtims.session import SessionState
from rawtims.upbdb import Candidate, Client, ConnectionFailed, DatabaseError
from rawtims.upbdb_publish import attach_and_publish
from rawtims.upbdb_transfer import parse_canonical, sha256
from rawtims.upbdb_workflow import (
    prepare_database_publication,
    queue_publication,
    send_publication,
)


@pytest.fixture
def connection(tmp_path):
    server = FakeServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    client.use_token()
    return client, server


def publish_folder(client, folder, **kw):
    return attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, **kw)['revisions'][0]


def prepare(client, fraction, context):
    return prepare_database_publication(client, fraction, context, SessionState(fractions=[fraction]), author_id=AUTHOR)


def test_published_handoff_matches_linked_file_export_field_by_field(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    spec = prepare(client, fraction, context)
    revision = send_publication(client, queue_publication(client, spec))
    row = parse_canonical(revision['canonical_row'])
    batch, record = server.batch_contexts[BATCH], server.fraction_contexts[FRACTION]
    link = Candidate(record, record['sample'], batch, row['Database Read At']).confirm(client.server, 'synthetic')
    linked = copy(fraction)
    apply_link(linked, link)
    exported = fraction_row(linked, datetime(2000, 1, 1, tzinfo=UTC)).values
    for key in database_link_values(link):
        assert row[key] == exported[key], key
    for key, value in exported.items():
        if key != 'Exported At':
            assert row[key] == value, key
    version = batch['spike_versions'][batch['spikes'][0]['spike_version_id']]
    # These exact fields gate ID-TIMS load_current and document_registry.
    assert row['Spike Solution'] == f"{version['registry_id']}/{version['subfraction']}/{version['version']}"
    assert row['Spike Version UID'] == version['id']
    assert row['Spike Weight (g)'] == float(batch['spikes'][0]['spike_weight_g'])
    assert row['Capsule Set'] == 'Synthetic capsules' and row['Beaker'] == 'SYN9'
    assert row['Source Grain UID'] == str(UUID(int=12)) and row['Source Spot UID'] == str(UUID(int=13))
    assert row['Source Fragment Note'] == 'synthetic chip' and row['Chemistry Batch UID'] == BATCH
    assert row['Annealing Temperature (°C)'] == 900 and row['Chemical Abrasion Duration (h)'] == 12
    assert 'SP-TIMS-SPIKE SYNTHETIC535/master/v1' in row['Chemistry Steps']
    session = json.loads(server.blobs[revision['session_blob_id']]['bytes'])
    assert session['fractions'][0]['database_link']['chemistry']['spike_version_uid'] == version['id']
    assert fraction.database_link is None  # Preview does not mutate the user's local setup.
    assert sha256(revision['canonical_row']) == revision['row_hash']


def test_headless_context_and_missing_spike_warning(connection, tmp_path):
    client, server = connection
    server.batch_contexts[BATCH]['spikes'] = []
    revision = publish_folder(client, outputs(tmp_path))
    row = parse_canonical(revision['canonical_row'])
    assert not row.get('Spike Solution') and not row.get('Spike Version UID')
    assert any('No recorded database spike addition' in w for w in revision['warnings'])
    assert row['Capsule Set'] == 'Synthetic capsules'


def test_context_refresh_and_offline_pin_batching_and_unbatched_paging(connection, monkeypatch):
    client, server = connection
    others = [str(UUID(int=9000 + i)) for i in range(30)]
    for fraction_id in others:
        server.fraction_contexts[fraction_id] = {**deepcopy(server.fraction_contexts[FRACTION]), 'id': fraction_id}
    overviews = [{'fraction_id': fid, 'sample_id': SAMPLE, 'batch_id': BATCH} for fid in [FRACTION, *others]]
    first = client.publication_links(overviews)
    calls = [r for r in server.requests if '/tims/batches/' in r[1]]
    assert len(calls) == 1 and len(first) == 31
    server.offline = True
    assert client.publication_links(overviews)[FRACTION].chemistry == first[FRACTION].chemistry
    server.offline = False
    server.batch_contexts[BATCH]['spikes'][0]['spike_weight_g'] = '0.00002'
    assert client.publication_links(overviews)[FRACTION].chemistry.spike_weight_g == 0.00002
    for record in server.fraction_contexts.values():
        record['batch_id'] = None
    for overview in overviews:
        overview['batch_id'] = None
    server.page_size = 10
    server.requests.clear()
    links = client.publication_links(overviews)
    assert len(links) == 31
    assert len([r for r in server.requests if r[1] == '/v1/fractions']) == 4
    assert not [r for r in server.requests if '/tims/batches/' in r[1]]
    with monkeypatch.context() as revoked:
        revoked.setattr(client, '_get', lambda *args: (_ for _ in ()).throw(DatabaseError('Forbidden', status=403)))
        with pytest.raises(DatabaseError):
            client.publication_links(overviews)
    server.offline = True
    with pytest.raises(ConnectionFailed):
        client.publication_links(overviews)  # Revoked context is not resurrected from cache.


@pytest.mark.parametrize('make_current', [False, True])
def test_repeat_folder_is_noop_current_or_latest_without_allocations(connection, tmp_path, make_current, monkeypatch):
    client, server = connection
    folder = outputs(tmp_path)
    monkeypatch.setattr('rawtims.upbdb.now_iso', lambda: '2000-01-01T00:00:00+00:00')
    first = publish_folder(client, folder, make_current=make_current)
    original_count = (len(server.acquisitions), len(server.parameters), len(server.blobs))
    monkeypatch.setattr('rawtims.upbdb.now_iso', lambda: '2001-01-01T00:00:00+00:00')
    server.requests.clear()
    second = publish_folder(client, folder, make_current=make_current)
    assert second['id'] == first['id'] and second['unchanged'] and 'Nothing changed' in second['message']
    assert second['row_hash'] == first['row_hash'] and second['session_blob_id'] == first['session_blob_id']
    assert second['parameters_id'] == first['parameters_id'] and second['evidence'] == first['evidence']
    assert len(server.ratios) == 1
    assert (len(server.acquisitions), len(server.parameters), len(server.blobs)) == original_count
    writes = [r for r in server.requests if r[0] != 'GET' and not r[1].endswith(('suggest-links', 'details'))]
    assert writes == []
    assert parse_canonical(second['canonical_row'])['Database Read At'] == '2000-01-01T00:00:00+00:00'


def test_existing_draft_can_be_explicitly_made_current_without_new_revision(connection, tmp_path):
    client, server = connection
    folder = outputs(tmp_path)
    draft = publish_folder(client, folder)
    result = publish_folder(client, folder, make_current=True)
    assert result['id'] == draft['id'] and result['unchanged'] and result['made_current']
    assert server.current == draft['id'] and len(server.ratios) == 1


def test_repeat_raw_run_view_is_not_a_session_change(connection, tmp_path):
    from scripts.make_raw_fixture import synthetic_raw, write_synthetic_workbook
    client, server = connection
    raw, params = synthetic_raw(tmp_path)
    write_synthetic_workbook(raw, params)
    first = publish_folder(client, raw)
    second = publish_folder(client, raw)
    assert second['unchanged'] and second['id'] == first['id'] and len(server.ratios) == 1


@pytest.mark.parametrize('change', ['mask', 'parameters', 'chemistry', 'evidence', 'history'])
def test_scientific_changes_still_create_revision(connection, tmp_path, change):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    first_spec = prepare(client, fraction, context)
    first = send_publication(client, queue_publication(client, first_spec))
    if change == 'mask':
        fraction.pb.toggle_cycles([1], include=False)
    elif change == 'parameters':
        fraction.pb.set_setting('k_sigma', 3.5)
    elif change == 'chemistry':
        server.batch_contexts[BATCH]['spikes'][0]['spike_weight_g'] = '0.00003'
    elif change == 'history':
        fraction.pb.toggle_cycles([1], include=False)
        fraction.pb.undo()  # Same active mask; redo/undo provenance still matters.
    else:
        acquisition = next(a for a in server.acquisitions.values() if a['element'] == 'Pb')
        payload = {k: acquisition[k] for k in ('lab_id', 'fraction_id', 'element', 'run_name')}
        payload['files'] = [{k: f[k] for k in ('kind', 'original_name', 'blob_id', 'bundle_id')} for f in acquisition['files']]
        distinct = client.create_acquisition(payload, identity='explicit-distinct-evidence')
        selected = context['selections']['Pb']
        old_file = selected['workbook_file_id']
        selected['acquisition_id'], selected['workbook_file_id'] = distinct['id'], distinct['files'][0]['id']
        context['evidence'] = [{**e, 'file_id': selected['workbook_file_id']} if e['file_id'] == old_file else e for e in context['evidence']]
    spec = prepare(client, fraction, context)
    assert spec['comparison']['existing_revision'] is None
    second = send_publication(client, queue_publication(client, spec))
    assert second['id'] != first['id'] and len(server.ratios) == 2


def test_current_match_wins_over_different_latest_draft(connection, tmp_path):
    client, server = connection
    folder = outputs(tmp_path)
    current = publish_folder(client, folder, make_current=True)
    fraction, context = setup_fraction(client, folder)
    fraction.pb.toggle_cycles([1], include=False)
    draft = send_publication(client, queue_publication(client, prepare(client, fraction, context)))
    assert draft['id'] != current['id']
    result = publish_folder(client, folder)
    assert result['unchanged'] and result['id'] == current['id'] and len(server.ratios) == 2


def test_mutated_preview_cannot_reuse_stale_comparison(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    send_publication(client, queue_publication(client, prepare(client, fraction, context)))
    spec = prepare(client, fraction, context)
    assert spec['comparison']['existing_revision']
    spec['session']['runs'][0]['redo_history'] = [{'synthetic': 'new provenance'}]
    revision = send_publication(client, queue_publication(client, spec))
    assert not revision.get('unchanged') and len(server.ratios) == 2


def test_offline_outbox_keeps_preview_database_pin(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    spec = prepare(client, fraction, context)
    pinned = spec['canonical_row']
    key = queue_publication(client, spec)
    server.offline = True
    assert send_publication(client, key)['queued'] == key
    server.offline = False
    server.batch_contexts[BATCH]['spikes'][0]['spike_weight_g'] = '0.00009'
    revision = send_publication(client, key)
    assert revision['canonical_row'] == pinned
    assert parse_canonical(revision['canonical_row'])['Spike Weight (g)'] != 0.00009


def test_reusing_draft_does_not_bypass_expected_current(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    draft = send_publication(client, queue_publication(client, prepare(client, fraction, context)))
    unchanged = prepare(client, fraction, context)
    assert unchanged['comparison']['existing_revision']['id'] == draft['id']
    # Another actor advances current after the preview. Approval must conflict.
    other = {**deepcopy(server.ratios[draft['id']]), 'id': server.new_id()}
    server.ratios[other['id']] = other
    server.current = other['id']
    with pytest.raises(DatabaseError) as error:
        send_publication(client, queue_publication(client, unchanged, make_current=True))
    assert error.value.code == 'current_conflict'
    assert len(server.ratios) == 2 and server.current == other['id']
