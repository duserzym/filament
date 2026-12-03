"""Contract B end-to-end tests extending the existing in-process upbdb double."""
import json
from copy import deepcopy
from urllib.parse import urlsplit
from uuid import UUID

import numpy as np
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
    spike_versions,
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
        self.compositions = {}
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
        row = self.compositions[revision_id]
        fraction = self.fraction_contexts[row['fraction_id']]
        current = self.current_for(row['fraction_id'])
        # pb_composition_api.CompositionDetailOut; input-only metadata isn't echoed.
        return {**{k: row[k] for k in ('revision_id', 'fraction_id', 'method', 'scheme', 'r64', 'r74',
                'r84', 'cov', 'reported', 'diagnostics', 'evidence', 'parent_revision_id')},
            'content_hash': row['canonical_hash'], 'is_current': revision_id == current,
            'superseded_by': current if revision_id != current else None,
            'fraction_name': fraction['name'], 'sample_id': fraction['sample']['id'],
            'sample_name': fraction['sample']['name'], 'lab_id': fraction['lab_id'],
            **{k: fraction.get(k) for k in ('mineral', 'material', 'leach_step', 'leach_step_ordinal')},
            'spike': {'version_id': row['spike_version_id'], 'label': 'Synthetic DS74 v1'},
            'created_at': '2000-01-01T00:00:00Z', 'author': 'Synthetic', 'label': 'Synthetic (DS74)',
            'history': [], 'approvals': [], 'history_truncated': False, 'approvals_truncated': False}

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
        if path == '/v1/tims/pb-compositions':
            rows = [self.detail(r['revision_id']) for r in self.compositions.values()
                    if (q.get('include_superseded') == 'true' or r['revision_id'] == self.current_for(r['fraction_id']))
                    and (not q.get('sample_id') or self.fraction_contexts[r['fraction_id']]['sample']['id'] == q['sample_id'])
                    and (not q.get('fraction_id') or r['fraction_id'] == q['fraction_id'])]
            # CompositionOut omits the detail/history fields; real list is unwrapped.
            rows = [{k: v for k, v in r.items() if k not in ('evidence', 'parent_revision_id', 'history',
                'approvals', 'history_truncated', 'approvals_truncated')} for r in rows]
            return self.paged(rows, q, descending=True)
        if path.startswith('/v1/tims/pb-compositions/'):
            pk = path.split('/')[-1]
            return Response(200, {}, self.detail(pk)) if pk in self.compositions else self.error(404, 'not_found')
        return None

    def handle(self, method, url, headers, body):
        if urlsplit(url).path.endswith('/pb-composition-revisions') and self.drop_revision:
            self.drop_revision = False
            response = super().handle(method, url, headers, body)
            assert response.status == 201
            raise ConnectionFailed('Synthetic committed revision reply lost')
        return super().handle(method, url, headers, body)

    def route(self, method, path, q, headers, body, data):
        if path == 'pb-composition-revisions' and method == 'POST':
            if self.fail_revision:
                self.fail_revision = False
                return self.error(503, 'synthetic_retry')
            # pb_composition_logic.validate_revision and publish_composition handler.
            try:
                if data['scheme'] not in ('hamelin_linear_2025', 'rudge_exponential'):
                    raise ValueError
                if any(type(data[k]) is not float or not np.isfinite(data[k]) or data[k] <= 0
                       for k in ('r64', 'r74', 'r84')):
                    raise ValueError
                if data['canonical_hash'] != sha256(canonical_json(data['canonical_row'])):
                    return self.error(422, 'sha256_mismatch')
                for name in ('cov', 'cov_alt'):
                    if data.get(name) is None and name == 'cov_alt':
                        continue
                    cov = np.array(data[name])
                    if cov.shape != (3, 3) or not np.all(np.isfinite(cov)) or not np.array_equal(cov, cov.T):
                        raise ValueError
                    np.linalg.cholesky(cov)
                for name in ('r64', 'r74', 'r84', 'cov'):
                    if name in data['canonical_row'] and data['canonical_row'][name] != data[name]:
                        raise ValueError
                fraction = self.fraction_contexts[data['fraction_id']]
                if fraction['run_kind'] != 'pb_composition':
                    raise ValueError
                version = self.versions[data['spike_version_id']]
                if (version['lab_id'] not in (None, fraction['lab_id'])
                        or data['method'] == 'ds74_double_spike' and version['spike_type'] != '74'):
                    raise ValueError
                if data['spike_content_hash'] != version['content_sha256']:
                    return self.error(422, 'sha256_mismatch')
                for role in ('ic', 'ds'):
                    acquisition = self.acquisitions[data['evidence'][role + '_acquisition_id']]
                    if (acquisition['fraction_id'] != data['fraction_id'] or acquisition['element'] != 'Pb'
                            or acquisition['role'] != 'pb_' + role or acquisition['lab_id'] != fraction['lab_id']):
                        raise ValueError
                if self.parameters[data['parameter_set_id']]['lab_id'] != fraction['lab_id']:
                    raise ValueError
                if data.get('parent_revision_id') and self.compositions[data['parent_revision_id']]['fraction_id'] != data['fraction_id']:
                    raise ValueError
                canonical_json(data)
            except (KeyError, ValueError, TypeError, np.linalg.LinAlgError):
                return self.error(422, 'validation_failed')
            for revision in self.compositions.values():
                if revision['fraction_id'] == data['fraction_id'] and revision['canonical_hash'] == data['canonical_hash']:
                    if any(revision.get(k) != v for k, v in data.items()):
                        return self.error(409, 'revision_conflict')
                    return Response(200, {}, self.detail(revision['revision_id']))
            revision = {'parent_revision_id': None, 'reported': {}, 'diagnostics': {},
                        'revision_id': self.new_id(), **data}
            self.compositions[revision['revision_id']] = revision
            return Response(201, {}, self.detail(revision['revision_id']))
        if path.endswith('/pb-composition-current') and method == 'POST':
            fraction_id = path.split('/')[1]
            fraction = self.fraction_contexts.get(fraction_id)
            if not fraction:
                return self.error(404, 'not_found')
            approval_key = (fraction['lab_id'], self.author, data['idempotency_key'])
            request_body = {'fraction_id': fraction_id, **data}
            if approval_key in self.pb_approvals:
                old_body, response = self.pb_approvals[approval_key]
                return (deepcopy(response) if old_body == request_body
                        else self.error(409, 'idempotency_conflict'))
            revision = self.compositions.get(data['revision_id'])
            if not revision or revision['fraction_id'] != path.split('/')[1]:
                return self.error(404, 'not_found')
            if data['canonical_hash'] != revision['canonical_hash']:
                return self.error(422, 'sha256_mismatch')
            if data['expected_current_id'] != self.current_for(fraction_id):
                return self.error(409, 'current_conflict', current_id=self.current_for(fraction_id))
            self.pb_currents[fraction_id] = revision['revision_id']
            if fraction_id == FRACTION:
                self.pb_current = revision['revision_id']
            response = Response(200, {}, self.detail(revision['revision_id']))
            self.pb_approvals[approval_key] = (deepcopy(request_body), deepcopy(response))
            return response
        return super().route(method, path, q, headers, body, data)


@pytest.fixture
def setup(tmp_path):
    server = PbServer()
    client = Client('https://synthetic.invalid', cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    client.use_token()
    session = session_pair(tmp_path)
    return client, server, session


@pytest.mark.parametrize('scheme', ['hamelin_linear_2025', 'rudge_exponential'])
def test_full_publication_covariances_roles_hashes_and_replay(setup, scheme):
    client, server, session = setup
    session.settings['scheme'] = scheme
    pair = session.pairs[0]
    key = prepare_publication(client, session, pair, server.pb_fraction)
    outcome = send_publication(client, key)
    assert outcome['current']['revision_id'] == server.pb_current
    assert len(server.acquisitions) == 2 and len(server.compositions) == 1
    revision = next(iter(server.compositions.values()))
    result = session.result(pair)
    assert revision['cov'] == result.covariance.tolist()
    assert revision['cov_alt'] == (result.VN if scheme == 'hamelin_linear_2025' else result.Vu).tolist()
    assert revision['reported']['r64_2s'] == result.sigma2[0]
    assert revision['diagnostics']['lambda'] == result.inversion.lambda_
    assert send_publication(client, key) == outcome
    assert len(server.compositions) == 1


def test_failed_step_retry_after_originals_moved_and_state_changed(setup):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    pinned = deepcopy(client.reduction_journal().get(key)['body'])
    server.fail_revision = True
    with pytest.raises(PbPublicationError, match='Save Pb composition revision') as error:
        send_publication(client, key)
    assert error.value.metadata['intent_key'] == key
    assert len(server.acquisitions) == 2 and server.pb_current is None
    assert not server.compositions
    for run in session.runs.values():
        from pathlib import Path
        Path(run.path).unlink()
        run.mask['5'] = False
    session.settings['scheme'] = 'rudge_exponential'
    send_publication(client, key)
    assert len(server.acquisitions) == 2
    revision = next(iter(server.compositions.values()))
    assert revision['scheme'] == pinned['scheme']
    assert revision['canonical_hash'] == pinned['canonical_hash']


def test_409_preserves_revision_and_never_overwrites_new_current(setup):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    server.pb_current = '00000000-0000-0000-0000-000000000099'
    with pytest.raises(PbPublicationError) as error:
        send_publication(client, key)
    assert error.value.status == 409
    assert error.value.metadata['current_id'] == server.pb_current
    assert error.value.metadata['step'] == 'Make Pb composition current'
    assert len(server.compositions) == 1
    with pytest.raises(PbPublicationError):
        send_publication(client, key)
    assert server.pb_current.endswith('0099') and len(server.compositions) == 1


def test_lost_reply_and_restart_reuse_request_keys(setup, tmp_path):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    server.drop_revision = True
    with pytest.raises(PbPublicationError):
        send_publication(client, key)
    restarted = Client(client.server, cache_dir=tmp_path/'cache', transport=server, token_store=Tokens())
    restarted.use_token()
    send_publication(restarted, key)
    assert len(server.compositions) == 1 and len(server.acquisitions) == 2


def test_creation_confirmation_ordinal_and_spike_filter(setup):
    client, server, _session = setup
    payload = fraction_payload(SAMPLE, 'l3', 'apatite', 'leachate', 'L3')
    assert payload['leach_step_ordinal'] == 3 and payload['run_kind'] == 'pb_composition'
    with pytest.raises(ValueError, match='Confirm'):
        create_fraction(client, payload)
    assert not server.created_fractions
    assert create_fraction(client, payload, confirmed=True)['sample']['id'] == SAMPLE
    create_fraction(client, payload, confirmed=True)
    assert len(server.created_fractions) == 1
    choices = spike_versions(client, LAB)
    assert len(choices) == 1 and choices[0]['current']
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
    assert next(iter(server.compositions.values()))['fraction_id'] == fraction['id']
    document = session.to_dict()
    document['runs'][0]['data']['intensities']['Pb208 S1 int'][0] *= 2
    from rawtims.pbcomp.session import CompositionSession
    tampered = CompositionSession.from_dict(document)
    with pytest.raises(ValueError, match='arrays differ'):
        prepare_publication(client, tampered, tampered.pairs[0], {**fraction, 'lab_id': LAB})


@pytest.mark.parametrize('endpoint', ['uploads', 'acquisitions', 'parameter-sets',
                                     'pb-composition-revisions', 'pb-composition-current', '/v1/fractions',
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
    assert parameters['schema_name'] == 'pbcomp' and parameters['schema_version'] == '1'
    payload = {k: parameters[k] for k in ('lab_id', 'schema_name', 'schema_version', 'canonical_json', 'sha256')}
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', 'parameter-sets', payload={**payload, 'schema_version': 1})
    assert error.value.status == 422


def test_spike_nested_details_filter_cache_and_current(setup):
    client, server, _session = setup
    old, foreign, withdrawn = [str(UUID(int=i)) for i in (75, 76, 77)]
    sub = server.spikes[0]['subfractions'][0]
    sub['versions'].insert(0, {**sub['versions'][0], 'id': old, 'version': 'v0', 'status': 'superseded'})
    sub['versions'].append({**sub['versions'][-1], 'id': withdrawn, 'status': 'withdrawn'})
    server.versions[old] = {**server.versions[VERSION74], 'id': old, 'version': 'v0', 'is_current': False}
    server.spikes[0]['subfractions'].append({**sub, 'lab_id': str(UUID(int=88)),
        'versions': [{**sub['versions'][-1], 'id': foreign, 'status': 'current'}]})
    server.page_size = 1
    choices = spike_versions(client, LAB)
    assert [c['version_id'] for c in choices] == [old, VERSION74]
    assert [c['current'] for c in choices] == [False, True]
    assert all(c['content_hash'] == 'a'*64 and c['data']['ratios'] for c in choices)
    details = [r for r in server.requests if '/spikes/versions/' in r[1]]
    assert len(details) == 2 and all(not r[3].get('If-None-Match') for r in details)
    assert spike_versions(client, LAB) == choices
    details = [r for r in server.requests if '/spikes/versions/' in r[1]]
    assert len(details) == 4 and all(r[3].get('If-None-Match') for r in details[2:])
    assert 304 in server.responses


def test_spike_list_detail_hash_mismatch_refused(setup):
    client, server, _session = setup
    server.versions[VERSION74]['content_sha256'] = 'b'*64
    with pytest.raises(ValueError, match='changed while loading'):
        spike_versions(client, LAB)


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
    assert 'evidence' not in current
    detail = client._request('GET', 'tims/pb-compositions/' + current['revision_id']).payload
    assert detail['cov'] == session.result(session.pairs[0]).covariance.tolist()
    assert detail['content_hash'] == outcome['revision']['content_hash'] and detail['evidence']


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
    rows = api_list(client, 'tims/pb-compositions', sample_id=SAMPLE, include_superseded='true')
    assert [r['revision_id'] for r in rows] == ids[::-1]
    assert [r['is_current'] for r in rows] == [True, False, False]
    reads = [r for r in server.requests if r[1] == '/v1/tims/pb-compositions']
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


@pytest.mark.parametrize('fault', ['asymmetric', 'singular', 'alt_asymmetric', 'row_hash',
                                  'row_ratio', 'spike_hash', 'evidence_role', 'evidence_missing'])
def test_server_handler_rejects_invalid_revision(setup, fault):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    send_publication(client, key)
    body = deepcopy(next(iter(server.compositions.values())))
    body.pop('revision_id')
    if fault in ('asymmetric', 'alt_asymmetric'):
        body['cov_alt' if fault.startswith('alt') else 'cov'][0][1] += 1e-9
    elif fault == 'singular':
        body['cov'] = [[0.]*3 for _ in range(3)]
    elif fault == 'row_hash':
        body['canonical_hash'] = 'b'*64
    elif fault == 'row_ratio':
        body['canonical_row']['r64'] += 1
        body['canonical_hash'] = sha256(canonical_json(body['canonical_row']))
    elif fault == 'spike_hash':
        body['spike_content_hash'] = 'b'*64
    elif fault == 'evidence_role':
        body['evidence']['ic_acquisition_id'] = body['evidence']['ds_acquisition_id']
    else:
        body['evidence'].pop('ds_acquisition_id')
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', 'pb-composition-revisions', payload=body)
    assert error.value.status == 422 and len(server.compositions) == 1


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


@pytest.mark.parametrize('patch', [
    {'method': 'x'*101}, {'engine': ''}, {'engine_version': 'x'*201}, {'app_version': 'x'*201},
    {'scheme': 'invented'}, {'evidence': {}}, {'canonical_row': {}},
])
def test_revision_model_field_constraints(setup, patch):
    client, server, session = setup
    send_publication(client, prepare_publication(client, session, session.pairs[0], server.pb_fraction))
    body = {k: v for k, v in next(iter(server.compositions.values())).items() if k != 'revision_id'}
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', 'pb-composition-revisions', payload={**body, **patch})
    assert error.value.status == 422


@pytest.mark.parametrize('patch', [{'lab_id': str(UUID(int=99))}, {'spike_type': '202'}])
def test_revision_spike_lab_and_type_model_constraints(setup, patch):
    client, server, session = setup
    key = prepare_publication(client, session, session.pairs[0], server.pb_fraction)
    server.versions[VERSION74].update(patch)
    with pytest.raises(PbPublicationError) as error:
        send_publication(client, key)
    assert error.value.status == 422 and not server.compositions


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
    assert len(api_list(client, 'tims/pb-compositions', sample_id=SAMPLE)) == 2
    payload = {'revision_id': first['revision']['revision_id'], 'canonical_hash': first['revision']['content_hash'],
               'expected_current_id': server.pb_current, 'idempotency_key': 'invented-approval'}
    path = f'fractions/{FRACTION}/pb-composition-current'
    saved = client._reduction('POST', path, payload=payload).payload
    server.pb_current = None
    assert client._reduction('POST', path, payload=payload).payload == saved
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', path, payload={**payload, 'expected_current_id': None})
    assert error.value.code == 'idempotency_conflict'
    with pytest.raises(DatabaseError) as error:
        client._reduction('POST', path, payload={**payload, 'idempotency_key': 'x'*201})
    assert error.value.status == 422
