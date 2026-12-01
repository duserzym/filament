"""Round 2 contract: bounded reads and atomic, cross-account content identity."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID

import pytest
from test_upbdb_reduction import Tokens, outputs
from upbdb_fake import AUTHOR, FRACTION, LAB, FakeServer

from rawtims.upbdb import Client, DatabaseError
from rawtims.upbdb_transfer import acquisition_content_key, canonical_json, sha256
from rawtims.upbdb_workflow import (
    AttachRun,
    attach_runs,
    read_parent,
    scan_folders,
    suggest_runs,
)


@pytest.fixture
def connection(tmp_path):
    server = FakeServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    client.use_token()
    return client, server


class OtherTokens(Tokens):
    def get(self, _server):
        return 'synthetic-other'


def other_client(client, server, tmp_path):
    other = Client(client.server, cache_dir=tmp_path / 'cache', transport=server, token_store=OtherTokens())
    other.use_token()
    return other


def requests(server, suffix, method=None):
    return [r for r in server.requests if r[1].endswith('/' + suffix) and (method is None or r[0] == method)]


def test_folder_suggestions_batch_boundaries_order_duplicates_and_truncation(connection):
    client, server = connection
    ambiguous = 'synthetic ambiguous Pb.xls'
    server.suggestions[ambiguous] = {
        'parsed': {'name': ambiguous, 'element': 'Pb'}, 'match_status': 'ambiguous',
        'candidates': [{'fraction_id': str(UUID(int=i)), 'sample_id': str(UUID(int=4)),
                        'sample_name': 'SYNTHETIC', 'fraction_name': 'z1'} for i in range(20, 32)],
    }
    names = [f'synthetic {i} Pb.xls' for i in range(998)] + [ambiguous, 'same U.xls', 'same U.xls']
    rows = suggest_runs(client, LAB, [AttachRun(name, None) for name in names])
    calls = requests(server, 'suggest-links')
    assert [len(json.loads(r[4])['names']) for r in calls] == [500, 500, 1]
    assert all(r[0] == 'POST' and 'Idempotency-Key' not in r[3] for r in calls)
    assert [r.run_name for r in rows] == names
    assert rows[-2].element == rows[-1].element == 'U'
    row = rows[-3]
    assert row.match_status == 'ambiguous' and row.candidates_truncated and len(row.candidates) == 10
    assert not row.confirmed and row.fraction_id is None and not server.acquisitions
    assert suggest_runs(client, LAB, []) == []
    assert len(requests(server, 'suggest-links')) == 3


def test_post_read_cache_etag_includes_body_and_account(connection, tmp_path):
    client, server = connection
    first = client.suggest_links_batch(LAB, ['first Pb.xls'])
    assert client.suggest_links_batch(LAB, ['first Pb.xls']) == first
    assert server.responses[-1] == 304
    client.suggest_links_batch(LAB, ['second U.xls'])
    assert 'If-None-Match' not in requests(server, 'suggest-links')[-1][3]
    other = other_client(client, server, tmp_path)
    other.suggest_links_batch(LAB, ['first Pb.xls'])
    assert 'If-None-Match' not in requests(server, 'suggest-links')[-1][3]
    assert client.reduction_journal().path != other.reduction_journal().path
    server.offline = True
    assert client.suggest_links_batch(LAB, ['first Pb.xls']) == first
    assert not server.idempotency


def test_content_key_reference_vector_and_multiset():
    files = [{'kind': 'xls', 'sha256': 'a' * 64, 'original_name': 'ignored'},
             {'kind': 'raw', 'sha256': 'b' * 64}]
    expected = '[{"kind":"raw","sha256":"' + 'b' * 64 + '"},{"kind":"xls","sha256":"' + 'a' * 64 + '"}]'
    assert acquisition_content_key(files) == sha256(expected)
    assert acquisition_content_key(reversed(files)) == acquisition_content_key(files)
    assert acquisition_content_key(files + [files[0]]) != acquisition_content_key(files)
    assert acquisition_content_key([]) is None
    with pytest.raises(TypeError):
        canonical_json([])  # Canonical document roots remain objects.
    with pytest.raises(ValueError):
        acquisition_content_key([{'kind': 'xls', 'sha256': 'A' * 64}])


def acquisition_payload(client, *, lab_id=LAB, content=b'synthetic workbook', **metadata):
    blob = client.upload_blob(content, lab_id)
    return {'lab_id': lab_id, 'fraction_id': None, 'element': 'Pb', 'run_name': 'synthetic Pb.xls',
            'files': [{'kind': 'xls', 'original_name': 'synthetic Pb.xls', 'blob_id': blob, 'bundle_id': None}],
            'content_key': acquisition_content_key([{'kind': 'xls', 'sha256': sha256(content)}]), **metadata}


def test_two_account_concurrent_attach_atomic_replay_preserves_original(connection, tmp_path):
    client, server = connection
    other = other_client(client, server, tmp_path)
    first = acquisition_payload(client, fraction_id=FRACTION, state='superseded', note='original metadata')
    second = {**first, 'fraction_id': None, 'state': 'usable', 'run_name': 'alternative Pb.xls', 'note': 'ignored'}
    second['files'] = [{**first['files'][0], 'original_name': 'alternative Pb.xls'}]
    barrier = Barrier(2)

    def create(connection, payload, identity):
        barrier.wait(timeout=5)
        return connection.create_acquisition(payload, identity=identity)

    with ThreadPoolExecutor(max_workers=2) as executor:
        jobs = [executor.submit(create, client, first, 'first'), executor.submit(create, other, second, 'second')]
        results = [job.result(timeout=10) for job in jobs]
    assert results[0] == results[1]
    assert len(server.acquisitions) == 1
    assert sorted(server.responses[-2:]) == [200, 201]
    original = results[0]
    replay = other.create_acquisition({**second, 'note': 'still ignored'}, identity='third')
    assert replay == original  # Includes original file IDs, link, creator, state and notes.


def test_content_key_validation_lab_scope_and_explicit_opt_out(connection):
    client, server = connection
    payload = acquisition_payload(client)
    bad = {**payload, 'content_key': '0' * 64}
    with pytest.raises(DatabaseError) as error:
        client.create_acquisition(bad, identity='bad-key')
    assert error.value.status == 422 and error.value.code == 'sha256_mismatch'
    with pytest.raises(DatabaseError):
        client.create_acquisition({**payload, 'files': []}, identity='empty-key')
    with pytest.raises(DatabaseError):
        client.create_acquisition({**payload, 'lab_id': str(UUID(int=9))}, identity='foreign-reference')
    first = client.create_acquisition(payload, identity='lab-one')
    second_lab = acquisition_payload(client, lab_id=str(UUID(int=9)))
    second = client.create_acquisition(second_lab, identity='lab-two')
    assert first['id'] != second['id'] and first['content_key'] == second['content_key']
    for identity in ('distinct-one', 'distinct-two'):
        client.create_acquisition({**payload, 'content_key': None}, identity=identity)
    assert len(server.acquisitions) == 4


def test_content_key_counts_repeated_files_and_raw_manifest_not_member(connection, tmp_path):
    client, _server = connection
    raw = tmp_path / 'synthetic.raw'
    raw.mkdir()
    (raw / 'one.dat').write_bytes(b'synthetic member')
    bundle = client.upload_bundle(raw, LAB)
    file = {'kind': 'raw', 'original_name': raw.name, 'bundle_id': bundle['id'], 'blob_id': None}
    payload = {'lab_id': LAB, 'element': 'Pb', 'run_name': raw.name, 'files': [file, file],
               'content_key': acquisition_content_key([{'kind': 'raw', 'sha256': bundle['sha256']}] * 2)}
    assert len(client.create_acquisition(payload, identity='duplicate-files')['files']) == 2
    for digest, count in ((bundle['sha256'], 1), (sha256(b'synthetic member'), 2)):
        with pytest.raises(DatabaseError) as error:
            client.create_acquisition({**payload, 'content_key': acquisition_content_key([{'kind': 'raw', 'sha256': digest}] * count)},
                                      identity=f'{digest}-{count}')
        assert error.value.code == 'sha256_mismatch'
    assert not client.acquisitions(lab_id=LAB, sha256=sha256(b'synthetic member'))
    assert len(client.acquisitions(lab_id=LAB, sha256=bundle['sha256'])) == 1


def test_unlinked_reattachment_indexed_filters_and_legacy_records(connection, tmp_path):
    client, server = connection
    row = scan_folders([outputs(tmp_path, uranium=False)])[0]
    row.confirmed = True
    first = attach_runs(client, LAB, [row])[0]
    assert first['content_key'] == acquisition_content_key(row.files)
    # A previous-release record has no key; selectors still reuse its full digest multiset.
    server.acquisitions[first['id']]['content_key'] = None
    for _ in range(1000):
        unrelated = server.record({'fraction_id': None, 'element': 'U', 'files': []})
        server.acquisitions[unrelated['id']] = unrelated
    server.requests.clear()
    assert attach_runs(client, LAB, [row])[0]['id'] == first['id']
    queries = requests(server, 'acquisitions', 'GET')
    assert len(queries) == 1
    assert queries[0][2] == {'lab_id': LAB, 'unlinked': 'true', 'element': 'Pb', 'sha256': row.files[0]['sha256'], 'limit': '500'}
    assert not requests(server, 'acquisitions', 'POST')


def test_confirmed_link_after_replay_uses_expected_value_and_never_relinks_other_fraction(connection, tmp_path):
    client, server = connection
    row = scan_folders([outputs(tmp_path, uranium=False)])[0]
    row.confirmed = True
    original = attach_runs(client, LAB, [row])[0]
    row.fraction_id = FRACTION
    linked = attach_runs(client, LAB, [row])[0]
    assert linked['id'] == original['id'] and linked['fraction_id'] == FRACTION
    link = requests(server, f"acquisitions/{linked['id']}/link", 'POST')
    assert json.loads(link[0][4])['expected_fraction_id'] is None
    server.acquisitions[linked['id']]['fraction_id'] = str(UUID(int=900))
    with pytest.raises(DatabaseError) as error:
        attach_runs(client, LAB, [row])
    assert error.value.code == 'current_conflict' and len(server.acquisitions) == 1
    assert len(requests(server, f"acquisitions/{linked['id']}/link", 'POST')) == 1


def seed_revisions(server, kind='ratio', sizes=(1000, 1000, 1000)):
    records = server.ratios if kind == 'ratio' else server.dates
    ids = []
    for size in sizes:
        record = server.record({'canonical_row': canonical_json({'synthetic': 'x' * size}),
                                'evidence': [], 'created_by_name': 'Synthetic author',
                                'is_current': False, 'ever_approved': True})
        records[record['id']] = record
        ids.append(record['id'])
    return ids


@pytest.mark.parametrize('kind', ['ratio', 'date'])
def test_bulk_details_partial_missing_hidden_oversized_and_order(connection, kind):
    client, server = connection
    server.bulk_max_bytes = 100000  # Smaller fake budget exercises the same 16 MiB rules cheaply.
    ids = seed_revisions(server, kind, (1000, 10000, 1000, 1000, 1000))
    missing, hidden = str(UUID(int=999)), seed_revisions(server, kind, (10,))[0]
    (server.ratios if kind == 'ratio' else server.dates)[hidden]['hidden'] = True
    details = client.revision_details(kind, [*ids, missing, hidden, ids[0]])
    assert [r['id'] for r in details] == ids
    calls = requests(server, kind + '-revisions/details', 'POST')
    assert len(calls) == 2
    assert json.loads(calls[1][4])['ids'] == ids[3:]
    individual = [r for r in server.requests if r[0] == 'GET' and f'/{kind}-revisions/' in r[1]]
    assert len(individual) == 1 and individual[0][1].endswith('/' + ids[1])
    assert details[0]['created_by_name'] == 'Synthetic author' and details[0]['ever_approved']
    assert all('Idempotency-Key' not in r[3] for r in calls)


def test_bulk_details_413_partitions_defensive_split_single_get_and_missing_only(connection):
    client, server = connection
    server.bulk_max_bytes = 100000
    oversized = seed_revisions(server, sizes=(10000,))[0]
    assert client.revision_details('ratio', [oversized])[0]['id'] == oversized
    assert 413 in server.responses
    ids = seed_revisions(server, sizes=(10,) * 5)
    server.bulk_defensive_limit = 2
    server.requests.clear()
    assert [r['id'] for r in client.revision_details('ratio', ids)] == ids
    assert len(requests(server, 'ratio-revisions/details')) == 5
    server.bulk_defensive_limit = 0
    assert client.revision_details('ratio', ids[:1])[0]['id'] == ids[0]
    assert requests(server, 'ratio-revisions/' + ids[0], 'GET')
    server.offline = True
    assert client.revision_details('ratio', [oversized])[0]['id'] == oversized
    assert [r['id'] for r in client.revision_details('ratio', ids)] == ids
    server.offline = False
    server.bulk_defensive_limit = None
    assert client.revision_details('ratio', [str(UUID(int=999))]) == []


def test_bulk_details_200_limit_etag_body_live_flags_and_offline(connection):
    client, server = connection
    ids = seed_revisions(server, sizes=(1,) * 401)
    assert len(client.revision_details('ratio', ids + ids[:1])) == 401
    calls = requests(server, 'ratio-revisions/details')
    assert [len(json.loads(r[4])['ids']) for r in calls] == [200, 200, 1]
    details = client.revision_details('ratio', ids[:2])
    assert client.revision_details('ratio', ids[:2]) == details and server.responses[-1] == 304
    server.ratios[ids[0]]['is_current'] = True
    assert client.revision_details('ratio', ids[:2])[0]['is_current'] and server.responses[-1] == 200
    client.revision_details('ratio', ids[2:4])
    assert 'If-None-Match' not in requests(server, 'ratio-revisions/details')[-1][3]
    server.offline = True
    assert client.revision_details('ratio', ids[:2])[0]['is_current']


def test_readonly_posts_ignore_idempotency_header(connection):
    client, server = connection
    for name in ('first Pb.xls', 'second U.xls'):
        client._reduction('POST', 'suggest-links', payload={'lab_id': LAB, 'names': [name]},
                          headers={'Idempotency-Key': 'same-read-key'})
    assert not server.idempotency


def test_bulk_parent_detail_populates_offline_single_parent_comparison(connection, tmp_path):
    from rawtims.upbdb_publish import attach_and_publish
    client, server = connection
    published = attach_and_publish(client, [outputs(tmp_path, uranium=False)], lab_id=LAB,
                                   author_id=AUTHOR, confirm_unique=True)
    revision_id = published['revisions'][0]['id']
    detail = client.revision_details('ratio', [revision_id])[0]
    server.requests.clear()
    expected = read_parent(client, revision_id, detail=detail)
    assert not requests(server, 'ratio-revisions/' + revision_id, 'GET')
    server.offline = True
    assert read_parent(client, revision_id) == expected


def test_headless_multiple_parents_use_bulk_details(connection, monkeypatch):
    import rawtims.upbdb_publish as publish
    client, server = connection
    ids = seed_revisions(server, sizes=(10, 10))
    overviews = [{'fraction_id': str(UUID(int=700 + i)), 'current_ratio': {'id': revision_id},
                  'runs': [{'element': 'Pb', 'files': [{'id': str(UUID(int=800 + i)), 'kind': 'xls'}]}]}
                 for i, revision_id in enumerate(ids)]
    from rawtims.upbdb_workflow import AttachRun
    rows = [AttachRun('synthetic', 'Pb', fraction_id=o['fraction_id'], confirmed=True) for o in overviews]
    monkeypatch.setattr(publish, 'scan_folders', lambda folders: rows)
    monkeypatch.setattr(publish, 'suggest_runs', lambda *args: rows)
    monkeypatch.setattr(publish, 'attach_runs', lambda *args: [])
    monkeypatch.setattr(client, 'overview', lambda **kw: overviews)
    opened = []

    def load(client, overview, choices, *, trip_selections, parent_detail):
        opened.append(parent_detail)
        return object(), {}

    monkeypatch.setattr(publish, 'load_fraction', load)
    monkeypatch.setattr(publish, 'SessionState', lambda **kw: object())
    monkeypatch.setattr(publish, 'prepare_database_publication', lambda *args, **kw: {})
    monkeypatch.setattr(client, 'publication_links', lambda rows: {o['fraction_id']: object() for o in rows})
    monkeypatch.setattr(publish, 'queue_publication', lambda *args, **kw: 'key')
    monkeypatch.setattr(publish, 'send_publication', lambda *args: {})
    publish.attach_and_publish(client, [], lab_id=LAB, author_id=AUTHOR)
    assert [record['id'] for record in opened] == ids
    assert len(requests(server, 'ratio-revisions/details')) == 1
    assert not [r for r in server.requests if r[0] == 'GET' and '/ratio-revisions/' in r[1]]
