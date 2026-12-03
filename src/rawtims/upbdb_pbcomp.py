"""DS74 publication using the shared authenticated transport and upload journal.

Intents snapshot both originals before sending. Retries replay a pinned result,
parameter set and expected-current pointer; a 409 always needs explicit reload.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlencode

import numpy as np

from .branding import VERSION
from .pbcomp import load_spike
from .pbcomp.result import ENGINE_VERSION
from .readers import read_phoenix_pb_composition
from .upbdb import DatabaseError
from .upbdb_transfer import (
    acquisition_content_key,
    canonical_json,
    file_digest,
    sha256,
    uid,
)


class PbPublicationError(DatabaseError):
    def __init__(self, step, key, error):
        super().__init__(f'{step} failed: {error}. Attachments and any saved draft are retained. Retry this saved publication.',
                         status=getattr(error, 'status', None), code=getattr(error, 'code', ''),
                         metadata={**getattr(error, 'metadata', {}), 'step': step, 'intent_key': key})


def api_list(client, endpoint, **params):
    """Account-scoped paged metadata outside the reduction prefix."""
    journal, rows, cursor, seen = client.reduction_journal(), [], None, set()
    while True:
        path = endpoint + '?' + urlencode({**params, 'limit': 100, **({'after': cursor} if cursor else {})})
        key = 'pbcomp-read:' + path
        previous = journal.get(key)
        page = client._get(path, previous)
        journal.put(key, page)
        data = page['payload']
        rows.extend(data if isinstance(data, list) else data['items'])
        cursor = page.get('next')
        if not cursor:
            return rows
        if cursor in seen:
            raise ValueError('Repeated database pagination cursor')
        seen.add(cursor)


def spike_versions(client, lab_id=None):
    choices = []
    journal = client.reduction_journal()
    offered = set()
    # The list endpoint has no lab_id filter. Subfractions carry ownership;
    # public calibrations remain available alongside the selected lab's.
    for spike in api_list(client, 'tims/spikes'):
        if str(spike.get('spike_type')) != '74':
            continue
        for sub in spike['subfractions']:
            if lab_id and sub.get('lab_id') not in (None, lab_id):
                continue
            for version in sub['versions']:
                if version.get('status') == 'withdrawn':
                    continue
                version_id = uid(version['id'])
                if version_id in offered:
                    continue
                offered.add(version_id)
                path = 'tims/spikes/versions/' + version_id
                key = 'pbcomp-read:' + path
                page = client._get(path, journal.get(key))
                journal.put(key, page)
                detail = page['payload']
                content_hash = detail['content_sha256']
                if (content_hash != version['content_sha256']
                        or not re.fullmatch('[0-9a-f]{64}', content_hash)):
                    raise ValueError('Spike calibration changed while loading; reload spike versions')
                data = {'spike_type': '74', 'id': detail['registry_id'],
                        'version': str(detail['version']), 'ratios': detail['composition']['ratios']}
                load_spike(data)  # No missing errors or inferred uncertainty.
                choices.append({'label': f"{spike['name']} / {sub['name'] or sub['sub_id']} / {data['version']}",
                                'data': data, 'version_id': version_id, 'content_hash': content_hash,
                                'current': bool(detail['is_current'])})
    return choices


FRACTION_NAME_PATTERN = r'[a-z]{1,3}[0-9]{1,3}[a-z]?'
FRACTION_NAME_HELP = 'Use 1–3 lowercase letters, 1–3 digits, and an optional final lowercase letter (e.g. l3 or l12a; at most 7 characters). Leave blank for a server-assigned name.'


def validate_fraction_name(name):
    if name is not None and not re.fullmatch(FRACTION_NAME_PATTERN, name):
        raise ValueError(FRACTION_NAME_HELP)


def suggested_fraction_name(leach_step, existing_names=()):
    """Only propose a valid, unused sample-local name; blank delegates to upbdb."""
    name = leach_step.strip().lower()
    if (re.fullmatch(FRACTION_NAME_PATTERN, name)
            and name not in {n.lower() for n in existing_names}):
        return name
    return ''


def fraction_payload(sample_id, name, mineral, material, leach_step, *, lab_id=None, notes=''):
    step = leach_step.strip() or None
    if step and len(step) > 12:
        raise ValueError('Leach step must be at most 12 characters')
    match = re.fullmatch(r'[Ll]([0-9]+)', step or '')
    ordinal = int(match[1]) if match else None
    if ordinal is not None and ordinal > 2**31 - 1:
        raise ValueError('Leach step ordinal must fit a 32-bit integer')
    name = name.strip() if name else None
    validate_fraction_name(name)
    return {'sample_id': uid(sample_id), **({'name': name} if name else {}), 'run_kind': 'pb_composition',
            'mineral': mineral, 'material': material, 'leach_step': step,
            'leach_step_ordinal': ordinal, 'notes': notes,
            **({'lab_id': uid(lab_id)} if lab_id else {})}


def create_fraction(client, payload, *, confirmed=False):
    if not confirmed:
        raise ValueError('Confirm creation of this Pb composition fraction first')
    validate_fraction_name(payload.get('name'))
    text = canonical_json(payload)
    journal = client.reduction_journal()
    key = 'pbcomp-fraction:' + sha256(text)
    if journal.get(key):
        return journal.get(key)
    wire_key = 'pbcomp-fraction-payload:' + sha256(text)
    wire = journal.get(wire_key)
    if wire is None:
        wire = dict(payload)
        if wire.get('name') and any(
            f['name'].lower() == wire['name'] for f in api_list(client, 'fractions', sample=wire['sample_id'])
        ):
            # upbdb serializes creation on the sample and allocates the next
            # mineral name when omitted. Pin these bytes even if its reply is lost.
            wire.pop('name')
        journal.put_if_absent(wire_key, wire)
        wire = journal.get(wire_key)
    result = client._request('POST', 'fractions', payload=wire,
                             headers={'Idempotency-Key': journal.reserve('request:' + key)}).payload
    journal.put(key, result)
    return result


def current_composition(client, sample_id, fraction_id):
    return next((r for r in api_list(client, 'tims/pb-compositions', sample_id=sample_id)
                 if r['fraction_id'] == fraction_id and r.get('is_current', True)), None)


def prepare_publication(client, session, pair, target):
    if not pair.confirmed:
        raise ValueError('Confirm the IC / DS pair before publication')
    if target.get('run_kind') != 'pb_composition':
        raise ValueError('Choose a pb_composition fraction')
    result = session.result(pair)
    for cov in (result.covariance, result.VN, result.Vu):
        if not np.all(np.isfinite(cov)) or not np.array_equal(cov, cov.T):
            raise ValueError('Publication requires a symmetric covariance')
        try:
            np.linalg.cholesky(cov)
        except np.linalg.LinAlgError as error:
            raise ValueError('Publication requires a positive definite covariance') from error
    spike = session.spikes[session.spike_index]
    version_id = uid(spike.get('version_id', ''))
    content_hash = spike.get('content_hash')
    if not content_hash or not re.fullmatch('[0-9a-f]{64}', content_hash):
        raise ValueError('Choose a database spike version with its content hash before publishing')
    data = result.to_dict()
    evidence = {}
    staged = {}
    for role, run_id in (('ic', pair.ic), ('ds', pair.ds)):
        run = session.runs[run_id]
        path = Path(run.path)
        if file_digest(path)[0] != run.data.sha256:
            raise ValueError(f'{path.name}: original bytes changed; reimport before publishing')
        reread = read_phoenix_pb_composition(path)
        if (not np.array_equal(reread.cycle_numbers, run.data.cycle_numbers)
                or any(not np.array_equal(reread.intensities[k], run.data.intensities[k]) for k in reread.intensities)):
            raise ValueError(f'{path.name}: saved arrays differ from the original; reimport before publishing')
        destination = client.reduction_root / 'pbcomp-evidence' / run.data.sha256
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Verified snapshot survives originals moving and later offline retries.
        original = path.read_bytes()
        if sha256(original) != run.data.sha256:
            raise ValueError(f'{path.name}: original changed during staging')
        destination.write_bytes(original)
        staged[role] = {'path': str(destination), 'name': path.name, 'sha256': run.data.sha256}
        evidence[role] = {k: data[role][k] for k in ('sha256', 'N1', 'N2', 'N3', 'mean_I208S1', 'means', 'se_pct')}
    reported = {name: float(result.ratios[i]) for name, i in (('r76', 4), ('r86', 5), ('r46', 3))}
    reported.update({name + '_2s': float(result.sigma2[i]) for name, i in (
        ('r64', 0), ('r74', 1), ('r84', 2), ('r76', 4), ('r86', 5), ('r46', 3))})
    reported.update({name: float(value) for name, value in zip(('rho64_74', 'rho64_84', 'rho76_86'), result.rhos)})
    inv = result.inversion
    row = {'sample': pair.sample, **dict(zip(('r64', 'r74', 'r84'), map(float, result.ratios[:3]))),
           'reported': reported, 'p': inv.p, 'eU': inv.eU, 'eM': inv.eM}
    body = {'fraction_id': uid(target['id']), 'parent_revision_id': target.get('expected_current_id'),
            'method': 'ds74_double_spike', 'spike_version_id': version_id, 'spike_content_hash': content_hash,
            'scheme': session.settings['scheme'], 'legacy_epsilon_mass': session.settings['legacy_epsilon_mass'],
            **{k: row[k] for k in ('r64', 'r74', 'r84')}, 'cov': result.covariance.tolist(),
            'cov_alt': (result.VN if session.settings['scheme'] == 'hamelin_linear_2025' else result.Vu).tolist(),
            'reported': reported, 'diagnostics': {'p': inv.p, 'lambda': inv.lambda_, 'alpha': inv.alpha,
                                               'beta': inv.beta, 'eps_u': inv.eU, 'eps_m': inv.eM},
            'evidence': evidence, 'engine': 'rawtims.pbcomp', 'engine_version': ENGINE_VERSION,
            'app_version': VERSION, 'canonical_row': row, 'canonical_hash': sha256(canonical_json(row)),
            'warnings': ['Spike proportion outside 0.05–0.95'] if not .05 <= inv.p <= .95 else [], 'citation': None}
    parameters = {**session.settings, 'spike_version_id': version_id,
                  'masks': {role: session.runs[run_id].mask for role, run_id in (('ic', pair.ic), ('ds', pair.ds))},
                  'history': {role: {'undo': session.runs[run_id].history, 'redo': session.runs[run_id].redo}
                              for role, run_id in (('ic', pair.ic), ('ds', pair.ds))}}
    spec = {'body': body, 'parameters': parameters, 'originals': staged, 'lab_id': uid(target['lab_id']),
            'expected_current_id': target.get('expected_current_id')}
    key = 'pbcomp-publication:' + sha256(canonical_json(spec))
    # JSON roundtrip detaches all mutable GUI state from the publication intent.
    client.reduction_journal().put_if_absent(key, json.loads(canonical_json(spec)))
    return key


def send_publication(client, key):
    journal = client.reduction_journal()
    spec = journal.get(key)
    if not spec:
        raise ValueError('Saved Pb composition publication not found')
    if spec.get('complete'):
        return spec['complete']
    body = json.loads(canonical_json(spec['body']))
    step = 'Attach IC original'
    try:
        for role in ('ic', 'ds'):
            step = f'Attach {role.upper()} original'
            original = spec['originals'][role]
            path = Path(original['path'])
            if file_digest(path)[0] != original['sha256']:
                raise ValueError('Staged original does not match its SHA256')
            blob = client.upload_blob(path, spec['lab_id'])
            files = [{'kind': 'xls', 'blob_id': blob, 'original_name': original['name']}]
            identity = sha256(canonical_json({'fraction': body['fraction_id'], 'role': role, 'hash': original['sha256']}))
            acquisition = client.create_acquisition({'lab_id': spec['lab_id'], 'fraction_id': body['fraction_id'],
                'element': 'Pb', 'role': 'pb_' + role, 'run_name': original['name'], 'files': files,
                'content_key': acquisition_content_key([{'kind': 'xls', 'sha256': original['sha256']}])}, identity=identity)
            if acquisition.get('fraction_id') != body['fraction_id'] or acquisition.get('role') != 'pb_' + role or acquisition.get('element') != 'Pb':
                raise ValueError('Existing acquisition has a different fraction, element or role; reconcile it explicitly')
            body['evidence'][role + '_acquisition_id'] = acquisition['id']
        step = 'Save pbcomp parameters'
        text = canonical_json(spec['parameters'])
        parameters = client._allocated_post('parameter-sets', {'lab_id': spec['lab_id'], 'schema_name': 'pbcomp',
            'schema_version': '1', 'canonical_json': text, 'sha256': sha256(text)},
            sha256(canonical_json({'lab_id': spec['lab_id'], 'sha256': sha256(text)})))
        body['parameter_set_id'] = parameters['id']
        step = 'Save Pb composition revision'
        revision = client._allocated_post('pb-composition-revisions', body, sha256(canonical_json(body)))
        spec['revision'] = revision
        journal.put(key, spec)
        step = 'Make Pb composition current'
        request_key = journal.reserve('request:current:' + key)
        response = client._reduction('POST', f"fractions/{uid(body['fraction_id'])}/pb-composition-current", payload={
            'revision_id': revision.get('revision_id', revision.get('id')), 'canonical_hash': body['canonical_hash'],
            'expected_current_id': spec['expected_current_id'], 'idempotency_key': request_key},
            headers={'Idempotency-Key': request_key}).payload
        spec['complete'] = {'revision': revision, 'current': response}
        journal.put(key, spec)
        return spec['complete']
    except (DatabaseError, OSError, ValueError, KeyError, TypeError) as error:
        spec['failed_step'] = step
        journal.put(key, spec)
        raise PbPublicationError(step, key, error) from error
