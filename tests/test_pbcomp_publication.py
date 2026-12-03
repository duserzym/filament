"""Contract B end-to-end tests extending the existing in-process upbdb double."""
import json
from copy import deepcopy
from urllib.parse import urlsplit

import numpy as np
import pytest
from test_pbcomp_workflow import session_pair
from upbdb_fake import FRACTION, LAB, SAMPLE, FakeServer

from rawtims.upbdb import Client, ConnectionFailed, Response
from rawtims.upbdb_pbcomp import (
    PbPublicationError,
    api_list,
    create_fraction,
    fraction_payload,
    prepare_publication,
    send_publication,
    spike_versions,
)
from rawtims.upbdb_transfer import canonical_json, sha256


class Tokens:
    def get(self, _):
        return 'synthetic'
    def delete(self, _):
        pass


class PbServer(FakeServer):
    def __init__(self):
        super().__init__()
        self.compositions = {}
        self.pb_current = None
        self.fail_revision = False
        self.drop_revision = False
        self.pb_fraction = {'id': FRACTION, 'sample': SAMPLE, 'name': 'Synthetic L3',
                            'run_kind': 'pb_composition', 'lab_id': LAB}
        self.created_fractions = []

    def handle(self, method, url, headers, body):
        path = urlsplit(url).path
        if path == '/v1/samples':
            return Response(200, {}, [{'id': SAMPLE, 'name': 'Synthetic sample'}])
        if path == '/v1/fractions' and method == 'POST':
            data = json.loads(body)
            fraction = {'id': self.new_id(), **data}
            self.created_fractions.append(fraction)
            return Response(201, {}, fraction)
        if path == '/v1/tims/spikes':
            from pbcomp_synthetic import spike_dict
            ratios = spike_dict()['spike']['versions'][0]['ratios']
            return Response(200, {}, [{'id': 'synthetic', 'spike_type': '74', 'current_version_id': 'version74',
                'versions': [{'id': 'version74', 'version': 'v1', 'ratios': ratios, 'content_hash': 'a'*64}]},
                {'id': 'other', 'spike_type': '202'}])
        if path == '/v1/tims/pb-compositions':
            rows = [{'revision_id': self.pb_current, 'fraction_id': FRACTION, 'is_current': True}] if self.pb_current else []
            return Response(200, {}, rows)
        if path.endswith('/pb-composition-revisions') and self.drop_revision:
            self.drop_revision = False
            response = super().handle(method, url, headers, body)
            assert response.status == 201
            raise ConnectionFailed('Synthetic committed revision reply lost')
        return super().handle(method, url, headers, body)

    def route(self, method, path, q, headers, body, data):
        if path == 'pb-composition-revisions':
            if self.fail_revision:
                self.fail_revision = False
                return self.error(503, 'synthetic_retry')
            assert data['method'] == 'ds74_double_spike'
            assert data['canonical_hash'] == sha256(canonical_json(data['canonical_row']))
            np.linalg.cholesky(data['cov'])
            assert np.allclose(data['cov'], np.array(data['cov']).T)
            for role in ('ic', 'ds'):
                acquisition = self.acquisitions[data['evidence'][role + '_acquisition_id']]
                assert acquisition['fraction_id'] == data['fraction_id']
                assert acquisition['element'] == 'Pb' and acquisition['role'] == 'pb_' + role
                assert acquisition['files'][0]['sha256'] == data['evidence'][role]['sha256']
                assert data['evidence'][role]['N1'] >= data['evidence'][role]['N2'] >= 2
            parameters = self.parameters[data['parameter_set_id']]
            assert parameters['schema_name'] == 'pbcomp' and parameters['schema_version'] == 1
            revision = {'revision_id': self.new_id(), **data}
            self.compositions[revision['revision_id']] = revision
            return Response(201, {}, revision)
        if path.endswith('/pb-composition-current'):
            if data['expected_current_id'] != self.pb_current:
                return self.error(409, 'current_conflict', current_id=self.pb_current)
            assert data['idempotency_key'] == headers['Idempotency-Key']
            revision = self.compositions[data['revision_id']]
            assert data['canonical_hash'] == revision['canonical_hash']
            self.pb_current = revision['revision_id']
            return Response(200, {}, {'revision_id': self.pb_current})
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
    payload = fraction_payload(SAMPLE, 'Invented L3', 'apatite', 'leachate', 'L3')
    assert payload['leach_step_ordinal'] == 3 and payload['run_kind'] == 'pb_composition'
    with pytest.raises(ValueError, match='Confirm'):
        create_fraction(client, payload)
    assert not server.created_fractions
    assert create_fraction(client, payload, confirmed=True)['sample'] == SAMPLE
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
    fraction = create_fraction(client, fraction_payload(SAMPLE, 'Invented L4', 'apatite', 'leachate', 'L4'), confirmed=True)
    key = prepare_publication(client, session, session.pairs[0], {**fraction, 'lab_id': LAB})
    send_publication(client, key)
    assert next(iter(server.compositions.values()))['fraction_id'] == fraction['id']
    document = session.to_dict()
    document['runs'][0]['data']['intensities']['Pb208 S1 int'][0] *= 2
    from rawtims.pbcomp.session import CompositionSession
    tampered = CompositionSession.from_dict(document)
    with pytest.raises(ValueError, match='arrays differ'):
        prepare_publication(client, tampered, tampered.pairs[0], {**fraction, 'lab_id': LAB})
