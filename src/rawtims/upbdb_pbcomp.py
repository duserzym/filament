"""DS74 publication using the shared authenticated transport and upload journal.

Intents snapshot both originals before sending. Retries replay a pinned result,
parameter set and expected-current pointer; a 409 always needs explicit reload.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlencode
from uuid import NAMESPACE_URL, uuid5

import numpy as np

from .branding import VERSION
from .pbcomp.wire import normalize_publication, run_payload, seal_publication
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


def current_ratios(client, sample_id, fraction_id):
    return next((r for r in api_list(client, 'tims/pb-ratio-revisions', sample_id=sample_id,
                                   fraction_id=fraction_id)
                 if r['fraction_id'] == fraction_id and r.get('is_current', True)), None)


# Kept for saved GUI integrations; only measured ratios are read.
current_composition = current_ratios


def prepare_publication(client, session, pair, target):
    if not pair.confirmed:
        raise ValueError('Confirm the IC / DS pair before publication')
    if target.get('run_kind') != 'pb_composition':
        raise ValueError('Choose a pb_composition fraction')
    result = session.result(pair)
    staged, runs = {}, {}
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
        original = path.read_bytes()
        if sha256(original) != run.data.sha256:
            raise ValueError(f'{path.name}: original changed during staging')
        destination.write_bytes(original)
        staged[role] = {'path': str(destination), 'name': path.name, 'sha256': run.data.sha256}
        # Placeholders stay local until the exact online acquisition/file is known.
        acquisition_id = str(uuid5(NAMESPACE_URL, 'rawtims:acquisition:' + run.data.sha256 + ':' + role))
        file_id = str(uuid5(NAMESPACE_URL, 'rawtims:file:' + run.data.sha256 + ':' + role))
        runs[role] = run_payload(getattr(result, role), getattr(result, role + '_metadata'), acquisition_id, file_id)
    parameters = dict(result.parameters)
    parameters['masks'] = {role: dict(session.runs[run_id].mask) for role, run_id in (('ic', pair.ic), ('ds', pair.ds))}
    parameters['history'] = {role: {'undo': session.runs[run_id].history, 'redo': session.runs[run_id].redo}
                             for role, run_id in (('ic', pair.ic), ('ds', pair.ds))}
    parameter_id = str(uuid5(NAMESPACE_URL, 'rawtims:parameters:' + canonical_json(parameters)))
    body = seal_publication({'fraction_id': uid(target['id']),
        'parent_revision_id': target.get('expected_current_id'), 'parameter_set_id': parameter_id,
        'engine': 'rawtims.pbcomp', 'engine_version': result.engine_version, 'app_version': VERSION,
        **runs, 'warnings': []})
    spec = {'kind': 'pb-ratios/1', 'sample': pair.sample, 'pair_ic': pair.ic, 'fraction_name': target.get('name', ''), 'body': body, 'parameters': parameters,
            'originals': staged, 'lab_id': uid(target['lab_id']),
            'expected_current_id': target.get('expected_current_id')}
    key = 'pbcomp-publication:' + sha256(canonical_json(spec))
    client.reduction_journal().put_if_absent(key, json.loads(canonical_json(spec)))
    return key


def send_publication(client, key):
    journal = client.reduction_journal()
    spec = journal.get(key)
    if not spec:
        raise ValueError('Saved Pb ratio publication not found')
    if spec.get('kind') != 'pb-ratios/1':
        raise ValueError('This saved composition publication is retired. Prepare measured Pb ratios again.')
    if spec.get('complete'):
        return spec['complete']
    step = 'Validate saved Pb ratios'
    try:
        body = json.loads(canonical_json(spec['body']))
        normalize_publication(body)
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
            workbook = next((f for f in acquisition.get('files', []) if f['kind'] == 'xls' and
                             f.get('blob_id') == blob), None)
            if workbook is None:
                raise ValueError('Existing acquisition does not contain the attached workbook')
            body[role]['acquisition_id'] = uid(acquisition['id'])
            body[role]['file_id'] = uid(workbook['id'])
        step = 'Save Pb ratio parameters'
        text = canonical_json(spec['parameters'])
        parameters = client._allocated_post('parameter-sets', {'lab_id': spec['lab_id'], 'schema_name': 'rawtims.pb-ratios',
            'schema_version': '1', 'canonical_json': text, 'sha256': sha256(text)},
            sha256(canonical_json({'lab_id': spec['lab_id'], 'sha256': sha256(text)})))
        body['parameter_set_id'] = uid(parameters['id'])
        spec['export_parameters'] = {k: parameters[k] for k in ('id', 'schema_name', 'schema_version', 'canonical_json', 'sha256')}
        body = seal_publication({k: v for k, v in body.items() if k not in ('canonical_row', 'canonical_hash')})
        step = 'Save Pb ratio revision'
        revision = client._allocated_post('pb-ratio-revisions', body, sha256(canonical_json(body)))
        spec['revision'] = revision
        spec['publication'] = body
        journal.put(key, spec)
        step = 'Make Pb ratios current'
        request_key = journal.reserve('request:current:' + key)
        response = client._reduction('POST', f"fractions/{uid(body['fraction_id'])}/pb-ratio-current", payload={
            'revision_id': revision['revision_id'], 'canonical_hash': body['canonical_hash'],
            'expected_current_id': spec['expected_current_id'], 'idempotency_key': request_key},
            headers={'Idempotency-Key': request_key}).payload
        spec['complete'] = {'revision': revision, 'current': response}
        journal.put(key, spec)
        return spec['complete']
    except (DatabaseError, OSError, ValueError, KeyError, TypeError) as error:
        spec['failed_step'] = step
        journal.put(key, spec)
        raise PbPublicationError(step, key, error) from error
