"""Synthetic in-process TIMS server. Rejects incorrect canonical text and hashes."""
import json
import math
import re
from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from threading import RLock
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from rawtims.upbdb import ConnectionFailed, Response
from rawtims.upbdb_transfer import canonical_json, parse_canonical, sha256

LAB, AUTHOR, FRACTION, SAMPLE, BATCH = [str(UUID(int=i)) for i in range(1, 6)]

# Independent copies of c765b67 model rules (full_clean runs after schemas).
FRACTION_NAME = r'[a-z]{1,3}[0-9]{1,3}[a-z]?'
MINERAL_LETTERS = dict(zip(
    ('zircon', 'baddeleyite', 'titanite', 'rutile', 'apatite', 'monazite', 'xenotime', 'other',
     'k_feldspar', 'plagioclase', 'galena'), 'zbtramxokpg', strict=True))
SAMPLE_LENGTHS = {
    **dict.fromkeys(('name', 'size', 'size_unit', 'country', 'state_province', 'county', 'city',
                     'physiographic_feature', 'collection_method'), 255),
    **dict.fromkeys(('object_type', 'location_method', 'continent', 'material', 'sub_object_type', 'epoch'), 100),
    **dict.fromkeys(('locality', 'field_name', 'expedition'), 300),
    **dict.fromkeys(('classification', 'collector_name', 'current_archive', 'current_archive_contact',
                     'original_archive', 'original_archive_contact'), 200),
    **dict.fromkeys(('geological_age', 'geological_unit', 'purpose', 'related_url'), 500),
    'age_unit': 64, 'igsn': 32, 'parent_igsn': 32, 'collection_date_precision': 8,
}


def text_error(data, lengths, required=()):
    return any((key in required and not data.get(key)) or
               (key in data and (not isinstance(data[key], str) or len(data[key]) > size))
               for key, size in lengths.items())


def sample_model_error(data):
    values = {k: v for k, v in data.items() if not (k == 'igsn' and v is None)}
    if text_error(values, SAMPLE_LENGTHS, ('name',)):
        return True
    if data.get('collection_date_precision', '') not in ('', 'day', 'month', 'year'):
        return True
    for field in ('aliases', 'further_material_types'):
        if field in data and (not isinstance(data[field], list) or any(
            not isinstance(v, str) or len(v) > 255 for v in data[field]
        )):
            return True
    for field in ('comment', 'locality_description', 'location_description', 'strat_height_note',
                  'lithology', 'interpreted_environment', 'collector_address'):
        if field in data and not isinstance(data[field], str):
            return True
    try:
        for field in ('age_min', 'age_max', 'elevation_m', 'strat_height_m'):
            if data.get(field) is not None and not math.isfinite(data[field]):
                return True
        if data.get('id') and UUID(data['id']).version != 7:
            return True
        if data.get('expected_updated_at') is not None:
            return True
        low, high = data.get('age_min'), data.get('age_max')
        if low is not None and high is not None and low > high:
            return True
        if (low is not None or high is not None) and not data.get('age_unit', '').strip():
            return True
        if bool(data.get('size', '').strip()) != bool(data.get('size_unit', '').strip()):
            return True
        dates = {k: date.fromisoformat(data[k]) for k in ('collection_date', 'sampling_end_date', 'release_date') if data.get(k)}
        if ('sampling_end_date' in dates and 'collection_date' in dates
                and dates['sampling_end_date'] < dates['collection_date']):
            return True
        for field, bound in (('latitude', 90), ('longitude', 180)):
            if data.get(field) is not None:
                value = Decimal(str(data[field]))
                if not -bound <= value <= bound or value.as_tuple().exponent < -6:
                    return True
        if data.get('collection_year') is not None and not 0 <= data['collection_year'] <= 32767:
            return True
        if data.get('related_url') and (urlsplit(data['related_url']).scheme not in ('http', 'https', 'ftp', 'ftps')
                                        or not urlsplit(data['related_url']).netloc):
            return True
    except (ValueError, TypeError, InvalidOperation):
        return True
    return False

# Copied from upbdb c765b67. Keep required and allowed fields independent of
# filament's payload builders so unknown/missing input cannot pass unnoticed.
INPUT_FIELDS = {
    # reduction_schemas.BlobUploadIn
    'uploads': ({'lab_id', 'sha256', 'size_bytes'}, {'lab_id', 'sha256', 'size_bytes'}),
    # reduction_schemas.AcquisitionIn
    'acquisitions': ({'lab_id', 'element', 'run_name'}, {
        'role', 'lab_id', 'fraction_id', 'element', 'barrel', 'position', 'run_name',
        'instrument', 'acquired_at', 'state', 'note', 'files', 'content_key'}),
    # reduction_schemas.ParameterIn (schema_version is a STRING; no name allow-list)
    'parameter-sets': ({'lab_id', 'schema_name', 'schema_version', 'canonical_json', 'sha256'},
                       {'lab_id', 'schema_name', 'schema_version', 'canonical_json', 'sha256'}),
    # tims.schemas.TimsFractionIn (sample_id also required by handler without sources)
    '/v1/fractions': ({'mineral'}, {
        'material', 'leach_step', 'leach_step_ordinal', 'run_kind', 'sample_weight_mg',
        'sample_weight_estimated', 'sample_id', 'mineral', 'lab_id', 'name', 'batch_id',
        'capsule_number', 'status', 'notes', 'sources'}),
    # tims.schemas.TimsSourceIn
    'source': (set(), {'loose_grain_id', 'grain_id', 'atlas_grain_id', 'spot_id',
                      'atlas_spot_id', 'is_fragment', 'fragment_note', 'note'}),
    # tims.schemas.TimsSolutionIn and TimsVersionIn (live-test provisioning).
    '/v1/tims/spikes': ({'lab_id', 'registry_id', 'name', 'spike_type', 'first_version'}, {
        'lab_id', 'registry_id', 'name', 'aliases', 'spike_type', 'isotopes', 'description', 'first_version'}),
    'spike-version': ({'version', 'composition'}, {'lab_id', 'subfraction', 'subfraction_name', 'version',
        'status', 'supersedes_id', 'calibrated', 'source', 'source_display', 'locator', 'notes', 'composition'}),
    # reduction_schemas.FileIn
    'file': ({'kind', 'original_name'}, {'kind', 'original_name', 'blob_id', 'bundle_id'}),
    # pb_composition_api.CompositionIn
    'pb-composition-revisions': ({
        'fraction_id', 'method', 'spike_version_id', 'spike_content_hash', 'scheme',
        'r64', 'r74', 'r84', 'cov', 'evidence', 'parameter_set_id', 'engine',
        'engine_version', 'app_version', 'canonical_row', 'canonical_hash'}, {
        'fraction_id', 'parent_revision_id', 'method', 'spike_version_id', 'spike_content_hash',
        'scheme', 'legacy_epsilon_mass', 'r64', 'r74', 'r84', 'cov', 'cov_alt', 'reported',
        'diagnostics', 'evidence', 'parameter_set_id', 'engine', 'engine_version',
        'app_version', 'canonical_row', 'canonical_hash', 'warnings', 'citation'}),
    # pb_composition_api.CompositionCurrentIn (expected_current_id required, nullable)
    'pb-composition-current': ({'revision_id', 'canonical_hash', 'expected_current_id', 'idempotency_key'},
                               {'revision_id', 'canonical_hash', 'expected_current_id', 'idempotency_key'}),
    # samples.api.SampleCreate inherits SamplePatch model fields.
    '/v1/samples': ({'name'}, {
        'name', 'id', 'project_id', 'expected_updated_at', 'object_type', 'age_min', 'age_max',
        'age_unit', 'size', 'size_unit', 'location_method', 'sampling_end_date', 'further_material_types', 'locality',
        'locality_description', 'continent', 'country', 'state_province', 'county', 'city', 'physiographic_feature',
        'location_description', 'parent_igsn', 'igsn', 'aliases', 'material', 'classification', 'field_name', 'sub_object_type',
        'geological_age', 'geological_unit', 'collection_method', 'purpose', 'latitude', 'longitude', 'elevation_m',
        'strat_height_m', 'strat_height_note', 'lithology', 'interpreted_environment', 'epoch', 'collector_name',
        'collector_address', 'collection_date', 'collection_date_precision', 'expedition', 'collection_year',
        'current_archive', 'current_archive_contact', 'original_archive', 'original_archive_contact', 'related_url',
        'release_date', 'comment',
    }),
}


# PbRatioIn/PbRatioCurrentIn, split contract v1. Pb run nesting is checked
# strictly by the wire normalizer; parity tests compare it with real schemas.
INPUT_FIELDS['pb-ratio-revisions'] = (
    {'fraction_id', 'parameter_set_id', 'engine', 'engine_version', 'app_version', 'ic', 'ds', 'canonical_row', 'canonical_hash'},
    {'fraction_id', 'parameter_set_id', 'engine', 'engine_version', 'app_version', 'ic', 'ds', 'canonical_row', 'canonical_hash', 'parent_revision_id', 'warnings'})
INPUT_FIELDS['pb-ratio-current'] = INPUT_FIELDS['pb-composition-current']


def input_error(schema, data):
    required, allowed = INPUT_FIELDS[schema]
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - allowed:
        return True
    uuid_fields = {'lab_id', 'fraction_id', 'sample_id', 'batch_id', 'spike_version_id',
                   'parameter_set_id', 'parent_revision_id', 'revision_id', 'expected_current_id',
                   'blob_id', 'bundle_id', 'project_id', 'id'}
    for key, value in data.items():
        if key in required and value is None and key != 'expected_current_id':
            return True
        if key in uuid_fields and value is not None:
            try:
                UUID(value)
            except (ValueError, TypeError, AttributeError):
                return True
        if (key in {'sha256', 'content_key', 'canonical_hash', 'spike_content_hash'} and value is not None
                and (not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value))):
            return True
    if schema == 'acquisitions':
        if (data['element'] not in ('Pb', 'U') or data.get('role') not in (None, 'pb_ic', 'pb_ds')
                or not isinstance(data['run_name'], str) or not 1 <= len(data['run_name']) <= 500
                or data.get('state', 'usable') not in ('usable', 'aborted-or-empty', 'superseded')
                or not isinstance(data.get('files', []), list) or len(data.get('files', [])) > 100):
            return True
        if (text_error(data, {'barrel': 100, 'position': 100, 'instrument': 200, 'note': 20000})
                or data.get('role') and data['element'] != 'Pb'):
            return True
        if data.get('acquired_at'):
            try:
                if datetime.fromisoformat(data['acquired_at']).utcoffset() is None:
                    return True
            except (TypeError, ValueError):
                return True
        return any(input_error('file', item) for item in data.get('files', []))
    if schema == 'file':
        return (data['kind'] not in ('raw', 'xls', 'trip') or not isinstance(data['original_name'], str)
                or not 1 <= len(data['original_name']) <= 500)
    if schema == 'parameter-sets':
        return text_error(data, {'schema_name': 200, 'schema_version': 100, 'canonical_json': 4_000_000},
                          ('schema_name', 'schema_version', 'canonical_json'))
    if schema == 'uploads':
        return type(data['size_bytes']) is not int or not 0 <= data['size_bytes'] <= 2**63 - 1
    if schema == '/v1/tims/spikes':
        return input_error('spike-version', data['first_version'])
    if schema == 'spike-version':
        return not isinstance(data['composition'], dict) or data.get('status', 'current') not in ('current', 'superseded', 'withdrawn')
    if schema == '/v1/fractions':
        if data.get('name') is not None and (not isinstance(data['name'], str)
                                            or not re.fullmatch(FRACTION_NAME, data['name'])):
            return True
        if data.get('leach_step') is not None and text_error(data, {'leach_step': 12}):
            return True
        ordinal = data.get('leach_step_ordinal')
        if ordinal is not None and (type(ordinal) is not int or not -2**31 <= ordinal < 2**31):
            return True
        if data.get('status', 'picked') not in ('picked', 'transferred', 'abraded', 'lost', 'dissolved_in_ca'):
            # A newly created fraction cannot yet have the required spike addition.
            return True
        if data.get('sample_weight_mg') is not None:
            try:
                weight = Decimal(str(data['sample_weight_mg']))
                if (not weight.is_finite() or not 0 < weight <= 1000
                        or weight.as_tuple().exponent < -6):
                    return True
            except (InvalidOperation, ValueError):
                return True
        return (data['mineral'] not in ('zircon', 'baddeleyite', 'titanite', 'rutile', 'apatite', 'monazite',
                'xenotime', 'other', 'k_feldspar', 'plagioclase', 'galena')
                or data.get('run_kind') not in (None, 'sample', 'lab_blank', 'tims_only', 'unknown', 'pb_composition')
                or data.get('material') not in (None, 'leachate', 'residue', 'whole_grain', 'feldspar', 'galena', 'whole_rock', 'other')
                or not isinstance(data.get('notes', ''), str)
                or any(input_error('source', item) for item in data.get('sources', [])))
    if schema == '/v1/samples':
        return sample_model_error(data)
    if schema == 'pb-composition-revisions':
        return (text_error(data, {'method': 100, 'engine': 200, 'engine_version': 200, 'app_version': 200},
                           ('method', 'engine', 'engine_version', 'app_version'))
                or any(not isinstance(data.get(k, {}), dict) for k in ('reported', 'diagnostics', 'evidence', 'canonical_row'))
                or not data['evidence'] or not data['canonical_row']
                or not isinstance(data.get('warnings', []), list) or len(data.get('warnings', [])) > 1000
                or data.get('citation') is not None and not isinstance(data['citation'], str))
    if schema in ('pb-composition-current', 'pb-ratio-current'):
        return text_error(data, {'idempotency_key': 200}, ('idempotency_key',))
    return False


class FakeServer:
    def __init__(self):
        self.counter = 100
        self.uploads, self.blobs, self.bundles, self.acquisitions, self.parameters, self.ratios = {}, {}, {}, {}, {}, {}
        self.current = None
        self.currents = {}
        self.date = None
        self.requests, self.idempotency = [], {}
        self.offline = self.drop_chunk = self.corrupt_download = self.drop_acquisition = False
        self.page_size = 500
        self.max_chunk = 8 * 1024 * 1024
        self.lock = RLock()
        self.accounts = {'synthetic': (AUTHOR, 'synthetic'), 'synthetic-other': (str(UUID(int=6)), 'synthetic-other')}
        self.sign_in_codes = {'synthetic-once'}
        self.dates = {}
        self.suggestions = {}
        self.bulk_max_bytes = 16777216
        self.bulk_defensive_limit = None
        self.responses = []
        spike_id, step_id = str(UUID(int=10)), str(UUID(int=11))
        self.fraction_contexts = {FRACTION: {'id': FRACTION, 'lab_id': LAB, 'name': 'z1',
            'sample': {'id': SAMPLE, 'name': 'SYNTHETIC'}, 'batch_id': BATCH,
            'sample_weight_mg': '0.012345', 'sample_weight_estimated': True,
            'capsule_label': 'SYN9', 'capsule_set_name': 'Synthetic capsules',
            'sources': [{'grain_id': str(UUID(int=12)), 'spot_id': str(UUID(int=13)), 'mount_name': 'Synthetic mount',
                         'grain_label': 'G1', 'spot_label': 'Spot 1', 'is_fragment': True, 'fragment_note': 'synthetic chip'}]}}
        self.batch_contexts = {BATCH: {'id': BATCH, 'lab_id': LAB, 'started_on': '2000-01-01',
            'steps': [{'id': str(UUID(int=14)), 'ordinal': 1, 'method_code': 'SP-TIMS-ANNEAL',
                       'parameters': {'temperature_c': 900, 'duration_h': 48}},
                      {'id': str(UUID(int=15)), 'ordinal': 2, 'method_code': 'SP-TIMS-CA',
                       'parameters': {'temperature_c': 190, 'duration_h': 12, 'acid': 'synthetic acid'}},
                      {'id': step_id, 'ordinal': 3, 'method_code': 'SP-TIMS-SPIKE', 'parameters': {}}],
            'fraction_step_records': [], 'spikes': [{'fraction_id': FRACTION, 'step_id': step_id,
                       'spike_version_id': spike_id, 'spike_weight_g': '0.000012345678901234567'}],
            'spike_versions': {spike_id: {'id': spike_id, 'registry_id': 'SYNTHETIC535', 'subfraction': 'master', 'version': 'v1'}}}}

    def new_id(self):
        self.counter += 1
        return str(UUID(int=self.counter))

    def record(self, body):
        return {'id': self.new_id(), 'lab_id': LAB, **body}

    def error(self, status, code, **kw):
        return Response(status, {}, {'code': code, 'detail': code, **kw})

    def __call__(self, method, url, headers, body):
        # Match a server transaction/response snapshot, including concurrent members.
        with self.lock:
            response = self.handle(method, url, headers, body)
            self.responses.append(response.status)
            return deepcopy(response)

    def handle(self, method, url, headers, body):
        if self.offline:
            raise ConnectionFailed('Synthetic offline')
        path = urlsplit(url).path
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.requests.append((method, path, query, headers, body))
        if path == '/v1/auth/exchange':
            assert method == 'POST' and 'Authorization' not in headers
            assert headers['Content-Type'] == 'application/json'
            data = json.loads(body)
            # accounts.api.ExchangeIn: code required; scope/device_name optional;
            # unlike TIMS inputs, this schema ignores unknown fields.
            if not isinstance(data, dict) or not isinstance(data.get('code'), str):
                return self.error(422, 'validation_failed')
            if data['code'] not in self.sign_in_codes:
                return self.error(401, 'unauthenticated', detail='Sign-in link expired; please try again')
            self.sign_in_codes.remove(data['code'])
            return Response(200, {}, {'token': 'synthetic', 'account': {'id': AUTHOR, 'username': 'synthetic'},
                                     'scopes': ['read', 'write']})
        token = headers['Authorization'].removeprefix('Bearer ')
        self.author, username = self.accounts[token]
        if path == '/v1/accounts/me':
            return Response(200, {}, {'id': self.author, 'username': username})
        if path == '/v1/auth/logout':
            return Response(200, {}, {})
        data = json.loads(body) if body and headers.get('Content-Type') == 'application/json' else None
        schema = path.removeprefix('/v1/tims/reduction/')
        if schema.endswith('/pb-ratio-current'):
            schema = 'pb-ratio-current'
        if schema.endswith('/pb-composition-current'):
            schema = 'pb-composition-current'
        if method == 'POST' and schema in INPUT_FIELDS and input_error(schema, data):
            return self.error(422, 'validation_failed')
        external_key = ('external', self.author, method, path, headers.get('Idempotency-Key'))
        if method == 'POST' and external_key[-1] and external_key in self.idempotency:
            old_body, response = self.idempotency[external_key]
            return deepcopy(response) if body == old_body else self.error(409, 'idempotency_key_reused')
        external = self.external_route(method, path, query, headers, body, data)
        if external is not None:
            if method == 'POST' and external_key[-1] and external.status < 300:
                self.idempotency[external_key] = (body, deepcopy(external))
            return external
        if path.startswith('/v1/tims/batches/') or path == '/v1/fractions':
            if path == '/v1/fractions':
                rows = [f for f in self.fraction_contexts.values()
                        if (query.get('include_retired') == 'true' or not f.get('retired_at'))
                        and (not query.get('sample') or f['sample']['id'] == query['sample'])]
                response = self.paged(rows, query)
            else:
                batch = self.batch_contexts.get(path.split('/')[-1])
                if not batch:
                    return self.error(404, 'not_found')
                response = Response(200, {}, {**batch, 'fractions': [f for f in self.fraction_contexts.values() if f.get('batch_id') == batch['id']]})
            etag = '"' + sha256(canonical_json({'payload': response.payload})) + '"'
            return Response(304, {'ETag': etag}, None) if headers.get('If-None-Match') == etag else Response(200, {**response.headers, 'ETag': etag}, response.payload)
        path = path.removeprefix('/v1/tims/reduction/')
        readonly_post = method == 'POST' and path in ('suggest-links', 'ratio-revisions/details', 'date-revisions/details')
        key = (self.author, method, path, headers.get('Idempotency-Key'))
        if not readonly_post and key[-1] and key in self.idempotency:
            old_body, response = self.idempotency[key]
            if body != old_body:
                return self.error(409, 'idempotency_conflict' if path.endswith('/pb-ratio-current') else 'idempotency_key_reused')
            return response
        response = self.route(method, path, query, headers, body, data)
        if readonly_post and response.status == 200:
            etag = '"' + sha256(canonical_json({'selection': data, 'payload': response.payload})) + '"'
            response = Response(304, {'ETag': etag}, None) if headers.get('If-None-Match') == etag else Response(200, {'ETag': etag}, response.payload)
        if not readonly_post and key[-1] and response.status < 300:
            self.idempotency[key] = (body, deepcopy(response))
        if self.drop_acquisition and method == 'POST' and path == 'acquisitions':
            self.drop_acquisition = False
            raise ConnectionFailed('Acquisition committed; reply lost')
        return response

    def paged(self, items, query, *, wrapper=None, descending=False):
        items = sorted(items, key=lambda i: i.get('id') or i.get('revision_id') or i.get('fraction_id'), reverse=descending)
        after = query.get('after', '')
        if after:
            items = [i for i in items if ((i.get('id') or i.get('revision_id') or i.get('fraction_id')) < after
                                        if descending else (i.get('id') or i.get('revision_id') or i.get('fraction_id')) > after)]
        limit = min(int(query.get('limit', 500)), self.page_size)
        page = items[:limit]
        headers = {'X-Next-Cursor': (page[-1].get('id') or page[-1].get('revision_id') or page[-1]['fraction_id'])} if len(items) > limit else {}
        return Response(200, headers, {**wrapper, 'candidates': page} if wrapper else page)

    def external_route(self, method, path, query, headers, body, data):
        return None

    def route(self, method, path, q, headers, body, data):
        if path == 'uploads' and method == 'POST':
            for b in self.blobs.values():
                if b['sha256'] == data['sha256'] and b['lab_id'] == data['lab_id']:
                    if b['size_bytes'] != data['size_bytes']:
                        return self.error(422, 'sha256_mismatch')
                    return Response(200, {}, {'blob_id': b['id'], 'sha256': b['sha256'], 'size_bytes': b['size_bytes']})
            r = self.record({**data, 'received_bytes': 0, 'blob_id': None})
            self.uploads[r['id']] = {**r, 'bytes': b'', 'state': 'open'}
            return Response(201, {}, r)
        if path.startswith('uploads/'):
            parts = path.split('/')
            upload = self.uploads[parts[1]]
            if method == 'GET':
                return Response(200, {}, {k: v for k, v in upload.items() if k != 'bytes'})
            if len(body) > self.max_chunk:
                return self.error(413, 'too_large')
            if upload['size_bytes']:
                match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', headers['Content-Range'])
                assert match
                start, end, total = map(int, match.groups())
                assert total == upload['size_bytes'] and end - start + 1 == len(body)
                if start > upload['received_bytes']:
                    return self.error(409, 'invalid_range')
                existing = upload['bytes'][start:start + len(body)]
                assert body.startswith(existing)
                upload['bytes'] = upload['bytes'][:start] + body
            else:
                assert body == b'' and 'Content-Range' not in headers
            upload['received_bytes'] = len(upload['bytes'])
            if upload['received_bytes'] == upload['size_bytes']:
                assert sha256(upload['bytes']) == upload['sha256']
                blob = self.record({k: upload[k] for k in ('lab_id', 'sha256', 'size_bytes', 'bytes')})
                self.blobs[blob['id']] = blob
                upload.update(blob_id=blob['id'], state='complete')
                result = Response(201, {}, {k: upload[k] for k in ('blob_id', 'sha256', 'size_bytes')})
            else:
                result = Response(308, {'Range': f"bytes=0-{upload['received_bytes']-1}"}, {k: v for k, v in upload.items() if k != 'bytes'})
            if self.drop_chunk:
                self.drop_chunk = False
                raise ConnectionFailed('Chunk retained; reply lost')
            return result
        if path.startswith('blobs/'):
            parts = path.split('/')
            blob = self.blobs[parts[1]]
            if len(parts) == 3:
                return Response(200, {'X-Content-SHA256': blob['sha256']}, blob['bytes'] + (b'corrupt' if self.corrupt_download else b''))
            return Response(200, {}, {k: v for k, v in blob.items() if k != 'bytes'})
        if path == 'bundles' and method == 'POST':
            manifest = parse_canonical(data['canonical_manifest'])
            assert sha256(data['canonical_manifest']) == data['sha256']
            for b in self.bundles.values():
                if b['sha256'] == data['sha256'] and b['lab_id'] == data['lab_id']:
                    return Response(200, {}, b)
            entries = []
            for f in manifest['files']:
                blob = next(b for b in self.blobs.values() if b['sha256'] == f['sha256'] and b['lab_id'] == data['lab_id'])
                assert blob['size_bytes'] == f['size_bytes']
                entries.append({'id': self.new_id(), 'blob_id': blob['id'], **f})
            b = self.record({**data, 'members': entries})
            self.bundles[b['id']] = b
            return Response(201, {}, b)
        if path.startswith('bundles/'):
            parts = path.split('/')
            b = self.bundles[parts[1]]
            return self.paged(b['members'], q) if len(parts) == 3 else Response(200, {}, b)
        if path == 'acquisitions' and method == 'POST':
            files = []
            for f in data.get('files', []):
                if ((f['kind'] == 'raw' and (not f.get('bundle_id') or f.get('blob_id')))
                        or (f['kind'] != 'raw' and (not f.get('blob_id') or f.get('bundle_id')))):
                    return self.error(422, 'validation_failed')
                refs = self.bundles if f['kind'] == 'raw' else self.blobs
                ref = refs.get(f['bundle_id'] if f['kind'] == 'raw' else f['blob_id'])
                if not ref or ref['lab_id'] != data['lab_id']:
                    return self.error(422, 'invalid_reference')
                files.append(dict(f, id=self.new_id(), sha256=ref['sha256'], size_bytes=ref.get('size_bytes', 0)))
            content_key = data.get('content_key')
            if content_key is not None:
                identities = sorted(({'kind': f['kind'], 'sha256': f['sha256']} for f in files),
                                    key=lambda f: (f['kind'], f['sha256']))
                # Independent reference array encoder, retaining duplicate identities.
                text = json.dumps(identities, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
                if not files or sha256(text) != content_key:
                    return self.error(422, 'sha256_mismatch')
                for a in self.acquisitions.values():
                    if a['lab_id'] == data['lab_id'] and a.get('content_key') == content_key:
                        return Response(200, {}, a)
            if data.get('fraction_id'):
                fraction = self.fraction_contexts.get(data['fraction_id'])
                if not fraction or fraction['lab_id'] != data['lab_id']:
                    return self.error(404, 'not_found')
            a = self.record({'fraction_id': None, 'state': 'usable', 'note': '', **data,
                             'files': files, 'content_key': content_key, 'created_by': self.author})
            self.acquisitions[a['id']] = a
            return Response(201, {}, a)
        if path == 'acquisitions':
            items = [a for a in self.acquisitions.values()
                     if (not q.get('lab_id') or a['lab_id'] == q['lab_id'])
                     and (not q.get('fraction_id') or a['fraction_id'] == q['fraction_id'])
                     and ('unlinked' not in q or (a.get('fraction_id') is None) == (q['unlinked'] == 'true'))
                     and (not q.get('element') or a['element'] == q['element'])
                     and (not q.get('sha256') or any(f['sha256'] == q['sha256'] for f in a['files']))]
            return self.paged(items, q)
        if path.startswith('acquisitions/'):
            parts = path.split('/')
            a = self.acquisitions[parts[1]]
            if method == 'GET':
                return Response(200, {}, a)
            field = 'fraction_id' if parts[-1] == 'link' else 'state'
            if data['expected_' + field] != a[field]:
                return self.error(409, 'current_conflict')
            a[field] = data[field]
            return Response(200, {}, a)
        if path == 'suggest-links':
            if method == 'POST':
                assert 1 <= len(data['names']) <= 500
                assert all(isinstance(name, str) and 1 <= len(name) <= 500 for name in data['names'])
                results = []
                for name in data['names']:
                    page = self.route('GET', path, {'name': name, 'limit': '10'}, headers, None, None)
                    results.append({**page.payload, 'truncated': bool(page.headers.get('X-Next-Cursor'))})
                return Response(200, {}, results)
            if q['name'] in self.suggestions:
                suggestion = self.suggestions[q['name']]
                response = self.paged(suggestion['candidates'], q, wrapper=suggestion)
                return Response(200, response.headers, {**response.payload, 'truncated': bool(response.headers.get('X-Next-Cursor'))})
            # Synthetic catalog: names are deterministic test specimens, never real lab data.
            element = 'Pb' if 'Pb' in q['name'] else 'U'
            candidates = [{'fraction_id': FRACTION, 'sample_id': SAMPLE, 'sample_name': 'SYNTHETIC', 'fraction_name': 'z1'}]
            wrapper = {'parsed': {'barrel': 'B0001', 'position': 'F01', 'sample_token': 'SYNTHETIC',
                                   'fraction_label': 'z1', 'element': element}, 'match_status': 'unique'}
            response = self.paged(candidates, q, wrapper=wrapper)
            return Response(200, response.headers, {**response.payload, 'truncated': bool(response.headers.get('X-Next-Cursor'))})
        if path == 'parameter-sets' and method == 'POST':
            try:
                parse_canonical(data['canonical_json'])
            except (ValueError, TypeError):
                return self.error(422, 'validation_failed')
            if data['sha256'] != sha256(data['canonical_json']):
                return self.error(422, 'sha256_mismatch')
            for p in self.parameters.values():
                if all(p[k] == data[k] for k in ('lab_id', 'schema_name', 'schema_version', 'sha256')):
                    return Response(200, {}, p)
            p = self.record(data)
            self.parameters[p['id']] = p
            return Response(201, {}, p)
        if path.startswith('parameter-sets/'):
            return Response(200, {}, self.parameters[path.split('/')[1]])
        if path == 'ratio-revisions' and method == 'POST':
            outer = {k: v for k, v in data.items() if k != 'revision_hash'}
            outer.setdefault('warnings', [])
            assert data['revision_hash'] == sha256(canonical_json(outer)), 'Revision envelope hash differs'
            row = parse_canonical(data['canonical_row'])
            assert data['row_hash'] == sha256(data['canonical_row'])
            context = self.fraction_contexts[data['fraction_id']]
            assert row['Contract'] == 'idtims-fractions/1'
            assert row['Fraction ID'] == context['name'] and row['Fraction UID'] == context['id']
            assert data['parameters_id'] in self.parameters and data['session_blob_id'] in self.blobs
            assert data['author_id'] == AUTHOR
            roles = set()
            for e in data['evidence']:
                a = next(a for a in self.acquisitions.values() if any(f['id'] == e['file_id'] for f in a['files']))
                assert a['fraction_id'] == data['fraction_id'] and a['element'] == e['role']
                roles.add(e['role'])
            required = {'Pb': ('206Pb/204Pb', '206Pb/207Pb', '206Pb/205Pb', '207Pb/205Pb', '204Pb/205Pb', '208Pb/205Pb'),
                        'U': ('238U/235U', '233U/235U', '238U/233U')}
            assert roles
            for element in roles:
                for r in required[element]:
                    assert row[r + ' Mean'] is not None and row[r + ' % Standard Error'] >= 0
            for revision in self.ratios.values():
                if revision['revision_hash'] == data['revision_hash']:
                    return Response(200, {}, revision)
            r = self.record(data)
            self.ratios[r['id']] = r
            return Response(201, {}, r)
        if path in ('ratio-revisions/details', 'date-revisions/details'):
            assert method == 'POST' and 1 <= len(data['ids']) <= 200
            if self.bulk_defensive_limit is not None and len(set(data['ids'])) > self.bulk_defensive_limit:
                return self.error(413, 'too_large', max_response_bytes=self.bulk_max_bytes)
            revisions = self.ratios if path.startswith('ratio-') else self.dates
            result = {'items': [], 'missing_ids': [], 'remaining_ids': [], 'too_large_ids': [], 'partial': False,
                      'max_response_bytes': self.bulk_max_bytes}
            budget = self.bulk_max_bytes - 65536
            for item_id in dict.fromkeys(data['ids']):
                record = revisions.get(item_id)
                if record is None or record.get('hidden'):
                    result['missing_ids'].append(item_id)
                    continue
                text_bytes = sum(len(value.encode('utf-8')) * (2 if key == 'canonical_payload' else 1)
                                 for key, value in record.items() if isinstance(value, str) and key.startswith(('canonical_', 'settings_canonical_')))
                bound = 6 * text_bytes + 8192 * (1 + len(record.get('evidence', [])))
                if bound > self.bulk_max_bytes - 65536:
                    result['too_large_ids'].append(item_id)
                elif bound > budget:
                    result['remaining_ids'].append(item_id)
                else:
                    result['items'].append(record)
                    budget -= bound
            result['partial'] = any(result[k] for k in ('missing_ids', 'remaining_ids', 'too_large_ids'))
            if not result['items'] and result['too_large_ids']:
                result.pop('items')
                return self.error(413, 'too_large', **result)
            assert len(json.dumps(result, ensure_ascii=False).encode('utf-8')) <= self.bulk_max_bytes
            return Response(200, {}, result)
        if path.startswith(('ratio-revisions/', 'date-revisions/')):
            revisions = self.ratios if path.startswith('ratio-') else self.dates
            record = revisions.get(path.split('/')[1])
            return Response(200, {}, record) if record and not record.get('hidden') else self.error(404, 'not_found')
        if path == 'fractions':
            rows = []
            for fraction_id, context in self.fraction_contexts.items():
                if q.get('fraction_ids') and fraction_id not in q['fraction_ids'].split(','):
                    continue
                runs = [a for a in self.acquisitions.values() if a.get('fraction_id') == fraction_id]
                ratios = [r for r in self.ratios.values() if r['fraction_id'] == fraction_id]
                current = self.current if fraction_id == FRACTION else self.currents.get(fraction_id)
                date = self.date if fraction_id == FRACTION else None
                rows.append({'fraction_id': fraction_id, 'sample_id': context['sample']['id'],
                    'sample_name': context['sample']['name'], 'batch_id': context.get('batch_id'),
                    'name': context['name'], 'runs': runs[:100], 'runs_truncated': len(runs) > 100,
                    'current_ratio': self.ratios.get(current), 'current_date': date,
                    'latest_ratio': max(ratios, key=lambda r: r['id'], default=None),
                    'ratio_revision_count': len(ratios), 'date_stale': bool(date)})
            return self.paged(rows, q)
        if path.endswith('/current'):
            revision = self.ratios[data['revision_id']]
            assert data['revision_hash'] == revision['revision_hash']
            fraction_id = revision['fraction_id']
            current = self.current if fraction_id == FRACTION else self.currents.get(fraction_id)
            if current != data['expected_current_id'] or revision['parent_id'] != data['expected_parent_id']:
                return self.error(409, 'current_conflict', current_id=current, parent_id=revision['parent_id'])
            self.currents[fraction_id] = revision['id']
            if fraction_id == FRACTION:
                self.current = revision['id']
            return Response(200, {}, {'fraction_id': fraction_id, 'ratio_id': revision['id'], 'date_id': None,
                                         'date_stale': bool(self.date), 'revision_hash': revision['revision_hash']})
        raise AssertionError((method, path, q, data))
