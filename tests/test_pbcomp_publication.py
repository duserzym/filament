"""Contract B end-to-end tests extending the existing in-process upbdb double."""
import json
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from test_pbcomp_workflow import session_pair
from upbdb_fake import FRACTION, LAB, MINERAL_LETTERS, SAMPLE, FakeServer

from rawtims.upbdb import Client, ConnectionFailed, DatabaseError, Response
from rawtims.upbdb_pbcomp import (
    PbPublicationError,
    api_list,
    create_fraction,
    fraction_payload,
    prepare_publication,
    send_publication,
    suggested_fraction_name,
)
from rawtims.upbdb_transfer import canonical_json, sha256


class Tokens:
    def get(self, _):
        return 'synthetic'
    def delete(self, _):
        pass


VERSION74 = '00000000-0000-0000-0000-000000000074'


class PbServer(FakeServer):
    def __init__(self):
        super().__init__()
        from pbcomp_synthetic import spike_dict
        self.pb_ratios = {}
        self.pb_current = None
        self.pb_currents = {}
        self.pb_approvals = {}
        self.fail_revision = False
        self.drop_revision = False
        self.pb_fraction = {'id': FRACTION, 'sample': {'id': SAMPLE, 'name': 'Synthetic sample'},
                            'name': 'l3', 'mineral': 'apatite', 'material': 'leachate',
                            'leach_step': 'L3', 'leach_step_ordinal': 3,
                            'run_kind': 'pb_composition', 'lab_id': LAB}
        self.fraction_contexts = {FRACTION: self.pb_fraction}
        self.created_fractions = []
        self.samples = [{'id': SAMPLE, 'name': 'Synthetic sample'}]
        self.spikes = [{'id': str(UUID(int=72)), 'registry_id': 'TEST-DS74', 'name': 'Synthetic DS74',
            'spike_type': '74', 'lab_id': None, 'subfractions': [{'id': str(UUID(int=73)),
                'sub_id': 'master', 'name': 'Synthetic master', 'lab_id': None, 'versions': [{
                    'id': VERSION74, 'version': 'v1', 'status': 'current', 'source': 'manual',
                    'content_sha256': 'a'*64}]}]}, {'id': str(UUID(int=202)), 'spike_type': '202'}]
        self.versions = {VERSION74: {'id': VERSION74, 'registry_id': 'TEST-DS74', 'version': 'v1',
            'lab_id': None, 'spike_type': '74',
            'is_current': True, 'content_sha256': 'a'*64,
            'composition': {'ratios': spike_dict()['spike']['versions'][0]['ratios'], 'concentrations': {}}}}

    def detail(self, revision_id):
        row = self.pb_ratios[revision_id]
        fraction = self.fraction_contexts[row['fraction_id']]
        current = self.current_for(row['fraction_id'])
        files = {}
        for role in ('ic', 'ds'):
            run = row[role]
            acquisition = self.acquisitions[run['acquisition_id']]
            file = next(f for f in acquisition['files'] if f['id'] == run['file_id'])
            blob = self.blobs[file['blob_id']]
            files[role] = {'file_id': file['id'], 'original_name': file['original_name'],
                'blob_id': blob['id'], 'blob_sha256': blob['sha256'], 'size_bytes': blob['size_bytes']}
        parameters = self.parameters[row['parameter_set_id']]
        return {**{k: row[k] for k in ('revision_id', 'fraction_id', 'parent_revision_id', 'parameter_set_id',
                    'engine', 'engine_version', 'app_version', 'ic', 'ds', 'canonical_row', 'warnings')},
            'content_hash': row['canonical_hash'], 'is_current': revision_id == current,
            'superseded_by': current if revision_id != current else None,
            'fraction_name': fraction['name'], 'sample_id': fraction['sample']['id'],
            'sample_name': fraction['sample']['name'], 'lab_id': fraction['lab_id'],
            'created_at': '2000-01-01T00:00:00Z', 'author': 'Synthetic',
            'parameters': {k: parameters[k] for k in ('id', 'schema_name', 'schema_version', 'canonical_json', 'sha256')},
            'files': files}

    def current_for(self, fraction_id):
        return self.pb_current if fraction_id == FRACTION else self.pb_currents.get(fraction_id)

    def external_route(self, method, path, q, headers, body, data):
        if path == '/v1/samples':
            if method == 'POST':
                if data.get('id'):
                    old = next((s for s in self.samples if s['id'] == data['id']), None)
                    if old:
                        return (Response(200, {}, old) if old['name'] == data['name']
                                else self.error(409, 'id_taken'))
                if any(s['name'] == data['name'] and s.get('project_id') == data.get('project_id')
                       and (data.get('project_id') or s.get('owner_account_id', self.author) == self.author)
                       for s in self.samples):
                    return self.error(409, 'name_taken')
                if data.get('igsn') is not None and any(s.get('igsn') == data['igsn'] for s in self.samples):
                    return self.error(422, 'validation_failed')
                sample = {'id': self.new_id(), 'owner_account_id': self.author, **data}
                self.samples.append(sample)
                return Response(201, {}, sample)
            return self.paged(self.samples, q)
        if path == '/v1/fractions' and method == 'POST':
            if not data.get('sample_id') and not data.get('sources'):
                return self.error(422, 'validation_failed')
            sample = next((s for s in self.samples if s['id'] == data.get('sample_id')), None)
            if not sample:
                return self.error(404, 'not_found')
            name = data.get('name')
            if name is None:
                import re
                letter = MINERAL_LETTERS[data['mineral']]
                # Server sequence includes retired names and optional suffixes.
                used = [int(m[1]) for f in self.fraction_contexts.values()
                        if f['sample']['id'] == sample['id']
                        and (m := re.fullmatch(letter + r'([0-9]{1,3})[a-z]?', f['name']))]
                number = max(used, default=0) + 1
                if number > 999:
                    return self.error(422, 'name_required')
                name = f'{letter}{number}'
            if any(f['sample']['id'] == sample['id'] and f['name'].lower() == name.lower()
                   and not f.get('retired_at') for f in self.fraction_contexts.values()):
                return self.error(422, 'validation_failed')
            if data.get('batch_id'):
                batch = self.batch_contexts.get(data['batch_id'])
                if (not batch or batch['lab_id'] != data.get('lab_id', LAB) or batch.get('retired_at')
                        or not 1 <= (data.get('capsule_number') or 0) <= batch.get('positions', 60)):
                    return self.error(422, 'validation_failed')
                if any(f.get('batch_id') == data['batch_id'] and f.get('capsule_number') == data['capsule_number']
                       and not f.get('retired_at') for f in self.fraction_contexts.values()):
                    return self.error(422, 'validation_failed')
            elif data.get('capsule_number') is not None:
                return self.error(422, 'validation_failed')
            if data.get('run_kind') == 'lab_blank' and data.get('sources'):
                return self.error(422, 'validation_failed')
            fraction = {'id': self.new_id(), 'lab_id': data.get('lab_id') or LAB,
                        **{k: v for k, v in data.items() if k != 'sample_id'}, 'name': name, 'sample': sample}
            self.created_fractions.append(fraction)
            self.fraction_contexts[fraction['id']] = fraction
            return Response(201, {}, fraction)
        if path == '/v1/tims/spikes':
            if method == 'POST':
                version = data['first_version']
                version_id = self.new_id()
                content_hash = sha256(canonical_json(version['composition']))
                solution = {**{k: v for k, v in data.items() if k != 'first_version'}, 'id': self.new_id(),
                    'subfractions': [{'id': self.new_id(), 'sub_id': version.get('subfraction', 'master'),
                        'name': version.get('subfraction_name', 'Master'), 'lab_id': data['lab_id'],
                        'versions': [{'id': version_id, 'version': version['version'],
                            'status': version.get('status', 'current'), 'source': version.get('source', ''),
                            'content_sha256': content_hash}]}]}
                self.versions[version_id] = {'id': version_id, 'registry_id': data['registry_id'],
                    'lab_id': data['lab_id'], 'spike_type': data['spike_type'],
                    'version': version['version'], 'composition': version['composition'],
                    'is_current': version.get('status', 'current') == 'current', 'content_sha256': content_hash}
                self.spikes.append(solution)
                return Response(200, {}, solution)
            return self.paged(self.spikes, q)
        if path.startswith('/v1/tims/spikes/versions/'):
            detail = self.versions.get(path.split('/')[-1])
            if not detail:
                return self.error(404, 'not_found')
            etag = '"' + sha256(canonical_json(detail)) + '"'
            return Response(304, {'ETag': etag}, None) if headers.get('If-None-Match') == etag else Response(200, {'ETag': etag}, detail)
        if path == '/v1/tims/pb-ratio-revisions':
            query = dict(q)
            for field in ('sample_id', 'fraction_id'):
                if field in query:
                    try:
                        query[field] = str(UUID(query[field]))
                    except (ValueError, TypeError):
                        return self.error(422, 'validation_failed')
            boolean = query.get('current_only', 'true').lower()
            if boolean not in ('true', 'false', '1', '0', 'yes', 'no', 'on', 'off', 't', 'f', 'y', 'n'):
                return self.error(422, 'validation_failed')
            query['current_only'] = 'false' if boolean in ('false', '0', 'no', 'off', 'f', 'n') else 'true'
            try:
                limit = int(query.get('limit', '100'))
                if not 1 <= limit <= 500:
                    raise ValueError
            except ValueError:
                return self.error(422, 'validation_failed', detail='limit must be between 1 and 500.')
            rows = [self.detail(r['revision_id']) for r in self.pb_ratios.values()
                    if (query.get('current_only') == 'false' or r['revision_id'] == self.current_for(r['fraction_id']))
                    and (not query.get('sample_id') or self.fraction_contexts[r['fraction_id']]['sample']['id'] == query['sample_id'])
                    and (not query.get('fraction_id') or r['fraction_id'] == query['fraction_id'])]
            rows = [{k: v for k, v in r.items() if k not in ('ic', 'ds', 'canonical_row', 'warnings', 'parameters', 'files')}
                    for r in rows]
            return self.ratio_page(rows, q, limit, headers)
        if path.startswith('/v1/tims/pb-ratio-revisions/'):
            try:
                pk = str(UUID(path.split('/')[-1]))
            except ValueError:
                return self.error(422, 'validation_failed')
            if pk not in self.pb_ratios:
                return self.error(404, 'not_found')
            detail = self.detail(pk)
            etag = '"' + sha256(canonical_json(detail)) + '"'
            return Response(304, {'ETag': etag}, None) if headers.get('If-None-Match') == etag else Response(200, {'ETag': etag}, detail)
        return None

    def ratio_page(self, rows, query, limit, headers):
        # Same signed/scoped keyset shape as reads.py, with a synthetic-only key.
        import base64
        import hashlib
        import hmac
        scope_query = sorted((k, [v]) for k, v in query.items() if k not in {'after', 'limit', 'offset'})
        scope = hashlib.sha256(json.dumps(['/v1/tims/pb-ratio-revisions', scope_query, ['-id'], self.author],
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:24]
        after = None
        if 'after' in query:
            try:
                token = query['after']
                if len(token) > 8192:
                    raise ValueError
                raw = base64.b64decode(token + '='*(-len(token) % 4), altchars=b'-_', validate=True)
                if base64.urlsafe_b64encode(raw).decode().rstrip('=') != token:
                    raise ValueError
                signature, data = raw[:16], raw[16:]
                expected = hmac.new(b'synthetic-test-key', data, hashlib.sha256).digest()[:16]
                if not hmac.compare_digest(signature, expected):
                    raise ValueError
                old_scope, values = json.loads(data)
                if old_scope != scope or not isinstance(values, list) or len(values) != 1:
                    raise ValueError
                after = str(UUID(values[0]))
            except (ValueError, TypeError, UnicodeError):
                return self.error(400, 'bad_cursor', detail='Invalid cursor for this list and sort.')
        rows = sorted((r for r in rows if after is None or r['revision_id'] < after),
                      key=lambda r: r['revision_id'], reverse=True)
        page = rows[:min(limit, self.page_size)]
        output_headers = {}
        if len(rows) > len(page):
            data = json.dumps([scope, [page[-1]['revision_id']]], sort_keys=True, separators=(',', ':')).encode()
            signature = hmac.new(b'synthetic-test-key', data, hashlib.sha256).digest()[:16]
            output_headers['X-Next-Cursor'] = base64.urlsafe_b64encode(signature + data).decode().rstrip('=')
        output_headers['ETag'] = '"' + sha256(canonical_json({'scope': scope, 'rows': page})) + '"'
        return Response(304, output_headers, None) if headers.get('If-None-Match') == output_headers['ETag'] else Response(200, output_headers, page)

    def handle(self, method, url, headers, body):
        parsed = urlsplit(url)
        if method == 'GET' and parsed.path.startswith('/v1/tims/pb-ratio-revisions'):
            query = parse_qs(parsed.query, keep_blank_values=True)
            if any(query.get(key) == [''] for key in ('sample_id', 'fraction_id', 'current_only', 'limit')):
                return self.error(422, 'validation_failed')
            if query.get('after') == ['']:
                return self.error(400, 'bad_cursor', detail='Invalid cursor for this list and sort.')
        if urlsplit(url).path.endswith('/pb-ratio-revisions') and self.drop_revision:
            self.drop_revision = False
            response = super().handle(method, url, headers, body)
            assert response.status == 201
            raise ConnectionFailed('Synthetic committed revision reply lost')
        return super().handle(method, url, headers, body)

    def route(self, method, path, q, headers, body, data):
        if path == 'pb-ratio-revisions' and method == 'POST':
            from rawtims.pbcomp.wire import WireError, normalize_publication
            if self.fail_revision:
                self.fail_revision = False
                return self.error(503, 'synthetic_retry')
            try:
                data = normalize_publication(data)
            except WireError as exc:
                return self.error(422, exc.code, detail=str(exc))
            fraction = self.fraction_contexts.get(data['fraction_id'])
            parameter = self.parameters.get(data['parameter_set_id'])
            if not fraction or not parameter or parameter['lab_id'] != fraction['lab_id']:
                return self.error(404, 'not_found')
            parent = data['parent_revision_id']
            if parent and (parent not in self.pb_ratios or self.pb_ratios[parent]['fraction_id'] != fraction['id']):
                return self.error(404, 'not_found')
            if fraction['run_kind'] != 'pb_composition':
                return self.error(422, 'validation_failed')
            for role in ('ic', 'ds'):
                run = data[role]
                acquisition = self.acquisitions.get(run['acquisition_id'])
                file = next((f for a in self.acquisitions.values() for f in a['files'] if f['id'] == run['file_id']), None)
                if not file or not acquisition or file not in acquisition['files']:
                    return self.error(422, 'validation_failed')
                blob = self.blobs.get(file.get('blob_id'))
                if (acquisition['fraction_id'] != fraction['id'] or acquisition['lab_id'] != fraction['lab_id']
                        or acquisition['element'] != 'Pb' or acquisition.get('role') != 'pb_' + role
                        or file['kind'] != 'xls' or not blob or blob['sha256'] != run['sha256']):
                    return self.error(422, 'validation_failed')
            for row in self.pb_ratios.values():
                if row['fraction_id'] == data['fraction_id'] and row['canonical_hash'] == data['canonical_hash']:
                    return Response(200, {}, self.detail(row['revision_id']))
            row = {'revision_id': self.new_id(), **data}
            self.pb_ratios[row['revision_id']] = row
            return Response(201, {}, self.detail(row['revision_id']))
        if path.endswith('/pb-ratio-current') and method == 'POST':
            from rawtims.pbcomp.wire import WireError, normalize_current
            try:
                data = normalize_current(data)
            except WireError as exc:
                return self.error(422, exc.code, detail=str(exc))
            fraction_id = path.split('/')[1]
            fraction = self.fraction_contexts.get(fraction_id)
            if not fraction:
                return self.error(404, 'not_found')
            approval_key = (fraction['lab_id'], self.author, data['idempotency_key'])
            request_body = {'fraction_id': fraction_id, **data}
            if approval_key in self.pb_approvals:
                old_body, response = self.pb_approvals[approval_key]
                return (deepcopy(response) if old_body == request_body else self.error(409, 'idempotency_conflict'))
            revision = self.pb_ratios.get(data['revision_id'])
            if not revision or revision['fraction_id'] != fraction_id:
                return self.error(404, 'not_found')
            if data['canonical_hash'] != revision['canonical_hash']:
                return self.error(422, 'sha256_mismatch', detail='Approval hash differs from revision.')
            if data['expected_current_id'] != self.current_for(fraction_id):
                return self.error(409, 'current_conflict', current_id=self.current_for(fraction_id),
                                  detail='Current Pb ratios changed; refresh before approving.')
            self.pb_currents[fraction_id] = revision['revision_id']
            if fraction_id == FRACTION:
                self.pb_current = revision['revision_id']
            response = Response(200, {}, self.detail(revision['revision_id']))
            self.pb_approvals[approval_key] = (deepcopy(request_body), deepcopy(response))
            return response
        if path.endswith('/link') and method == 'POST' and any(
                data.get('fraction_id') != a['fraction_id'] and a['id'] in
                [r[role]['acquisition_id'] for r in self.pb_ratios.values() for role in ('ic', 'ds')]
                for a in self.acquisitions.values() if a['id'] == path.split('/')[1]):
            return self.error(409, 'evidence_in_use', detail='Published revision evidence cannot be relinked.')
        return super().route(method, path, q, headers, body, data)


@pytest.fixture
def setup(tmp_path):
    server = PbServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    client.use_token()
    session = session_pair(tmp_path)
    return client, server, session

def test_failed_step_retry_after_originals_moved_and_state_changed(setup):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    pinned = deepcopy(client.reduction_journal().get(key)['body'])
    server.fail_revision = True
    with pytest.raises(PbPublicationError, match='Save Pb ratio revision') as error:
        send_publication(client, key)
    assert error.value.metadata['intent_key'] == key
    assert len(server.acquisitions) == 2 and server.pb_current is None
    assert not server.pb_ratios
    for run in session.runs.values():
        from pathlib import Path
        Path(run.path).unlink()
        run.mask['5'] = False
    session.settings['outlier_sd'] = 3.
    send_publication(client, key)
    assert len(server.acquisitions) == 2
    revision = next(iter(server.pb_ratios.values()))
    assert revision['ic']['means'] == pinned['ic']['means']
    assert revision['ic']['masks'] == pinned['ic']['masks']


def test_409_preserves_revision_and_never_overwrites_new_current(setup):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    server.pb_current = '00000000-0000-0000-0000-000000000099'
    with pytest.raises(PbPublicationError) as error:
        send_publication(client, key)
    assert error.value.status == 409
    assert error.value.metadata['current_id'] == server.pb_current
    assert error.value.metadata['step'] == 'Make Pb ratios current'
    assert len(server.pb_ratios) == 1
    with pytest.raises(PbPublicationError):
        send_publication(client, key)
    assert server.pb_current.endswith('0099') and len(server.pb_ratios) == 1


def test_lost_reply_and_restart_reuse_request_keys(setup, tmp_path):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    server.drop_revision = True
    with pytest.raises(PbPublicationError):
        send_publication(client, key)
    restarted = Client(client.server, cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    restarted.use_token()
    send_publication(restarted, key)
    assert len(server.pb_ratios) == 1 and len(server.acquisitions) == 2


def test_creation_confirmation_and_ordinal(setup):
    client, server, _session = setup
    payload = fraction_payload(SAMPLE, 'l3', 'apatite', 'leachate', 'L3')
    assert payload['leach_step_ordinal'] == 3 and payload['run_kind'] == 'pb_composition'
    with pytest.raises(ValueError, match='Confirm'):
        create_fraction(client, payload)
    assert not server.created_fractions
    assert create_fraction(client, payload, confirmed=True)['sample']['id'] == SAMPLE
    create_fraction(client, payload, confirmed=True)
    assert len(server.created_fractions) == 1
    assert api_list(client, 'samples', q='Synthetic')[0]['id'] == SAMPLE


def test_refuses_unconfirmed_wrong_kind_or_changed_original(setup):
    client, server, session = setup
    pair = session.pairs[0]
    pair.confirmed = False
    with pytest.raises(ValueError, match='Confirm'):
        prepare_publication(client, session, pair, server.pb_fraction)
    pair.confirmed = True
    with pytest.raises(ValueError, match='pb_composition'):
        prepare_publication(client, session, pair, {**server.pb_fraction, 'run_kind': 'idtims'})
    from pathlib import Path
    Path(session.runs[pair.ic].path).write_bytes(b'invented changed bytes')
    with pytest.raises(ValueError, match='original bytes changed'):
        prepare_publication(client, session, pair, server.pb_fraction)
    assert not server.acquisitions


def test_new_fraction_then_publish_and_refuse_tampered_session_arrays(setup):
    client, server, session = setup
    fraction = create_fraction(client, fraction_payload(SAMPLE, 'l4', 'apatite', 'leachate', 'L4'), confirmed=True)
    key = prepare_publication(client, session, session.pairs[0], {**fraction, 'lab_id': LAB})
    send_publication(client, key)
    assert next(iter(server.pb_ratios.values()))['fraction_id'] == fraction['id']
    document = session.to_dict()
    document['runs'][0]['data']['intensities']['Pb208 S1 int'][0] *= 2
    from rawtims.pbcomp.session import CompositionSession
    tampered = CompositionSession.from_dict(document)
    with pytest.raises(ValueError, match='arrays differ'):
        prepare_publication(client, tampered, tampered.pairs[0], {**fraction, 'lab_id': LAB})


@pytest.mark.parametrize('endpoint', ['uploads', 'acquisitions', 'parameter-sets',
                                     'pb-ratio-revisions', 'pb-ratio-current', '/v1/fractions',
                                     '/v1/samples', '/v1/tims/spikes'])
def test_real_contract_rejects_every_missing_required_field_and_extra_key(setup, endpoint):
    from upbdb_fake import INPUT_FIELDS
    client, server, session = setup
    from pbcomp_synthetic import spike_dict
    client._request('POST', 'tims/spikes', payload={'lab_id': LAB, 'registry_id': 'TEST-INVENTED',
        'name': 'Invented test spike', 'spike_type': '74',
        'first_version': {'version': 'v1', 'composition': {
            'ratios': spike_dict()['spike']['versions'][0]['ratios'], 'concentrations': {}}}})
    client._request('POST', 'samples', payload={'name': 'Invented extra sample'})
    create_fraction(client, fraction_payload(SAMPLE, 'l4', 'apatite', 'leachate', 'L4'), confirmed=True)
    send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    # Capture valid requests from the actual client, then send each schema error
    # with no replay key so the handler cannot accidentally hide it behind dedupe.
    path, data = next((path, json.loads(body)) for method, path, _q, _headers, body in server.requests
                      if method == 'POST' and (path == endpoint or path.endswith('/' + endpoint)))
    bodies = [{**data, 'invented_unknown': True}]
    bodies += [{k: v for k, v in data.items() if k != field} for field in INPUT_FIELDS[endpoint][0]]
    for invalid in bodies:
        with pytest.raises(DatabaseError) as error:
            client._request('POST', path.removeprefix('/v1/'), payload=invalid)
        assert error.value.status == 422


def test_nested_file_contract_and_parameter_version_type(setup):
    client, server, session = setup
    send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    payload = next(json.loads(body) for method, path, _q, _h, body in server.requests
                   if method == 'POST' and path.endswith('/acquisitions'))
    original = payload['files'][0]
    for invalid in ({**original, 'name': 'invented'}, {k: v for k, v in original.items() if k != 'kind'},
                    {k: v for k, v in original.items() if k != 'original_name'},
                    {**original, 'bundle_id': str(UUID(int=81))}):
        with pytest.raises(DatabaseError) as error:
            client._reduction('POST', 'acquisitions', payload={**payload, 'files': [invalid]})
        assert error.value.status == 422
    parameters = next(iter(server.parameters.values()))
    assert parameters['schema_name'] == 'rawtims.pb-ratios' and parameters['schema_version'] == '1'
    payload = {k: parameters[k] for k in ('lab_id', 'schema_name', 'schema_version', 'canonical_json', 'sha256')}
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', 'parameter-sets', payload={**payload, 'schema_version': 1})
    assert error.value.status == 422




def test_real_fraction_filter_and_composition_read_shapes(setup):
    from rawtims.upbdb_pbcomp import current_composition
    client, server, session = setup
    other = client._request('POST', 'samples', payload={'name': 'Invented unrelated sample'}).payload
    create_fraction(client, fraction_payload(other['id'], 'o1', 'apatite', 'leachate', 'L4', lab_id=LAB), confirmed=True)
    assert [f['id'] for f in api_list(client, 'fractions', sample=SAMPLE)] == [FRACTION]
    # c765b67 ignores unknown GET query parameters, rather than filtering them.
    assert len(api_list(client, 'fractions', sample_id=SAMPLE)) == 2
    outcome = send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    current = current_composition(client, SAMPLE, FRACTION)
    assert current['revision_id'] == outcome['revision']['revision_id']
    assert 'ic' not in current
    detail = client._request('GET', 'tims/pb-ratio-revisions/' + current['revision_id']).payload
    assert detail['ic']['means'] == session.result(session.pairs[0]).ic.to_dict()['means']
    assert detail['content_hash'] == outcome['revision']['content_hash'] and detail['files']


def test_composition_list_pages_are_unwrapped_and_follow_next_cursor(setup):
    client, server, session = setup
    target = server.pb_fraction
    ids = []
    for sample in ('Invented first', 'Invented second', 'Invented third'):
        session.pairs[0].sample = sample
        result = send_publication(client, prepare_publication(client, session, session.pairs[0],
            {**target, 'expected_current_id': server.pb_current}))
        ids.append(result['revision']['revision_id'])
    server.page_size = 1
    rows = api_list(client, 'tims/pb-ratio-revisions', sample_id=SAMPLE, current_only='false')
    assert [r['revision_id'] for r in rows] == ids[::-1]
    assert [r['is_current'] for r in rows] == [True, False, False]
    reads = [r for r in server.requests if r[1] == '/v1/tims/pb-ratio-revisions']
    assert len(reads) == 3 and all(r[2].get('after') for r in reads[1:])


def test_nested_spike_version_contract(setup):
    from pbcomp_synthetic import spike_dict
    client, _server, _session = setup
    version = {'version': 'v1', 'composition': {'ratios': spike_dict()['spike']['versions'][0]['ratios']}}
    for invalid in ({**version, 'ratios': {}}, {'version': 'v1'}, {'composition': {}}):
        with pytest.raises(DatabaseError) as error:
            client._request('POST', 'tims/spikes', payload={
                'lab_id': LAB, 'registry_id': 'TEST-INVENTED', 'name': 'Invented spike',
                'spike_type': '74', 'first_version': invalid})
        assert error.value.status == 422

@pytest.mark.parametrize('step,existing,expected', [
    ('L3', [], 'l3'), ('L12', [], 'l12'), ('L12', ['L12'], ''),
    ('L1000', [], ''), ('L٣', [], ''), ('', [], ''), ('L12a', [], 'l12a'),
])
def test_fraction_name_suggestions(step, existing, expected):
    assert suggested_fraction_name(step, existing) == expected


@pytest.mark.parametrize('name', ['Invented L4', 'L3', 'l1234', 'abcd1', 'l1aa', 'l٣', 'l3\n'])
def test_invalid_fraction_names_never_reach_transport(setup, name):
    client, server, _session = setup
    before = len(server.requests)
    with pytest.raises(ValueError, match='lowercase letters'):
        create_fraction(client, {'sample_id': SAMPLE, 'name': name}, confirmed=True)
    assert len(server.requests) == before
    with pytest.raises(DatabaseError) as error:
        client._request('POST', 'fractions', payload={
            'sample_id': SAMPLE, 'mineral': 'apatite', 'name': name})
    assert error.value.status == 422


@pytest.mark.parametrize('name', ['l3', 'l12', 'abc123z'])
def test_valid_fraction_names_and_sample_local_collision(setup, name):
    client, server, _session = setup
    payload = fraction_payload(SAMPLE, name, 'apatite', 'leachate', 'L12')
    created = create_fraction(client, payload, confirmed=True)
    assert created['name'] == ('a1' if name == 'l3' else name)
    post = next(json.loads(b) for m, p, _q, _h, b in reversed(server.requests)
                if m == 'POST' and p == '/v1/fractions')
    assert ('name' not in post) == (name == 'l3')
    assert create_fraction(client, payload, confirmed=True) == created
    assert len(server.created_fractions) == 1


def test_fraction_sequence_includes_retired_suffixes_and_exhaustion(setup):
    client, server, _session = setup
    server.pb_fraction.update(name='a12b', retired_at='2000-01-01T00:00:00Z')
    payload = fraction_payload(SAMPLE, '', 'apatite', 'leachate', 'L3')
    assert 'name' not in payload
    assert create_fraction(client, payload, confirmed=True)['name'] == 'a13'
    server.pb_fraction['name'] = 'a999'
    with pytest.raises(DatabaseError) as error:
        create_fraction(client, {**payload, 'leach_step': 'L4'}, confirmed=True)
    assert error.value.code == 'name_required'


@pytest.mark.parametrize('collision', [False, True])
def test_fraction_reply_loss_replays_pinned_payload(setup, monkeypatch, collision):
    client, server, _session = setup
    original_request = client._request
    dropped = False
    def request(method, path, **kwargs):
        nonlocal dropped
        response = original_request(method, path, **kwargs)
        if method == 'POST' and path == 'fractions' and not dropped:
            dropped = True
            raise ConnectionFailed('Invented lost fraction response')
        return response
    monkeypatch.setattr(client, '_request', request)
    payload = fraction_payload(SAMPLE, 'l3' if collision else 'l12', 'apatite', 'leachate', 'L12')
    with pytest.raises(ConnectionFailed):
        create_fraction(client, payload, confirmed=True)
    fraction = create_fraction(client, payload, confirmed=True)
    assert fraction['name'] == ('a1' if collision else 'l12')
    assert len(server.created_fractions) == 1
    requests = [r for r in server.requests if r[0] == 'POST' and r[1] == '/v1/fractions']
    assert requests[0][3:] == requests[1][3:]


@pytest.mark.parametrize('patch', [
    {'name': ''}, {'name': 'x'*256}, {'material': 'x'*101}, {'aliases': ['x'*256]},
    {'age_min': 3, 'age_max': 2, 'age_unit': 'Ma'}, {'age_min': 1}, {'size': '1'},
    {'size_unit': 'mm'}, {'latitude': 91}, {'longitude': -181}, {'latitude': '1.0000001'},
    {'collection_date': '2001-01-02', 'sampling_end_date': '2001-01-01'},
    {'collection_date_precision': 'century'}, {'collection_year': 32768},
    {'related_url': 'invented invalid URL'},
])
def test_sample_model_validation_beyond_schema(setup, patch):
    client, _server, _session = setup
    with pytest.raises(DatabaseError) as error:
        client._request('POST', 'samples', payload={'name': 'Invented sample', **patch})
    assert error.value.status == 422


def test_sample_namespace_and_igsn_uniqueness(setup):
    client, _server, _session = setup
    client._request('POST', 'samples', payload={'name': 'Invented sample', 'igsn': 'SYNTHETIC-1'})
    for payload, status in (({'name': 'Invented sample'}, 409),
                            ({'name': 'Invented other', 'igsn': 'SYNTHETIC-1'}, 422)):
        with pytest.raises(DatabaseError) as error:
            client._request('POST', 'samples', payload=payload)
        assert error.value.status == status


@pytest.mark.parametrize('patch', [
    {'leach_step': 'x'*13}, {'leach_step_ordinal': 2**31}, {'mineral': 'invented'},
    {'material': 'invented'}, {'run_kind': 'invented'}, {'status': 'invented'},
    {'status': 'spiked'}, {'capsule_number': 1}, {'sample_weight_mg': '0'},
    {'sample_weight_mg': '1001'}, {'sample_weight_mg': '.0000001'},
])
def test_fraction_model_constraints(setup, patch):
    client, _server, _session = setup
    payload = fraction_payload(SAMPLE, 'l12', 'apatite', 'leachate', 'L12')
    with pytest.raises(DatabaseError) as error:
        client._request('POST', 'fractions', payload={**payload, **patch})
    assert error.value.status == 422


@pytest.mark.parametrize('patch', [
    {'barrel': 'x'*101}, {'position': 'x'*101}, {'instrument': 'x'*201},
    {'run_name': 'x'*501}, {'role': 'pb_ic', 'element': 'U'},
    {'role': 'invented'}, {'state': 'invented'}, {'acquired_at': '2001-01-01T00:00:00'},
])
def test_acquisition_model_constraints(setup, patch):
    client, _server, _session = setup
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', 'acquisitions', payload={
            'lab_id': LAB, 'fraction_id': FRACTION, 'element': 'Pb', 'run_name': 'Invented', **patch})
    assert error.value.status == 422


def test_blob_parameters_and_acquisition_lab_constraints(setup):
    client, server, session = setup
    send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    blob = next(iter(server.blobs.values()))
    parameter = next(iter(server.parameters.values()))
    cases = [('uploads', {'lab_id': LAB, 'sha256': blob['sha256'], 'size_bytes': blob['size_bytes'] + 1}),
             ('acquisitions', {'lab_id': str(UUID(int=99)), 'fraction_id': FRACTION,
                               'element': 'Pb', 'run_name': 'Invented'}),
             ('parameter-sets', {k: parameter[k] for k in (
                 'lab_id', 'schema_name', 'schema_version', 'canonical_json', 'sha256')})]
    cases[-1][1]['schema_name'] = 'x'*201
    for endpoint, payload in cases:
        with pytest.raises(DatabaseError) as error:
            client._reduction('POST', endpoint, payload=payload)
        assert error.value.status in (422, 404)

def test_currents_are_fraction_scoped_and_approval_replays_are_pinned(setup):
    from pbcomp_synthetic import forward, workbook

    from rawtims.pbcomp.session import CompositionSession
    client, server, session = setup
    first = send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    other = create_fraction(client, fraction_payload(SAMPLE, 'l4', 'apatite', 'leachate', 'L4'), confirmed=True)
    _, mixed, unspiked, _ = forward(lam=.98)
    second = CompositionSession()
    second.add_paths([workbook(client.reduction_root/'Invented_L4_IC.xlsx', unspiked[:3], seed=75),
                      workbook(client.reduction_root/'Invented_L4_DS.xlsx', mixed, seed=76)])
    second.pairs[0].confirmed = True
    second.spikes, second.spike_index = session.spikes, 0
    send_publication(client, prepare_publication(client, second, second.pairs[0], other))
    assert len(api_list(client, 'tims/pb-ratio-revisions', sample_id=SAMPLE)) == 2
    payload = {'revision_id': first['revision']['revision_id'], 'canonical_hash': first['revision']['content_hash'],
               'expected_current_id': server.pb_current, 'idempotency_key': 'invented-approval'}
    path = f'fractions/{FRACTION}/pb-ratio-current'
    saved = client._reduction('POST', path, payload=payload).payload
    server.pb_current = None
    assert client._reduction('POST', path, payload=payload).payload == saved
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', path, payload={**payload, 'expected_current_id': None})
    assert error.value.code == 'idempotency_conflict'
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', path, payload={**payload, 'idempotency_key': 'x'*201})
    assert error.value.status == 422


def test_measured_publication_roles_masks_hashes_and_replay(setup):
    client, server, session = setup
    session.spikes, session.spike_index = [], -1
    pair = session.pairs[0]
    run = session.runs[pair.ic]
    summary = session.summary(run)
    cycle = next(int(c) for c, keep in zip(run.data.cycle_numbers, summary.accepted_mask, strict=True) if keep)
    run.toggle(cycle, True)
    run.toggle(1, False, automatic=False)
    run.toggle(3, False, automatic=False)
    key = prepare_publication(client, session, pair, server.pb_fraction)
    outcome = send_publication(client, key)
    assert len(server.acquisitions) == 2 and len(server.pb_ratios) == 1
    stored = server.pb_ratios[outcome['revision']['revision_id']]
    local = session.result(pair)
    for role in ('ic', 'ds'):
        assert stored[role]['means'] == getattr(local, role).to_dict()['means']
        assert stored[role]['se_pct'] == getattr(local, role).to_dict()['se_pct']
        assert stored[role]['N3'] == sum((a and b) or f for a, b, f in zip(
            stored[role]['masks']['outlier'], stored[role]['masks']['manual'],
            stored[role]['masks'].get('forced', [False]*getattr(local, role).N1), strict=True))
        if role == 'ic':
            assert [i for i, force in enumerate(stored[role]['masks']['forced']) if force] == [0, 2]
        assert server.acquisitions[stored[role]['acquisition_id']]['role'] == 'pb_' + role
    assert stored['canonical_hash'] == sha256(canonical_json(stored['canonical_row']))
    assert set(stored['canonical_row']) == set(stored) - {'canonical_hash', 'canonical_row', 'revision_id'}
    assert send_publication(client, key) == outcome
    assert not any('/pb-composition' in path or '/spikes' in path for _, path, *_ in server.requests)
    spec = client.reduction_journal().get(key)
    assert spec['publication']['canonical_hash'] == outcome['revision']['content_hash']
    assert spec['export_parameters']['id'] == stored['parameter_set_id']


def _valid_body(setup):
    client, server, session = setup
    result = send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    row = deepcopy(server.pb_ratios[result['revision']['revision_id']])
    row.pop('revision_id')
    return row


def _invalid_bodies(body):
    """Cases target server-required strict types and every nested extra=forbid."""
    cases = []
    for path in ((), ('ic',), ('ic', 'means'), ('ic', 'se_pct'), ('ic', 'masks')):
        bad = deepcopy(body)
        target = bad
        for key in path:
            target = target[key]
        target['invented'] = True
        cases.append(bad)
        for field in list(target):
            if field == 'invented':
                continue
            missing = deepcopy(body)
            target_missing = missing
            for key in path:
                target_missing = target_missing[key]
            if not path and field in ('parent_revision_id', 'warnings'):
                continue
            target_missing.pop(field)
            cases.append(missing)
    for field, value in [('N1', True), ('N2', 2.0), ('N3', '3'), ('N1', 100001),
                         ('mean_I208S1', '0.1'), ('mean_I208S1', -1), ('mean_I208S1', 10**400), ('sample_serial_number', 1)]:
        bad = deepcopy(body)
        bad['ic'][field] = value
        cases.append(bad)
    for field in ('means', 'se_pct'):
        for value in (True, '1.0', -1, 10**400):
            bad = deepcopy(body)
            bad['ic'][field]['206Pb/204Pb'] = value
            cases.append(bad)
    for fault in ('length', 'boolean', 'subset', 'counts', 'distinct'):
        bad = deepcopy(body)
        if fault == 'length':
            bad['ic']['masks']['manual'].pop()
        elif fault == 'boolean':
            bad['ic']['masks']['manual'][0] = 1
        elif fault == 'subset':
            bad['ic']['masks']['intensity'][0] = False
            bad['ic']['masks']['outlier'][0] = True
        elif fault == 'counts':
            bad['ic']['N3'] += 1
        else:
            bad['ds']['file_id'] = bad['ic']['file_id']
        cases.append(bad)
    for value in (None, [], [False]*body['ic']['N1']+[False],
                  [0]*body['ic']['N1'], [False]*(body['ic']['N1']-1)+['true']):
        bad = deepcopy(body)
        bad['ic']['masks']['forced'] = value
        cases.append(bad)
    for fault in ('accepted', 'excluded', 'counts'):
        bad = deepcopy(body)
        masks = bad['ic']['masks']
        masks['forced'] = [False]*bad['ic']['N1']
        index = next(i for i, keep in enumerate(masks['outlier']) if keep) if fault == 'accepted' else 0
        masks['forced'][index] = True
        if fault == 'excluded':
            masks['manual'][index] = False
        cases.append(bad)
    return cases


def test_strict_fake_rejects_nested_shapes_and_types(setup):
    client, server, _ = setup
    body = _valid_body(setup)
    for bad in _invalid_bodies(body):
        with pytest.raises(DatabaseError) as error:
            client._reduction('POST', 'pb-ratio-revisions', payload=bad)
        assert error.value.status == 422 and error.value.code == 'validation_failed'
    for key, value, code in [('canonical_hash', 'b'*64, 'sha256_mismatch'),
                             ('canonical_row', {}, 'validation_failed')]:
        with pytest.raises(DatabaseError) as error:
            client._reduction('POST', 'pb-ratio-revisions', payload={**body, key: value})
        assert error.value.code == code
    assert len(server.pb_ratios) == 1


def test_server_schema_parity_with_real_upbdb(setup):
    """Run actual sibling Pydantic schema, no Django setup, DB or live data.

    Optional only when UPbDB's development checkout is absent. This protects the
    strict in-process double from the schema drift that broke the old client.
    """
    import os
    import subprocess
    from pathlib import Path

    from rawtims.pbcomp.wire import normalize_publication
    source = Path(os.environ.get('UPBDB_SOURCE', Path(__file__).resolve().parents[2] / 'upbdb'))
    python = source / '.venv/bin/python'
    schemas = source / 'service/apps/tims/pb_ratio_schemas.py'
    if not python.exists() or not schemas.exists():
        pytest.skip('Set UPBDB_SOURCE to check the real UPbDB schema')
    valid = _valid_body(setup)
    integer = deepcopy(valid)
    integer['ic']['mean_I208S1'] = 1
    integer['canonical_row']['ic']['mean_I208S1'] = 1.0
    integer['canonical_hash'] = sha256(canonical_json(integer['canonical_row']))
    from rawtims.pbcomp.wire import seal_publication
    forced = deepcopy(valid)
    forced['ic']['masks']['forced'] = [True]+[False]*(valid['ic']['N1']-1)
    forced['ic']['N3'] += 1
    forced = seal_publication({k: v for k, v in forced.items() if k not in ('canonical_row', 'canonical_hash')})
    all_false = deepcopy(valid)
    all_false['ic']['masks']['forced'] = [False]*valid['ic']['N1']
    cases = [valid, integer, forced, all_false, *_invalid_bodies(valid)]
    script = '''import json, sys
from pydantic import ValidationError
source = open(sys.argv[1]).read().replace('from ninja import Schema', 'from pydantic import BaseModel as Schema')
namespace = {'__name__': 'schema_parity'}
exec(source, namespace)
result = []
for data in json.load(sys.stdin):
    try:
        row = namespace['PbRatioIn'].model_validate(data).model_dump(mode='json', by_alias=True)
        expected = {k: v for k, v in row.items() if k not in ('canonical_row', 'canonical_hash')}
        canonical = lambda v: json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        import hashlib
        if canonical(expected) != canonical(row['canonical_row']):
            result.append({'error':'validation_failed'})
        elif hashlib.sha256(canonical(expected).encode()).hexdigest() != row['canonical_hash']:
            result.append({'error':'sha256_mismatch'})
        else:
            result.append(row)
    except (ValidationError, ValueError):
        result.append({'error':'validation_failed'})
print(json.dumps(result))'''
    result = subprocess.run([str(python), '-c', script, str(schemas)], input=json.dumps(cases),
                            text=True, capture_output=True, check=True)
    expected = json.loads(result.stdout)
    actual = []
    for body in cases:
        try:
            actual.append(normalize_publication(body))
        except ValueError as error:
            actual.append({'error': error.code})
    assert actual == expected


def test_upstream_fake_required_allowed_fields_match_server_sources():
    """Independently inspect real extra=forbid classes for every measured POST."""
    import ast
    import os
    from pathlib import Path

    from upbdb_fake import INPUT_FIELDS
    source = Path(os.environ.get('UPBDB_SOURCE', Path(__file__).resolve().parents[2] / 'upbdb'))
    root = source / 'service/apps/tims'
    if not (root / 'pb_ratio_schemas.py').exists():
        pytest.skip('Set UPBDB_SOURCE for real schema field parity')
    for file, classes in {
        'reduction_schemas.py': {'BlobUploadIn': 'uploads', 'AcquisitionIn': 'acquisitions',
                                'FileIn': 'file', 'ParameterIn': 'parameter-sets'},
        'schemas.py': {'TimsFractionIn': '/v1/fractions', 'TimsSourceIn': 'source'},
        'pb_ratio_schemas.py': {'PbRatioIn': 'pb-ratio-revisions', 'PbRatioCurrentIn': 'pb-ratio-current'},
    }.items():
        tree = ast.parse((root / file).read_text())
        definitions = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        for name, endpoint in classes.items():
            required, allowed = set(), set()
            for node in definitions[name].body:
                if not isinstance(node, ast.AnnAssign):
                    continue
                field = node.target.id
                allowed.add(field)
                default = node.value
                if default is None or (isinstance(default, ast.Call) and isinstance(default.func, ast.Name)
                        and default.func.id == 'Field' and not default.args and
                        not any(k.arg in ('default', 'default_factory') for k in default.keywords)):
                    required.add(field)
            assert INPUT_FIELDS[endpoint] == (required, allowed), (file, name)
            base = definitions[definitions[name].bases[0].id]
            assert any(isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                and target.id == 'model_config' for target in node.targets) and isinstance(node.value, ast.Call)
                and any(kw.arg == 'extra' and isinstance(kw.value, ast.Constant) and kw.value.value == 'forbid'
                        for kw in node.value.keywords) for node in base.body)


def test_current_schema_parity_and_canonical_error_details(setup):
    import os
    import subprocess
    from pathlib import Path

    from rawtims.pbcomp.wire import WireError, normalize_current, normalize_publication
    source = Path(os.environ.get('UPBDB_SOURCE', Path(__file__).resolve().parents[2] / 'upbdb'))
    python = source / '.venv/bin/python'
    schemas = source / 'service/apps/tims/pb_ratio_schemas.py'
    if not python.exists() or not schemas.exists():
        pytest.skip('Set UPBDB_SOURCE for real schema parity')
    body = _valid_body(setup)
    valid = {'revision_id': FRACTION.upper(), 'canonical_hash': body['canonical_hash'],
             'expected_current_id': None, 'idempotency_key': 'synthetic'}
    cases = [valid, {**valid, 'extra': True}, *[{k: v for k, v in valid.items() if k != field} for field in valid],
             *[{**valid, 'idempotency_key': value} for value in ('', 1, 'x'*201)],
             {**valid, 'revision_id': 'invalid'}, {**valid, 'canonical_hash': 'A'*64}]
    script = '''import json, sys
from pydantic import ValidationError
source = open(sys.argv[1]).read().replace('from ninja import Schema', 'from pydantic import BaseModel as Schema')
namespace = {'__name__': 'schema_parity'}
exec(source, namespace)
result = []
for data in json.load(sys.stdin):
    try:
        result.append(namespace['PbRatioCurrentIn'].model_validate(data).model_dump(mode='json'))
    except ValidationError:
        result.append({'error':'validation_failed'})
print(json.dumps(result))'''
    expected = json.loads(subprocess.run([str(python), '-c', script, str(schemas)],
        input=json.dumps(cases), text=True, capture_output=True, check=True).stdout)
    actual = []
    for case in cases:
        try:
            actual.append(normalize_current(case))
        except WireError as exc:
            actual.append({'error': exc.code})
    assert actual == expected
    for patch, detail, code in [({'canonical_row': {}}, 'Canonical row must bind the complete normalized publication.', 'validation_failed'),
                                ({'canonical_hash': 'f'*64}, 'Canonical row hash differs.', 'sha256_mismatch')]:
        with pytest.raises(WireError) as error:
            normalize_publication({**body, **patch})
        assert str(error.value) == detail and error.value.code == code


def test_offline_export_normalization_matches_real_upbdb(setup):
    import os
    import subprocess
    from pathlib import Path

    from rawtims.branding import APP_NAME
    from rawtims.pbcomp.wire import WireError, normalize_export
    source = Path(os.environ.get('UPBDB_SOURCE', Path(__file__).resolve().parents[2] / 'upbdb'))
    python = source / '.venv/bin/python'
    root = source / 'service/apps/tims'
    if not python.exists() or not (root / 'pb_ratio_schemas.py').exists():
        pytest.skip('Set UPBDB_SOURCE for real offline schema parity')
    body = _valid_body(setup)
    parameter_json = '{}'
    record = {'revision_id': None, 'sample_name': 'Invented sample', 'fraction_name': 'l3',
        'publication': body, 'parameters': {'id': body['parameter_set_id'], 'schema_name': 'rawtims.pb-ratios',
        'schema_version': '1', 'canonical_json': parameter_json, 'sha256': sha256(parameter_json)},
        'files': {role: {'file_id': body[role]['file_id'], 'original_name': role + '.xlsx',
                        'relative_path': 'originals/' + role + '.xlsx', 'sha256': body[role]['sha256'], 'size_bytes': 0}
                  for role in ('ic', 'ds')}}
    valid = {'format': APP_NAME + '-pb-ratios/1', 'records': [record]}
    cases = [valid]
    for path in ((), ('records', 0), ('records', 0, 'parameters'), ('records', 0, 'files'),
                 ('records', 0, 'files', 'ic'), ('records', 0, 'files', 'ds')):
        target = valid
        for part in path:
            target = target[part]
        for key in (*target, 'invented'):
            bad = deepcopy(valid)
            obj = bad
            for part in path:
                obj = obj[part]
            if key == 'invented':
                obj[key] = True
            else:
                obj.pop(key)
            cases.append(bad)
    patches = [
        (('format',), 'retired-format'), (('records',), []), (('records',), [record]*101),
        (('records', 0, 'revision_id'), 'invalid'), (('records', 0, 'sample_name'), ''),
        (('records', 0, 'sample_name'), 'x'*201), (('records', 0, 'fraction_name'), 'L3'),
        (('records', 0, 'parameters', 'id'), FRACTION),
        (('records', 0, 'parameters', 'schema_name'), ''),
        (('records', 0, 'parameters', 'schema_version'), 'x'*101),
        (('records', 0, 'parameters', 'canonical_json'), '{"x": 1}'),
        (('records', 0, 'parameters', 'canonical_json'), '{"x":1,"x":1}'),
        (('records', 0, 'parameters', 'canonical_json'), '[]'),
        (('records', 0, 'parameters', 'sha256'), 'f'*64),
        (('records', 0, 'files', 'ic', 'file_id'), FRACTION),
        (('records', 0, 'files', 'ic', 'sha256'), 'f'*64),
        (('records', 0, 'files', 'ic', 'size_bytes'), True),
        (('records', 0, 'files', 'ic', 'size_bytes'), -1),
        (('records', 0, 'files', 'ic', 'size_bytes'), '0'),
        (('records', 0, 'files', 'ic', 'original_name'), ''),
    ]
    for path in ('/absolute', '../escape', 'x/../escape', 'x\\escape', 'C:escape', '.', '', 'x'*1001):
        patches.append((('records', 0, 'files', 'ic', 'relative_path'), path))
    for path, value in patches:
        bad = deepcopy(valid)
        obj = bad
        for part in path[:-1]:
            obj = obj[part]
        obj[path[-1]] = value
        cases.append(bad)
    for bad_body in _invalid_bodies(body):
        bad = deepcopy(valid)
        bad['records'][0]['publication'] = bad_body
        cases.append(bad)
    script = '''import importlib.util, json, sys, types
from pathlib import Path
from pydantic import ValidationError
root = Path(sys.argv[1])
package = types.ModuleType('pb_parity')
package.__path__ = [str(root)]
sys.modules[package.__name__] = package
name = 'pb_parity.pb_ratio_schemas'
schema = types.ModuleType(name)
schema.__package__ = package.__name__
sys.modules[name] = schema
text = (root / 'pb_ratio_schemas.py').read_text().replace('from ninja import Schema', 'from pydantic import BaseModel as Schema')
exec(text, schema.__dict__)
# Load actual pure server logic. Django ValidationError has no DB/settings access.
for child in ('reduction_logic', 'pb_ratio_logic'):
    name = 'pb_parity.' + child
    spec = importlib.util.spec_from_file_location(name, root / (child + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
result = []
for data in json.load(sys.stdin):
    try:
        result.append(schema.PbRatioExport.model_validate(data).model_dump(mode='json', by_alias=True))
    except ValidationError:
        result.append({'error':'validation_failed'})
print(json.dumps(result))'''
    response = subprocess.run([str(python), '-c', script, str(root)], input=json.dumps(cases),
                              text=True, capture_output=True, check=True)
    expected = json.loads(response.stdout)
    actual = []
    for case in cases:
        try:
            actual.append(normalize_export(case))
        except WireError as exc:
            actual.append({'error': exc.code})
    assert actual == expected
    assert normalize_export(valid) == valid


@pytest.mark.parametrize('query,status,code', [
    ('limit=0', 422, 'validation_failed'), ('limit=501', 422, 'validation_failed'),
    ('limit=x', 422, 'validation_failed'), ('sample_id=invalid', 422, 'validation_failed'),
    ('fraction_id=', 422, 'validation_failed'), ('current_only=maybe', 422, 'validation_failed'),
    ('after=invalid', 400, 'bad_cursor'), ('after=', 400, 'bad_cursor'),
])
def test_strict_ratio_read_query_validation(setup, query, status, code):
    client, _, _ = setup
    with pytest.raises(DatabaseError) as error:
        client._request('GET', 'tims/pb-ratio-revisions?' + query)
    assert error.value.status == status and error.value.code == code


def test_ratio_cursor_is_signed_scoped_and_etag_revalidates(setup):
    from urllib.parse import urlencode
    client, server, session = setup
    for threshold in (2., 2.5, 3.):
        session.settings['outlier_sd'] = threshold
        send_publication(client, prepare_publication(client, session, session.pairs[0],
            {**server.pb_fraction, 'expected_current_id': server.pb_current}))
    response = client._request('GET', 'tims/pb-ratio-revisions?current_only=false&limit=1')
    cursor = response.headers['X-Next-Cursor']
    assert len(response.payload) == 1
    assert client._request('GET', 'tims/pb-ratio-revisions?current_only=false&limit=1',
        headers={'If-None-Match': response.headers['ETag']}, accepted=(304,)).status == 304
    page = client._request('GET', 'tims/pb-ratio-revisions?' + urlencode(
        {'current_only': 'false', 'limit': 2, 'after': cursor})).payload
    assert len(page) == 2
    for params in ({'current_only': 'true', 'after': cursor}, {'current_only': 'false', 'after': cursor + 'x'}):
        with pytest.raises(DatabaseError) as error:
            client._request('GET', 'tims/pb-ratio-revisions?' + urlencode(params))
        assert error.value.status == 400 and error.value.code == 'bad_cursor'


def test_legacy_and_all_false_forced_canonical_bytes_are_unchanged():
    from pathlib import Path

    from rawtims.pbcomp.wire import normalize_publication, seal_publication
    body = json.loads((Path(__file__).parent/'data/pbcomp-pre-forced-publication.json').read_text())
    expected_hash = '24e66733c3e980a4b85faf24754089d73c914109d1db1adb7bde5f57f2179f33'
    original = canonical_json(body['canonical_row'])
    assert body['canonical_hash'] == expected_hash == sha256(original)
    assert canonical_json(normalize_publication(body)['canonical_row']) == original
    all_false = deepcopy(body)
    for role in ('ic', 'ds'):
        all_false[role]['masks']['forced'] = [False]*all_false[role]['N1']
    normalized = normalize_publication(all_false)
    assert normalized == body
    resealed = seal_publication({k: v for k, v in all_false.items() if k not in ('canonical_row', 'canonical_hash')})
    assert resealed['canonical_hash'] == expected_hash
    assert canonical_json(resealed['canonical_row']) == original
