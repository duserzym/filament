"""Strict measured Pb wire contract (UPbDB PbRatioIn, version 1).

Keep this dependency-free normalizer in parity with the server's Pydantic
schema. Unknown keys are forbidden at every structured level.
"""
from __future__ import annotations

import math
import re
from copy import deepcopy
from pathlib import PurePosixPath
from uuid import UUID

from rawtims.branding import PB_RATIO_EXPORT_FORMAT
from rawtims.upbdb_transfer import canonical_json, parse_canonical, sha256

from ._common import INPUT_RATIOS


class WireError(ValueError):
    def __init__(self, detail, code='validation_failed'):
        super().__init__(detail)
        self.code = code


def _object(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise WireError('Missing or unknown structured fields.')
    return deepcopy(value)


def _uuid(value):
    try:
        if not isinstance(value, (str, UUID)):
            raise TypeError
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError) as exc:
        raise WireError('Invalid UUID.') from exc


def _text(value, low=0, high=500):
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise WireError('Invalid string length or type.')
    return value


def _hash(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        raise WireError('Invalid SHA256.')
    return value


def _float(value, positive=False):
    message = 'A finite positive statistic is required.' if positive else 'A finite nonnegative statistic is required.'
    if type(value) not in (int, float):
        raise WireError(message)
    try:
        normalized = float(value)
    except (ValueError, OverflowError) as exc:
        raise WireError(message) from exc
    if not math.isfinite(normalized) or normalized < 0 or (positive and normalized == 0):
        raise WireError(message)
    return normalized


def normalize_run(value):
    row = _object(value, ('acquisition_id', 'file_id', 'sha256', 'sample_serial_number',
        'analysis_method', 'N1', 'N2', 'N3', 'mean_I208S1', 'means', 'se_pct', 'masks'))
    for key in ('acquisition_id', 'file_id'):
        row[key] = _uuid(row[key])
    _hash(row['sha256'])
    for key in ('sample_serial_number', 'analysis_method'):
        _text(row[key])
    for key in ('N1', 'N2', 'N3'):
        if type(row[key]) is not int or not 2 <= row[key] <= 100000:
            raise WireError('Cycle counts must be strict integers from 2 to 100000.')
    row['mean_I208S1'] = _float(row['mean_I208S1'])
    for key in ('means', 'se_pct'):
        row[key] = {k: _float(v, positive=key == 'means') for k, v in
                    _object(row[key], INPUT_RATIOS).items()}
    masks = row['masks'] = _object(row['masks'], ('intensity', 'outlier', 'manual'), ('forced',))
    for mask in masks.values():
        if not isinstance(mask, list) or len(mask) != row['N1'] or any(type(v) is not bool for v in mask):
            raise WireError('Each mask must have N1 entries in original cycle order.')
    if any(b and not a for a, b in zip(masks['intensity'], masks['outlier'], strict=True)):
        raise WireError('Outlier mask must be a subset of the intensity mask.')
    forced = masks.get('forced', [False]*row['N1'])
    if any(f and (o or not m) for o, m, f in zip(masks['outlier'], masks['manual'], forced, strict=True)):
        raise WireError('Forced includes require automatically rejected, manually allowed cycles.')
    if not any(forced):
        masks.pop('forced', None)
    if row['N2'] != sum(masks['intensity']) or row['N3'] != sum((a and b) or f for a, b, f in zip(masks['outlier'], masks['manual'], forced, strict=True)):
        raise WireError('N2/N3 differ from the intensity/final included cycle masks.')
    return row


def normalize_publication(value, check_identity=True):
    row = _object(value, ('fraction_id', 'parameter_set_id', 'engine', 'engine_version',
        'app_version', 'ic', 'ds', 'canonical_row', 'canonical_hash'), ('parent_revision_id', 'warnings'))
    row.setdefault('parent_revision_id', None)
    row.setdefault('warnings', [])
    for key in ('fraction_id', 'parameter_set_id'):
        row[key] = _uuid(row[key])
    if row['parent_revision_id'] is not None:
        row['parent_revision_id'] = _uuid(row['parent_revision_id'])
    for key in ('engine', 'engine_version', 'app_version'):
        _text(row[key], 1, 200)
    for key in ('ic', 'ds'):
        row[key] = normalize_run(row[key])
    if row['ic']['acquisition_id'] == row['ds']['acquisition_id'] or row['ic']['file_id'] == row['ds']['file_id']:
        raise WireError('IC and DS require distinct acquisitions and attached workbook files.')
    if not isinstance(row['warnings'], list) or len(row['warnings']) > 1000 or any(not isinstance(s, str) for s in row['warnings']):
        raise WireError('Warnings require at most 1000 strings.')
    if not isinstance(row['canonical_row'], dict):
        raise WireError('Canonical row must be an object.')
    _hash(row['canonical_hash'])
    expected = {k: v for k, v in row.items() if k not in ('canonical_row', 'canonical_hash')}
    try:
        text = canonical_json(expected)
        if check_identity:
            if canonical_json(row['canonical_row']) != text:
                raise WireError('Canonical row must bind the complete normalized publication.')
            if sha256(text) != row['canonical_hash']:
                raise WireError('Canonical row hash differs.', 'sha256_mismatch')
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError) as exc:
        if isinstance(exc, WireError):
            raise
        raise WireError('Publication must be finite JSON.') from exc
    return row


def seal_publication(fields):
    payload = normalize_publication({**fields, 'canonical_row': {}, 'canonical_hash': '0'*64}, check_identity=False)
    payload['canonical_row'] = {k: deepcopy(v) for k, v in payload.items() if k not in ('canonical_row', 'canonical_hash')}
    payload['canonical_hash'] = sha256(canonical_json(payload['canonical_row']))
    return normalize_publication(payload)


def run_payload(summary, metadata, acquisition_id, file_id, manual_mask=None):
    intensity = summary.intensity_mask.tolist()
    outlier = summary.outlier_mask.tolist()
    if len(outlier) != summary.N1:
        kept = iter(outlier)
        outlier = [next(kept) if keep else False for keep in intensity]
    if manual_mask is None:
        manual_mask = getattr(summary, 'manual_mask', None)
        manual_mask = manual_mask.tolist() if manual_mask is not None else [True]*summary.N1
    return normalize_run({'acquisition_id': acquisition_id, 'file_id': file_id, 'sha256': metadata['sha256'],
        'sample_serial_number': metadata.get('serial_number', ''), 'analysis_method': metadata.get('method_name', ''),
        **{k: getattr(summary, k) for k in ('N1', 'N2', 'N3', 'mean_I208S1')},
        'means': dict(zip(INPUT_RATIOS, map(float, summary.means))),
        'se_pct': dict(zip(INPUT_RATIOS, map(float, summary.se_pct))),
        'masks': {'intensity': intensity, 'outlier': outlier, 'manual': manual_mask,
                  **({'forced': summary.forced_mask.tolist()} if hasattr(summary, 'forced_mask') else {})}})


def normalize_current(value):
    row = _object(value, ('revision_id', 'canonical_hash', 'expected_current_id', 'idempotency_key'))
    row['revision_id'] = _uuid(row['revision_id'])
    if row['expected_current_id'] is not None:
        row['expected_current_id'] = _uuid(row['expected_current_id'])
    _hash(row['canonical_hash'])
    _text(row['idempotency_key'], 1, 200)
    return row


def normalize_export(value):
    """Normalize the exact PbRatioExport envelope, verifying all pinned identities.

    Callers must separately verify the size and SHA256 of actual original bytes.
    Paths use precisely the server's safe relative POSIX path rules.
    """
    envelope = _object(value, ('format', 'records'))
    if envelope['format'] != PB_RATIO_EXPORT_FORMAT:
        raise WireError('Unknown measured Pb export format.')
    records = envelope['records']
    if not isinstance(records, list) or not 1 <= len(records) <= 100:
        raise WireError('An offline export requires 1–100 records.')
    normalized = []
    for value_record in records:
        record = _object(value_record, ('revision_id', 'sample_name', 'fraction_name', 'publication', 'parameters', 'files'))
        if record['revision_id'] is not None:
            record['revision_id'] = _uuid(record['revision_id'])
        _text(record['sample_name'], 1, 200)
        if not isinstance(record['fraction_name'], str) or not re.fullmatch(r'[a-z]{1,3}[0-9]{1,3}[a-z]?', record['fraction_name']):
            raise WireError('Invalid normalized fraction name.')
        try:
            record['publication'] = normalize_publication(record['publication'])
        except WireError as exc:
            raise WireError('Offline publication canonical identity is invalid.') from exc
        parameters = record['parameters'] = _object(record['parameters'], ('id', 'schema_name', 'schema_version', 'canonical_json', 'sha256'))
        parameters['id'] = _uuid(parameters['id'])
        _text(parameters['schema_name'], 1, 200)
        _text(parameters['schema_version'], 1, 100)
        _text(parameters['canonical_json'], 0, 2**63-1)
        _hash(parameters['sha256'])
        if parameters['id'] != record['publication']['parameter_set_id']:
            raise WireError('Offline parameter identity differs from the publication.')
        try:
            parse_canonical(parameters['canonical_json'])
            if sha256(parameters['canonical_json']) != parameters['sha256']:
                raise ValueError('Parameter hash differs.')
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError) as exc:
            raise WireError('Offline parameters must contain a canonical finite JSON object with its SHA256.') from exc
        files = record['files'] = _object(record['files'], ('ic', 'ds'))
        for role in ('ic', 'ds'):
            file = files[role] = _object(files[role], ('file_id', 'original_name', 'relative_path', 'sha256', 'size_bytes'))
            file['file_id'] = _uuid(file['file_id'])
            _text(file['original_name'], 1, 500)
            _text(file['relative_path'], 1, 1000)
            _hash(file['sha256'])
            if type(file['size_bytes']) is not int or file['size_bytes'] < 0:
                raise WireError('Original size requires a nonnegative strict integer.')
            relative = file['relative_path']
            path = PurePosixPath(relative)
            if path.is_absolute() or '..' in path.parts or '\\' in relative or ':' in relative or not path.parts:
                raise WireError('Offline files require a safe relative POSIX path.')
            run = record['publication'][role]
            if file['file_id'] != run['file_id'] or file['sha256'] != run['sha256']:
                raise WireError('Offline original file differs from its measured run.')
        normalized.append(record)
    envelope['records'] = normalized
    return envelope
