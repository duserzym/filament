"""Contract integration with invented workbooks and an in-process strict server."""
import json
from pathlib import Path
from uuid import UUID

import pytest
from upbdb_fake import AUTHOR, BATCH, FRACTION, LAB, FakeServer

from rawtims.fractions import fraction_row
from rawtims.session import SessionState, load_session, save_session
from rawtims.upbdb import Client, ConnectionFailed, DatabaseError
from rawtims.upbdb_publish import attach_and_publish
from rawtims.upbdb_transfer import (
    canonical_json,
    file_digest,
    parse_canonical,
    parse_deep_link,
    raw_manifest,
    sha256,
)
from rawtims.upbdb_workflow import (
    attach_runs,
    flush_outbox,
    load_fraction,
    prepare_publication,
    publication_changes,
    queue_publication,
    scan_folders,
    send_publication,
    suggest_runs,
)
from scripts.make_raw_fixture import synthetic_raw, write_synthetic_workbook
from scripts.make_synthetic_fixtures import pb_202_workbook, u_oxide_workbook, write_xls


class Tokens:
    def get(self, _server):
        return 'synthetic'
    def delete(self, _server):
        pass


@pytest.fixture
def connection(tmp_path):
    server = FakeServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    client.use_token()
    return client, server


def outputs(root, *, uranium=True):
    folder = root / 'selected'
    folder.mkdir()
    write_xls(folder / 'B0001_F01_SYNTHETIC z1 Pb-90000.xls', pb_202_workbook())
    if uranium:
        write_xls(folder / 'B0001_F02_SYNTHETIC z1 U-90001.xls', u_oxide_workbook())
    return folder


def test_conformance_and_rejections():
    vector = {'a': -0.0, 'b': 1.0, 'c': 1e-7, 'd': 1e20, 'é': 0.12345678901234566}
    expected = '{"a":-0.0,"b":1.0,"c":1e-07,"d":1e+20,"é":0.12345678901234566}'
    assert canonical_json(vector) == expected
    assert parse_canonical(expected) == vector
    for text in ('{"a":1,"a":2}', '{"x":NaN}', '{"b": 1}', '[]', '{"x":"\\ud800"}'):
        with pytest.raises((ValueError, UnicodeError, TypeError)):
            parse_canonical(text)


def test_upload_resume_retry_dedupe_zero_and_chunk_limit(connection):
    client, server = connection
    data = b'synthetic' * (1024 * 1024)
    server.drop_chunk = True
    blob = client.upload_blob(data, LAB)
    assert server.blobs[blob]['bytes'] == data
    assert len(server.blobs) == 1
    assert client.upload_blob(data, LAB) == blob
    assert client.upload_blob(b'', LAB) in server.blobs
    chunks = [r for r in server.requests if r[0] == 'PUT']
    assert max(len(r[4]) for r in chunks) <= 8 * 1024 * 1024
    assert len(server.uploads) == 2


def test_smaller_chunks_and_restart_resume(connection, tmp_path):
    client, server = connection
    server.max_chunk = 2 * 1024 * 1024
    blob = client.upload_blob(b'x' * (5 * 1024 * 1024), LAB)
    assert len(server.blobs[blob]['bytes']) == 5 * 1024 * 1024
    restarted = Client(client.server, cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    assert restarted.upload_blob(b'x' * (5 * 1024 * 1024), LAB) == blob
    assert len(server.uploads) == 1


def test_manifest_synthetic_raw_and_symlink_rejection(tmp_path):
    raw, params = synthetic_raw(tmp_path)
    write_synthetic_workbook(raw, params)
    text, paths = raw_manifest(raw)
    manifest = parse_canonical(text)
    assert manifest['format'] == 'tims-raw-bundle/1'
    assert [f['path'] for f in manifest['files']] == sorted(paths)
    (raw / 'escape').symlink_to(tmp_path)
    with pytest.raises(ValueError, match='symbolic'):
        raw_manifest(raw)


def test_scan_empty_aborted_and_loose_files(tmp_path):
    folder = outputs(tmp_path, uranium=False)
    for name, cycle in [('no-functions', {(0, 1): 'Function:', (1, 0): 'Cycle', (1, 1): 'Time (s)'}),
                        ('no-cycles', {(0, 1): 'Function:', (0, 2): '206/205 D', (1, 0): 'Cycle', (1, 1): 'Time (s)'})]:
        write_xls(folder / (name + ' Pb.xls'), [('CYCLE', {(0, 0): 'CYCLE Data', **cycle}), ('CTRL', {(0, 0): 'SYNTHETIC'})])
    rows = scan_folders([folder])
    assert len(rows) == 3
    assert sum(r.state == 'aborted-or-empty' for r in rows) == 2
    assert not any(r.confirmed for r in rows)


def test_attach_requires_confirmation_and_deduplicates(connection, tmp_path):
    client, server = connection
    rows = suggest_runs(client, LAB, scan_folders([outputs(tmp_path)]))
    assert attach_runs(client, LAB, rows) == []
    assert not server.acquisitions
    for row in rows:
        row.confirmed, row.fraction_id = True, FRACTION
    first = attach_runs(client, LAB, rows)
    assert len(first) == 2
    again = attach_runs(client, LAB, rows)
    assert [a['id'] for a in first] == [a['id'] for a in again]
    assert len(server.acquisitions) == 2


def test_lost_acquisition_reply_recovers_idempotently(connection, tmp_path):
    client, server = connection
    rows = suggest_runs(client, LAB, scan_folders([outputs(tmp_path, uranium=False)]))
    rows[0].confirmed, rows[0].fraction_id = True, FRACTION
    server.drop_acquisition = True
    assert attach_runs(client, LAB, rows)[0].get('queued')
    flush_outbox(client)
    assert len(server.acquisitions) == 1


def setup_fraction(client, folder):
    rows = suggest_runs(client, LAB, scan_folders([folder]))
    for row in rows:
        row.confirmed, row.fraction_id = True, FRACTION
    attach_runs(client, LAB, rows)
    overview = client.overview(fraction_ids=[FRACTION])[0]
    choices = {a['element']: next(f['id'] for f in a['files'] if f['kind'] == 'xls') for a in overview['runs']}
    return load_fraction(client, overview, choices)


def test_publish_full_precision_idempotency_conflict_and_stale(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    state = SessionState(fractions=[fraction], presentation={'upbdb_reduction': {FRACTION: context}})
    from rawtims.fractions import Fraction
    state.fractions.append(Fraction('other synthetic fraction'))
    spec = prepare_publication(fraction, context, state, author_id=AUTHOR)
    assert len(spec['session']['fractions']) == 1
    assert spec['session']['fractions'][0]['fraction_id'] == fraction.fraction_id
    # Ordinary engine output is unchanged, including every ratio and uncertainty.
    from datetime import UTC, datetime
    expected = fraction_row(fraction, datetime.now(UTC)).values
    row = parse_canonical(spec['canonical_row'])
    for key, value in expected.items():
        if key != 'Exported At':
            assert row[key] == value
    assert row['Fraction UID'] == FRACTION
    draft_key = queue_publication(client, spec)
    draft = send_publication(client, draft_key)
    assert server.current is None
    assert send_publication(client, draft_key)['id'] == draft['id']
    key = queue_publication(client, spec, make_current=True)
    server.date = {'id': str(UUID(int=90))}
    revision = send_publication(client, key)
    assert server.current == revision['id'] and len(server.ratios) == 1
    assert client.overview(fraction_ids=[FRACTION])[0]['date_stale']
    # A changed mask/ratio creates a new immutable draft, using the opened parent and expected pointer.
    fraction.pb.toggle_cycles([1], include=False)
    changed = prepare_publication(fraction, context, state, author_id=AUTHOR)
    changed_key = queue_publication(client, changed, make_current=True)
    with pytest.raises(DatabaseError, match='Current revision changed') as error:
        send_publication(client, changed_key)
    assert error.value.code == 'current_conflict'
    assert len(server.ratios) == 2
    assert client.reduction_journal().get(changed_key)['state'] == 'conflict'
    assert publication_changes(changed, row)['ratios']
    path = tmp_path / 'saved.rawtims'
    save_session(state, path)
    restored, problems = load_session(path)
    assert not problems
    assert restored.presentation['upbdb_reduction'][FRACTION] == context


def test_offline_outbox_pinned_content_and_pb_only(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path, uranium=False))
    spec = prepare_publication(fraction, context, SessionState(fractions=[fraction]), author_id=AUTHOR)
    assert any('Pb-only' in w for w in spec['warnings'])
    server.offline = True
    key = queue_publication(client, spec)
    assert send_publication(client, key)['queued'] == key
    server.offline = False
    flush_outbox(client)
    assert len(server.ratios) == 1
    assert client.reduction_journal().get(key)['state'] == 'sent'


def test_cache_integrity_and_account_scoping(connection):
    client, server = connection
    blob_id = client.upload_blob(b'synthetic evidence', LAB)
    blob = server.blobs[blob_id]
    metadata = {**blob, 'blob_id': blob_id}
    path = client.download_blob(metadata)
    assert file_digest(path) == (blob['sha256'], blob['size_bytes'])
    path.write_bytes(b'changed')
    server.corrupt_download = True
    with pytest.raises(DatabaseError, match='verification failed'):
        client.download_blob(metadata)
    server.corrupt_download = False
    assert client.download_blob(metadata).read_bytes() == b'synthetic evidence'
    client.offline_only = True
    assert client.download_blob(metadata).read_bytes() == b'synthetic evidence'
    client.account = {'id': str(UUID(int=800)), 'username': 'other synthetic'}
    with pytest.raises(ConnectionFailed):
        client.download_blob(metadata)


def test_pagination_and_deep_links(connection, tmp_path):
    client, server = connection
    attach_and_publish(client, [outputs(tmp_path)], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, dry_run=False)
    server.page_size = 1
    assert len(client.acquisitions(lab_id=LAB)) == 2
    assert parse_deep_link('filament://fraction/' + FRACTION) == ('fraction', FRACTION)
    assert parse_deep_link('filament://batch/' + BATCH) == ('batch', BATCH)
    for bad in ('filament://fraction/' + FRACTION + '?server=evil', 'https://fraction/' + FRACTION,
                'filament://evil/batch/' + BATCH, 'filament://fraction/not-a-uuid'):
        with pytest.raises(ValueError):
            parse_deep_link(bad)


def test_headless_dry_run_reruns_and_publication(connection, tmp_path):
    client, server = connection
    folder = outputs(tmp_path, uranium=False)
    result = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, dry_run=True)
    assert result['dry_run'] and len(result['attach']) == 1
    assert not server.blobs and not server.acquisitions and not server.ratios
    result = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True)
    assert len(result['revisions']) == 1
    original = next(folder.glob('*.xls'))
    copy = folder / 'B0001_F01_SYNTHETIC z1 Pb_2-90002.xls'
    sheets = pb_202_workbook()
    # A genuinely different workbook is a rerun; an identical copy dedupes.
    sheets[1][1][99, 0] = 'SYNTHETIC rerun'
    write_xls(copy, sheets)
    undecided = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True)
    assert 'reruns need' in undecided['undecided'][0]['issues'][0]
    result = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True,
                                selections={FRACTION: {'Pb': original.name}})
    assert len(result['revisions']) == 1


def test_raw_folder_roundtrip_preserves_normal_reduction_path(connection, tmp_path):
    from rawtims.readers.ionvantage_raw import raw_folder
    client, _server = connection
    raw, params = synthetic_raw(tmp_path, cycles=5)
    write_synthetic_workbook(raw, params)
    fraction, context = setup_fraction(client, raw)
    assert raw_folder(Path(fraction.pb.run.raw.path)).is_dir()
    assert len(context['evidence']) == 2
    assert context['selections']['Pb']['raw_sources']
    from rawtims.reprocess import reprocess
    fraction.pb.run = reprocess(fraction.pb.run, params)
    spec = prepare_publication(fraction, context, SessionState(fractions=[fraction]), author_id=AUTHOR)
    assert any(e['role'] == 'Pb' for e in spec['evidence'])


def test_offline_attachment_snapshots_survive_moved_originals(connection, tmp_path):
    import shutil
    client, server = connection
    folder = outputs(tmp_path, uranium=False)
    rows = suggest_runs(client, LAB, scan_folders([folder]))
    rows[0].confirmed, rows[0].fraction_id = True, FRACTION
    server.offline = True
    assert attach_runs(client, LAB, rows)[0]['queued']
    shutil.rmtree(folder)
    server.offline = False
    flush_outbox(client)
    assert len(server.acquisitions) == 1


def test_bind_existing_session_requires_exact_chosen_evidence(connection, tmp_path):
    from rawtims.upbdb_workflow import bind_session_evidence
    client, _server = connection
    fraction, original = setup_fraction(client, outputs(tmp_path))
    overview = client.overview(fraction_ids=[FRACTION])[0]
    choices = {e: s['workbook_file_id'] for e, s in original['selections'].items()}
    context = bind_session_evidence(client, overview, fraction, choices)
    assert context['fraction_id'] == FRACTION
    choices['Pb'] = choices['U']
    with pytest.raises(ValueError, match='byte-identical'):
        bind_session_evidence(client, overview, fraction, choices)


def test_attached_tripoli_strict_replay_headless(connection, tmp_path):
    import struct

    import numpy as np
    from test_trip_reader import cls, i, s, stream, string

    from rawtims.readers import open_run
    client, server = connection
    folder = outputs(tmp_path, uranium=False)
    workbook = next(folder.glob('*.xls'))
    run = open_run(workbook)
    objects = []
    for j, key in enumerate(run.keys):
        oid = 10 + j * 4
        values = run.column(key).copy()
        if j == 0:
            values[1] = -values[1]
        array = b'\x0f' + i(oid + 2) + i(len(values)) + b'\x06' + struct.pack('<' + 'd' * len(values), *values)
        objects.append(cls(oid, 'Tripoli.RawRatio', ['Name', 'Ratios', 'CyclesPerBlock', 'AllMean'],
            [1, 2, 0, 0], b'\x08\x06', string(oid + 1, key) + array + i(16) + struct.pack('<d', float(np.mean(values)))))
    array = b'\x10' + i(2) + i(len(objects)) + b''.join(objects)
    source = cls(5000, 'System.IO.FileInfo', ['FullPath'], [1], values=string(5001, 'C:\\' + workbook.name))
    root = cls(1, 'Tripoli.TripoliWorkProduct',
        ['ArrayList+_items', 'ArrayList+_size', '_r18O_16O', '_ChauvenetsThreshold', '_SourceFileInfo'],
        [2, 0, 0, 0, 2], b'\x08\x05\x06', array + i(len(objects)) + s('0.00206') + struct.pack('<d', 0.5) + source)
    (folder / 'SYNTHETIC_z1_Pb.trip').write_bytes(stream(root))
    with pytest.raises(ValueError, match='Legacy per-ratio masks'):
        attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True)
    result = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, allow_legacy=True)
    assert len(result['revisions']) == 1
    revision = result['revisions'][0]
    assert any('FROZEN ARCHIVE' in w for w in revision['warnings'])
    session = json.loads(server.blobs[revision['session_blob_id']]['bytes'])
    assert session['runs'][0]['history']
    assert len(revision['evidence']) == 2
    repeated = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, allow_legacy=True)
    assert repeated['revisions'][0]['unchanged'] and repeated['revisions'][0]['id'] == revision['id']
    assert len(server.ratios) == 1


def test_upload_expiry_and_resume_after_process_restart(connection, tmp_path):
    client, server = connection
    data = b'synthetic recovery' * (1024 * 1024)
    server.drop_chunk = True
    with pytest.raises(ConnectionFailed):
        client.upload_blob(data, LAB, retries=0)
    first = next(iter(server.uploads.values()))
    assert first['received_bytes'] == 8 * 1024 * 1024
    restarted = Client(client.server, cache_dir=tmp_path / 'cache', transport=server, token_store=Tokens())
    blob = restarted.upload_blob(data, LAB)
    assert server.blobs[blob]['bytes'] == data
    assert len(server.uploads) == 1
    expired = server.record({'sha256': sha256(b'expired'), 'size_bytes': 7, 'received_bytes': 0,
                             'blob_id': None, 'bytes': b'', 'state': 'expired'})
    server.uploads[expired['id']] = expired
    restarted.reduction_journal().put('upload:' + LAB + ':' + sha256(b'expired'),
                                      {k: v for k, v in expired.items() if k != 'bytes'})
    new_blob = restarted.upload_blob(b'expired', LAB)
    assert server.blobs[new_blob]['bytes'] == b'expired'
    assert len(server.uploads) == 3


def test_overview_batches_and_explicit_link_state_checks(connection, tmp_path):
    client, server = connection
    ids = [str(UUID(int=i)) for i in range(500, 1000)] + [FRACTION]
    assert len(client.overview(fraction_ids=ids)) == 1
    gets = [r for r in server.requests if r[1].endswith('/fractions')]
    assert len(gets) == 2 and max(len(r[2]['fraction_ids'].split(',')) for r in gets) <= 500
    folder = outputs(tmp_path, uranium=False)
    rows = suggest_runs(client, LAB, scan_folders([folder]))
    rows[0].confirmed = True
    acquisition = attach_runs(client, LAB, rows)[0]
    linked = client.link_acquisition(acquisition['id'], FRACTION, expected_fraction_id=None, note='Synthetic explicit choice')
    assert linked['fraction_id'] == FRACTION
    with pytest.raises(DatabaseError) as error:
        client.link_acquisition(acquisition['id'], None, expected_fraction_id=None, note='Synthetic conflict')
    assert error.value.code == 'current_conflict'
    updated = client.set_acquisition_state(acquisition['id'], 'superseded', expected_state='usable', note='Synthetic rerun')
    assert updated['state'] == 'superseded'


def test_opened_parent_comparison_is_available_offline(connection, tmp_path):
    from rawtims.upbdb_workflow import read_parent
    client, _server = connection
    folder = outputs(tmp_path, uranium=False)
    result = attach_and_publish(client, [folder], lab_id=LAB, author_id=AUTHOR, confirm_unique=True, make_current=True)
    revision = result['revisions'][0]
    overview = client.overview(fraction_ids=[FRACTION])[0]
    acquisition = overview['runs'][0]
    workbook = next(f for f in acquisition['files'] if f['kind'] == 'xls')
    _fraction, context = load_fraction(client, overview, {'Pb': workbook['id']})
    assert context['parent_id'] == revision['id']
    client.offline_only = True
    row, parameters, session = read_parent(client, context['parent_id'])
    assert row['Fraction UID'] == FRACTION and parameters and session['runs']


def test_headless_module_has_no_qt_dependency_and_cli_help():
    import subprocess
    import sys
    result = subprocess.run([sys.executable, '-c',
        "import sys; import rawtims.upbdb_publish; assert not any(n.startswith('PySide6') for n in sys.modules)"],
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    result = subprocess.run([sys.executable, '-m', 'rawtims.upbdb_publish', '--help'], capture_output=True, text=True, check=False)
    assert result.returncode == 0 and '--dry-run' in result.stdout and '--trip-selection' in result.stdout
