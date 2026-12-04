"""Measured run tables and the strict portable Pb ratio interchange package."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from rawtims.branding import PB_RATIO_EXPORT_FORMAT, VERSION
from rawtims.readers import read_phoenix_pb_composition
from rawtims.upbdb_transfer import canonical_json, sha256

from .session import FOOTNOTES, RUN_HEADERS, run_row
from .wire import normalize_export, normalize_publication, run_payload, seal_publication

# This is a fixed interchange identifier, independent of display branding.
EXPORT_FORMAT = PB_RATIO_EXPORT_FORMAT


def _id(value):
    return str(uuid5(NAMESPACE_URL, 'rawtims-pb-ratios:' + value))


def _verified_original(run):
    path = Path(run.path)
    data = path.read_bytes()
    if sha256(data) != run.data.sha256:
        raise ValueError(f'{path.name}: original bytes changed; reimport before exporting')
    reread = read_phoenix_pb_composition(path)
    if (not np.array_equal(reread.cycle_numbers, run.data.cycle_numbers)
            or any(not np.array_equal(reread.intensities[k], run.data.intensities[k]) for k in reread.intensities)):
        raise ValueError(f'{path.name}: saved arrays differ from the original; reimport before exporting')
    return data


def _record(session, pair, result, originals):
    identity = pair.ic + ':' + pair.ds
    parameters = {**dict(result.parameters), 'history': {
        role: {'undo': session.runs[key].history, 'redo': session.runs[key].redo}
        for role, key in (('ic', pair.ic), ('ds', pair.ds))}}
    text = canonical_json(parameters)
    parameter_id = _id('parameters:' + sha256(text))
    fraction_name = next((token for token in reversed(pair.sample.lower().split())
                          if re.fullmatch(r'[a-z]{1,3}[0-9]{1,3}[a-z]?', token)), 'a1')
    sample_name = pair.sample.strip()
    if not sample_name or len(sample_name) > 200:
        raise ValueError('Sample label must contain 1–200 characters')
    fields = {'fraction_id': _id('fraction:' + identity), 'parent_revision_id': None,
              'parameter_set_id': parameter_id, 'engine': 'rawtims.pbcomp',
              'engine_version': result.engine_version, 'app_version': VERSION, 'warnings': []}
    for role in ('ic', 'ds'):
        fields[role] = run_payload(getattr(result, role), getattr(result, role + '_metadata'),
                                   _id('acquisition:' + identity + ':' + role),
                                   _id('file:' + identity + ':' + role))
    publication = seal_publication(fields)
    parameter_object = {'id': parameter_id, 'schema_name': 'rawtims.pb-ratios', 'schema_version': '1',
                        'canonical_json': text, 'sha256': sha256(text)}
    revision_id = None
    saved = session.export_identities.get(pair.ic, {})
    if saved.get('publication'):
        online = normalize_publication(saved['publication'])
        # A changed review is a new unpublished export, never stale server evidence.
        same_runs = all({k: v for k, v in online[role].items() if k not in ('acquisition_id', 'file_id')}
                        == {k: v for k, v in publication[role].items() if k not in ('acquisition_id', 'file_id')}
                        for role in ('ic', 'ds'))
        same_parameters = saved['parameters']['canonical_json'] == text
        if same_runs and same_parameters:
            publication, parameter_object = online, saved['parameters']
            revision_id = saved['revision_id']
            sample_name, fraction_name = saved['sample_name'], saved['fraction_name']
    files = {}
    for role in ('ic', 'ds'):
        run = session.runs[getattr(pair, role)]
        name = Path(run.data.file_name).name
        if not name or len(name) > 500 or '\\' in name or ':' in name:
            raise ValueError('Original filename cannot be exported safely')
        relative = 'originals/' + run.data.sha256 + '-' + role + Path(name).suffix.lower()
        files[role] = {'file_id': publication[role]['file_id'], 'original_name': name,
                       'relative_path': relative, 'sha256': run.data.sha256,
                       'size_bytes': len(originals[role])}
    return {'revision_id': revision_id, 'sample_name': sample_name, 'fraction_name': fraction_name,
            'publication': publication, 'parameters': parameter_object, 'files': files}


def export_composition(session, path):
    """Export confirmed measured pairs. The historical function name is retained for callers."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in ('.xlsx', '.json'):
        raise ValueError('Choose .xlsx or .json')
    rows = [(p, r, e) for p, r, e in session.results() if p.confirmed]
    if not rows:
        raise ValueError('Confirm at least one pair before exporting')
    if len(rows) > 100:
        raise ValueError('Export at most 100 pairs at a time')
    for pair, _, error in rows:
        if error:
            raise ValueError(f'{pair.sample}: {error}')
    payload, bundles = None, []
    if suffix == '.json':
        records = []
        for pair, result, _ in rows:
            originals = {role: _verified_original(session.runs[getattr(pair, role)]) for role in ('ic', 'ds')}
            record = _record(session, pair, result, originals)
            records.append(record)
            bundles.extend((path.parent / record['files'][role]['relative_path'], originals[role]) for role in ('ic', 'ds'))
        payload = normalize_export({'format': EXPORT_FORMAT, 'records': records})
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=suffix)
    os.close(fd)
    try:
        if suffix == '.json':
            # Original paths are immutable content-addressed files. Publish JSON last.
            for destination, data in bundles:
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    if destination.read_bytes() != data:
                        raise ValueError('Existing bundled original differs; choose a clean export folder')
                else:
                    with destination.open('xb') as handle:
                        handle.write(data)
            Path(temporary).write_text(json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')
        else:
            book = Workbook()
            book.remove(book.active)
            for name, role in (('Table S1 IC', 'ic'), ('Table S2 DS', 'ds')):
                sheet = book.create_sheet(name)
                sheet.append(['Sample', *RUN_HEADERS])
                for pair, result, _ in rows:
                    sheet.append([pair.sample, *run_row(getattr(result, role + '_metadata')['file_name'], getattr(result, role))])
                    for cell in sheet[sheet.max_row]:
                        if isinstance(cell.value, str):
                            cell.data_type = 's'
                        elif isinstance(cell.value, float):
                            cell.number_format = '0.00000000'
                sheet.freeze_panes = 'C2'
                sheet.auto_filter.ref = sheet.dimensions
                for cell in sheet[1]:
                    cell.font = Font(bold=True, color='FFFFFF')
                    cell.fill = PatternFill('solid', fgColor='34576C')
                    cell.alignment = Alignment(wrap_text=True)
                sheet.row_dimensions[1].height = 32
                for column in sheet.columns:
                    sheet.column_dimensions[column[0].column_letter].width = 28 if column[0].column < 3 else 18
                sheet.append([])
                for note in FOOTNOTES:
                    sheet.append([note])
            book.save(temporary)
            book.close()
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path
