"""Synthetic auth/weight/project-choice checks; never starts a browser or server."""
import json
import re
import struct
from urllib.parse import parse_qs, urlencode, urlsplit

import numpy as np
import pytest
from test_upbdb import MemoryTokens
from test_upbdb_reduction import outputs, setup_fraction
from upbdb_fake import AUTHOR, FRACTION, LAB, FakeServer

from rawtims.session import SessionState
from rawtims.upbdb import Client, DatabaseError, Response, TokenStore, sample_weight
from rawtims.upbdb_auth import BrowserSignIn, ProcessTokenStore
from rawtims.upbdb_publish import attach_and_publish, main
from rawtims.upbdb_transfer import parse_canonical
from rawtims.upbdb_workflow import (
    prepare_database_publication,
    queue_publication,
    scan_folders,
    send_publication,
)


@pytest.fixture
def connection(tmp_path):
    server, tokens = FakeServer(), MemoryTokens()
    tokens.set('https://synthetic.invalid', 'synthetic')
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=tokens)
    client.use_token()
    return client, server


def test_studio_flow_state_bound_to_server_and_one_use():
    pending = BrowserSignIn('https://synthetic.invalid/v1/')
    url = urlsplit(pending.url())
    assert url.path == '/app/'
    query = parse_qs(url.fragment.split('?', 1)[1])
    assert query == {'app': ['filament'], 'callback': ['filament://auth/callback'], 'state': [pending.state]}
    assert re.fullmatch(r'[A-Za-z0-9_-]{16,128}', pending.state)
    callback = 'filament://auth/callback?' + urlencode({'code': 'synthetic-once', 'state': pending.state})
    assert pending.consume(callback) == 'synthetic-once'
    assert not pending.state
    with pytest.raises(ValueError):
        pending.consume(callback)
    assert pending.server == 'https://synthetic.invalid'


@pytest.mark.parametrize('change', [
    '&server=https://elsewhere.invalid', '&code=duplicate', '&error=cancelled',
    'wrong-path', 'wrong-state', 'unicode-state', 'missing-state', 'missing-code', '#fragment',
])
def test_invalid_callback_ends_attempt_without_echoing_or_exchanging(change):
    pending = BrowserSignIn('https://synthetic.invalid')
    callback = 'filament://auth/callback?' + urlencode({'code': 'synthetic-secret', 'state': pending.state})
    callback = {
        'wrong-path': callback.replace('callback?', 'wrong?'),
        'wrong-state': callback.replace(pending.state, 'wrong-state'),
        'unicode-state': callback.replace(pending.state, '%C3%A9'),
        'missing-state': 'filament://auth/callback?code=synthetic-secret',
        'missing-code': 'filament://auth/callback?state=' + pending.state,
    }.get(change, callback + change)
    with pytest.raises(ValueError, match='not the one') as error:
        pending.consume(callback)
    assert 'synthetic-secret' not in str(error.value) and not pending.state


@pytest.mark.parametrize(('outcome', 'message'), [
    ('cancelled', 'cancelled in the browser'), ('expired', 'expired'),
    ('orcid_required', 'Create your account with ORCID'), ('no_account', 'No UPbDB account'),
    ('registration_closed', 'registration is closed'), ('provider-secret-token', 'could not be completed'),
])
def test_browser_error_outcomes_are_plain_one_use_and_state_checked(outcome, message):
    pending = BrowserSignIn('https://synthetic.invalid')
    callback = 'filament://auth/callback?' + urlencode({'error': outcome, 'state': pending.state})
    with pytest.raises(ValueError, match=message) as error:
        pending.consume(callback)
    assert 'provider-secret-token' not in str(error.value) and not pending.state
    with pytest.raises(ValueError, match='not the one'):
        pending.consume(callback)
    pending = BrowserSignIn('https://synthetic.invalid')
    with pytest.raises(ValueError, match='not the one'):
        pending.consume('filament://auth/callback?' + urlencode({'error': outcome, 'state': 'wrong'}))


@pytest.mark.parametrize('used', [False, True])
def test_expired_or_used_code_preserves_saved_sign_in_and_can_retry(connection, used):
    client, server = connection
    if used:
        client.exchange_code('synthetic-once')
    with pytest.raises(DatabaseError, match='expired or has already been used') as error:
        client.exchange_code('synthetic-once' if used else 'synthetic-expired')
    assert error.value.status == 401 and not error.value.metadata
    assert client.tokens.get(client.server) == 'synthetic' and client.account['id'] == AUTHOR
    server.sign_in_codes.add('synthetic-retry')
    client.exchange_code('synthetic-retry')
    assert client.account['id'] == AUTHOR
    exchanges = [r for r in server.requests if r[1] == '/v1/auth/exchange']
    assert all(r[0] == 'POST' and 'Authorization' not in r[3] for r in exchanges)


def test_missing_exchange_code_does_not_send_request(connection):
    client, server = connection
    before = len(server.requests)
    with pytest.raises(DatabaseError, match='has no code'):
        client.exchange_code('')
    assert len(server.requests) == before


def test_browser_exchange_keychain_own_service_and_logout(tmp_path, monkeypatch):
    class Keyring:
        def __init__(self):
            self.values, self.calls = {}, []
        def get_password(self, service, server):
            self.calls.append(('get', service, server))
            return self.values.get((service, server))
        def set_password(self, service, server, value):
            self.calls.append(('set', service, server))
            self.values[service, server] = value
        def delete_password(self, service, server):
            self.calls.append(('delete', service, server))
            self.values.pop((service, server), None)
    keyring, server = Keyring(), FakeServer()
    monkeypatch.setattr('rawtims.upbdb.importlib.import_module', lambda name: keyring)
    client = Client('https://synthetic.invalid', cache_dir=tmp_path, transport=server, token_store=TokenStore())
    client.exchange_code('synthetic-once')
    assert client.account['id'] == AUTHOR
    assert ('filament', client.server) in keyring.values
    assert all(service == 'filament' for _, service, _ in keyring.calls)
    for path in tmp_path.rglob('*'):
        if path.is_file():
            assert b'synthetic-once' not in path.read_bytes()
            assert b'"token"' not in path.read_bytes()
    client.logout()
    assert not client.account and not keyring.values
    assert any(r[1] == '/v1/auth/logout' for r in server.requests)


def test_auth_errors_do_not_echo_credentials(connection):
    client, _ = connection
    client.transport = lambda *args: Response(422, {}, {'detail': 'synthetic-secret-code', 'token': 'synthetic-secret-token'})
    with pytest.raises(DatabaseError) as error:
        client.exchange_code('synthetic-secret-code')
    assert 'synthetic-secret' not in str(error.value) and not error.value.metadata


def test_cli_environment_token_is_process_only_and_precedes_keychain(tmp_path, monkeypatch, capsys):
    import rawtims.upbdb_publish as publish
    server = FakeServer()
    server.accounts['automation-secret'] = (AUTHOR, 'synthetic')
    factory = publish.Client
    seen = []
    def client(server_url, **kw):
        seen.append(kw.get('token_store'))
        return factory(server_url, cache_dir=tmp_path / 'cache', transport=server, **kw)
    monkeypatch.setattr(publish, 'Client', client)
    monkeypatch.setattr(publish, 'saved_server', lambda: 'https://synthetic.invalid')
    monkeypatch.setenv('UPBDB_TOKEN', 'automation-secret')
    folder = outputs(tmp_path)
    assert main([str(folder), '--lab-id', LAB, '--dry-run']) == 0
    assert isinstance(seen[0], ProcessTokenStore)
    assert server.requests[0][3]['Authorization'] == 'Bearer automation-secret'
    assert 'automation-secret' not in capsys.readouterr().out
    assert all(b'automation-secret' not in p.read_bytes() for p in (tmp_path / 'cache').rglob('*') if p.is_file())


def test_cli_saved_connection_uses_keychain_without_environment(tmp_path, monkeypatch, capsys):
    import rawtims.upbdb_publish as publish
    server, tokens = FakeServer(), MemoryTokens()
    tokens.set('https://synthetic.invalid', 'synthetic')
    monkeypatch.setattr('rawtims.upbdb.TOKENS', tokens)
    monkeypatch.delenv('UPBDB_TOKEN', raising=False)
    monkeypatch.setattr(publish, 'app_data_dir', lambda: tmp_path)
    connection_file = tmp_path / 'database' / 'connection.json'
    connection_file.parent.mkdir()
    connection_file.write_text(json.dumps({'server': 'https://synthetic.invalid'}))
    factory = publish.Client
    monkeypatch.setattr(publish, 'Client', lambda address, **kw: factory(address, cache_dir=tmp_path / 'cache', transport=server, **kw))
    assert main([str(outputs(tmp_path)), '--lab-id', LAB, '--dry-run']) == 0
    assert server.requests[0][3]['Authorization'] == 'Bearer synthetic'
    assert '"token"' not in capsys.readouterr().out


def test_sign_out_still_forgets_local_token_when_server_is_unreachable(connection):
    client, server = connection
    server.offline = True
    client.logout()
    assert not client.account and client.tokens.get(client.server) is None


def test_sign_out_attempts_revocation_even_from_offline_cache(connection):
    client, server = connection
    client.offline_only = True
    client.logout()
    assert any(r[1] == '/v1/auth/logout' for r in server.requests)
    assert client.offline_only and not client.account and client.tokens.get(client.server) is None


@pytest.mark.parametrize('value', ['0', '-0.1', 'NaN', 'Infinity', '', 0.01])
def test_invalid_database_sample_weight_is_refused(value):
    with pytest.raises(DatabaseError, match='positive decimal'):
        sample_weight(value)


def test_sample_weight_exact_pin_estimated_missing_and_changes(connection, tmp_path):
    client, server = connection
    fraction, context = setup_fraction(client, outputs(tmp_path))
    fraction.sample_weight_mg = 99  # Publication must use the database, including null.
    state = SessionState(fractions=[fraction])
    spec = prepare_database_publication(client, fraction, context, state, author_id=AUTHOR)
    exact = server.fraction_contexts[FRACTION]['sample_weight_mg']
    assert parse_canonical(spec['canonical_row'])['Sample Weight (mg)'] == exact
    link = spec['session']['fractions'][0]['database_link']
    assert link['sample_weight_mg'] == exact and link['sample_weight_estimated'] is True
    first = send_publication(client, queue_publication(client, spec))
    second = prepare_database_publication(client, fraction, context, state, author_id=AUTHOR)
    assert second['comparison']['existing_revision']['id'] == first['id']
    server.fraction_contexts[FRACTION]['sample_weight_mg'] = '0.02'
    changed = prepare_database_publication(client, fraction, context, state, author_id=AUTHOR)
    assert parse_canonical(changed['canonical_row'])['Sample Weight (mg)'] == '0.02'
    assert changed['comparison']['existing_revision'] is None
    server.fraction_contexts[FRACTION]['sample_weight_mg'] = None
    missing = prepare_database_publication(client, fraction, context, state, author_id=AUTHOR)
    assert parse_canonical(missing['canonical_row'])['Sample Weight (mg)'] is None
    assert any('No sample weight recorded' in w for w in missing['warnings'])
    # Changing only the estimated flag also preserves a distinct pinned session.
    server.fraction_contexts[FRACTION].update(sample_weight_mg=exact, sample_weight_estimated=False)
    measured = prepare_database_publication(client, fraction, context, state, author_id=AUTHOR)
    assert measured['comparison']['existing_revision'] is None
    assert measured['session']['fractions'][0]['database_link']['sample_weight_estimated'] is False


def legacy_projects(folder):
    """Two NRBF projects naming the exact same synthetic workbook."""
    from test_trip_reader import cls, i, s, stream, string

    from rawtims.readers import open_run
    workbook = next(p for p in folder.glob('*.xls') if ' U-' in p.name)
    run = open_run(workbook)
    objects = []
    for j, key in enumerate(run.keys):
        oid = 10 + j * 4
        values = run.column(key).copy()
        array = b'\x0f' + i(oid + 2) + i(len(values)) + b'\x06' + struct.pack('<' + 'd' * len(values), *values)
        objects.append(cls(oid, 'Tripoli.RawRatio', ['Name', 'Ratios', 'CyclesPerBlock', 'AllMean'],
            [1, 2, 0, 0], b'\x08\x06', string(oid + 1, key) + array + i(16) + struct.pack('<d', float(np.mean(values)))))
    array = b'\x10' + i(2) + i(len(objects)) + b''.join(objects)
    source = cls(5000, 'System.IO.FileInfo', ['FullPath'], [1], values=string(5001, 'C:\\' + workbook.name))
    root = cls(1, 'Tripoli.TripoliWorkProduct',
        ['ArrayList+_items', 'ArrayList+_size', '_r18O_16O', '_ChauvenetsThreshold', '_SourceFileInfo'],
        [2, 0, 0, 0, 2], b'\x08\x05\x06', array + i(len(objects)) + s('0.00206') + struct.pack('<d', 0.5) + source)
    names = ['SYNTHETIC_z6_U_partial.trip', 'SYNTHETIC_z6_U_partial_MS.trip']
    for name in names:
        (folder / name).write_bytes(stream(root))
    return names


def test_multiple_trip_scan_dry_plan_and_explicit_headless_selection(connection, tmp_path):
    client, server = connection
    folder = outputs(tmp_path)
    names = legacy_projects(folder)
    row = next(r for r in scan_folders([folder]) if r.element == 'U')
    assert sorted(f['original_name'] for f in row.files if f['kind'] == 'trip') == sorted(names)
    kw = {'lab_id': LAB, 'author_id': AUTHOR, 'confirm_unique': True}
    plan = attach_and_publish(client, [folder], dry_run=True, **kw)
    choice = next(c for c in plan['publish'][0]['trip_choices'] if c['element'] == 'U')
    assert choice['choice_required'] and sorted(choice['projects']) == sorted(names)
    assert plan['publish'][0]['trip_choice_required'] and not plan['publish'][0]['trip_replay']
    assert not server.acquisitions and not server.ratios
    undecided = attach_and_publish(client, [folder], **kw)
    assert undecided['undecided'][0]['fraction_name'] == 'SYNTHETIC z1'
    assert names[0] in undecided['undecided'][0]['issues'][0]
    assert not server.ratios
    selected = {FRACTION: {'U': names[1]}}
    result = attach_and_publish(client, [folder], trip_selections=selected, **kw)
    session = json.loads(server.blobs[result['revisions'][0]['session_blob_id']]['bytes'])
    trip_id = session['upbdb_publication']['selections']['U']['trip_file_id']
    used = next(f for a in server.acquisitions.values() for f in a['files'] if f['id'] == trip_id)
    assert used['original_name'] == names[1]
    skip_plan = attach_and_publish(client, [folder], trip_selections={FRACTION: {'U': None}}, dry_run=True, **kw)
    assert not next(c for c in skip_plan['publish'][0]['trip_choices'] if c['element'] == 'U')['choice_required']
