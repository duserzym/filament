"""Attach, select, replay and publish using the ordinary rawtims engine.

Only selections explicitly confirmed by the caller are attached. All provenance
is saved in the session presentation block, away from numerical engine state.
"""
from __future__ import annotations

import os
import re
from copy import copy, deepcopy
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from rawtims import branding
from rawtims.analysis import Analysis
from rawtims.fractions import Fraction, apply_link, database_link_warnings, fraction_row
from rawtims.readers import open_run
from rawtims.session import SessionState, session_document
from rawtims.upbdb import ConnectionFailed, DatabaseError
from rawtims.upbdb_transfer import (
    acquisition_content_key,
    canonical_json,
    file_digest,
    parse_canonical,
    raw_manifest,
    sha256,
    uid,
)


@dataclass
class AttachRun:
    run_name: str
    element: str | None
    files: list[dict] = field(default_factory=list)
    state: str = 'usable'
    note: str = ''
    parsed: dict = field(default_factory=dict)
    candidates: list[dict] = field(default_factory=list)
    match_status: str = 'unparsed'
    fraction_id: str | None = None
    confirmed: bool = False
    candidates_truncated: bool = False


def _element(name):
    match = re.search(r'(?:^|[\s_])(Pb|U)(?=[\s_.-]|$)', name, re.IGNORECASE)
    return {'pb': 'Pb', 'u': 'U'}.get(match[1].lower()) if match else None


def _file(path, kind):
    digest, size = file_digest(path) if kind != 'raw' else (sha256(raw_manifest(path)[0]), None)
    return {'kind': kind, 'path': str(path.resolve()), 'original_name': path.name, 'sha256': digest, 'size_bytes': size}


def scan_folders(folders) -> list[AttachRun]:
    """Scan only selected paths. Empty exports are evidence, never a scan failure."""
    raw_dirs, workbooks, trips = set(), set(), set()
    for selected in folders:
        path = Path(selected).expanduser()
        if path.is_symlink():
            raise ValueError('Select original files/directories, not symbolic links')
        if path.is_file():
            items = [path]
        elif path.is_dir():
            items = [path]
            for root, dirs, names in os.walk(path, followlinks=False):
                dirs[:] = [n for n in dirs if not (Path(root) / n).is_symlink()]
                items.extend(Path(root) / n for n in [*dirs, *names] if not (Path(root) / n).is_symlink())
        else:
            raise ValueError('Selected evidence does not exist: ' + str(path))
        for item in items:
            if item.is_dir() and item.suffix.lower() == '.raw':
                raw_dirs.add(item.resolve())
            elif item.is_file() and item.suffix.lower() == '.xls':
                workbooks.add(item.resolve())
            elif item.is_file() and item.suffix.lower() == '.trip':
                trips.add(item.resolve())
    from rawtims.readers.trip import read_trip
    trip_sources = {}
    for path in sorted(trips):
        try:
            project = read_trip(path)
            trip_sources[path] = project.sources[0].name if len(project.sources) == 1 else None
        except (ValueError, OSError):
            trip_sources[path] = None
    rows, used_raw, used_trip, raw_files = [], set(), set(), {}
    for path in sorted(workbooks):
        containing = [r for r in raw_dirs if r in path.parents]
        sidecars = [r for r in raw_dirs if r.parent == path.parent and path.stem.startswith(r.stem + '-')]
        raw = max(containing, key=lambda r: len(r.parts)) if containing else (sidecars[0] if len(sidecars) == 1 else None)
        files = [_file(path, 'xls')]
        if raw:
            if raw not in raw_files:
                raw_files[raw] = _file(raw, 'raw')
            files.insert(0, dict(raw_files[raw]))
            used_raw.add(raw)
        attached = [t for t in trips if trip_sources[t] == path.name and (t.parent == path.parent or (raw and t.parent == raw.parent))]
        files.extend(_file(t, 'trip') for t in sorted(attached))
        used_trip.update(attached)
        state, note, element = 'usable', '', _element(path.name) or (_element(raw.name) if raw else None)
        try:
            run = open_run(path)
            element = run.element or element
            if run.n_cycles == 0:
                state, note = 'aborted-or-empty', 'Workbook has zero cycles'
        except (ValueError, OSError) as e:
            note = str(e)
            from rawtims.readers.ionvantage import IonVantageError
            empty = isinstance(e, IonVantageError) and any(s in note for s in ('names no functions', "no 'Function:'", 'no cycle', 'zero cycle'))
            state = 'aborted-or-empty' if empty else 'usable'
            if not empty:
                note = 'Unreadable export; inspect before using: ' + note
        rows.append(AttachRun(path.name, element, files, state, note))
    for raw in sorted(raw_dirs - used_raw):
        rows.append(AttachRun(raw.name, _element(raw.name), [_file(raw, 'raw')], note='No exported workbook found; attach evidence only'))
    for trip in sorted(trips - used_trip):
        rows.append(AttachRun(trip.name, _element(trip.name), [_file(trip, 'trip')], note='No exact source workbook found; attach evidence only'))
    return rows


def suggest_runs(client, lab_id, rows):
    rows = list(rows)
    for row, suggestion in zip(rows, client.suggest_links_batch(lab_id, [r.run_name for r in rows]), strict=True):
        row.parsed, row.match_status, row.candidates = suggestion['parsed'], suggestion['match_status'], suggestion['candidates']
        row.candidates_truncated = suggestion['truncated']
        row.element = row.element or row.parsed.get('element')
    return rows


def _signature(files):
    return sorted((f['kind'], f['sha256']) for f in files)


def _stage_attachment(client, rows):
    """Snapshot original bytes locally so an offline queue survives moved originals."""
    from rawtims.upbdb_transfer import parse_canonical
    root = client.reduction_journal().path.parent / 'attachment-evidence'
    staged, staged_files = [], {}
    for row in rows:
        copy = AttachRun(**asdict(row))
        for f in copy.files:
            cache_key = (f['kind'], f['sha256'], f['original_name'])
            if cache_key in staged_files:
                f['path'] = staged_files[cache_key]
                continue
            source = Path(f['path'])
            target = root / f['sha256'] / f['original_name']
            if f['kind'] == 'raw':
                text, paths = raw_manifest(source)
                if sha256(text) != f['sha256']:
                    raise ValueError('Evidence changed while staging attachment')
                target.mkdir(parents=True, exist_ok=True)
                for member in parse_canonical(text)['files']:
                    local = target / member['path']
                    if not local.is_file() or file_digest(local) != (member['sha256'], member['size_bytes']):
                        client._copy_evidence(paths[member['path']], local)
                if sha256(raw_manifest(target)[0]) != f['sha256']:
                    raise ValueError('Staged bundle does not match the confirmed manifest')
            else:
                if not target.is_file() or file_digest(target) != (f['sha256'], f['size_bytes']):
                    client._copy_evidence(source, target)
                if file_digest(target) != (f['sha256'], f['size_bytes']):
                    raise ValueError('Evidence changed while staging attachment')
            f['path'] = staged_files[cache_key] = str(target)
        staged.append(copy)
    return staged


def attach_runs(client, lab_id, rows, *, queue_offline=True):
    """Return acquisition records. Unconfirmed rows are never written."""
    lab_id = uid(lab_id)
    selected = [r for r in rows if r.confirmed]
    if not selected:
        return []
    if any(r.element not in ('Pb', 'U') for r in selected):
        raise ValueError('Choose Pb or U for each confirmed run')
    selected = [AttachRun(**{**asdict(r), 'fraction_id': uid(r.fraction_id) if r.fraction_id else None}) for r in selected]
    # Verify all planned bytes BEFORE sending any allocation.
    verified = {}
    for row in selected:
        for f in row.files:
            cache_key = (f['kind'], f['path'])
            if cache_key not in verified:
                verified[cache_key] = _file(Path(f['path']), f['kind'])
            actual = verified[cache_key]
            # All duplicates share this verified snapshot.
            if actual['sha256'] != f['sha256'] or actual['size_bytes'] != f['size_bytes']:
                raise ValueError('Evidence changed since attachment preview: ' + f['original_name'])
    selected = _stage_attachment(client, selected)
    intent = {'lab_id': lab_id, 'rows': [asdict(r) for r in selected]}
    key = 'outbox:attach:' + sha256(canonical_json(intent))
    journal = client.reduction_journal()
    journal.put(key, {**intent, 'state': 'pending'})
    try:
        ids = sorted({r.fraction_id for r in selected if r.fraction_id})
        existing = [a for overview in client.overview(fraction_ids=ids) for a in fraction_runs(client, overview)]
        queries = set()
        for row in selected:
            if row.fraction_id is None and row.files:
                # One indexed anchor lookup; compare the entire multiset below.
                anchor = min(_signature(row.files))
                selector = (row.element, anchor[1])
                if selector not in queries:
                    queries.add(selector)
                    existing.extend(client.acquisitions(lab_id=lab_id, unlinked=True,
                                                        element=row.element, sha256=anchor[1]))
        index = {(a['element'], a.get('fraction_id'), tuple(_signature(a['files']))): a for a in existing}
        results, uploaded = [], {}
        for row in selected:
            match_key = (row.element, row.fraction_id, tuple(_signature(row.files)))
            if match_key in index:
                results.append(index[match_key])
                continue
            files = []
            for f in row.files:
                if f['kind'] == 'raw':
                    cache_key = ('raw', f['sha256'])
                    if cache_key not in uploaded:
                        uploaded[cache_key] = client.upload_bundle(Path(f['path']), lab_id)
                    bundle = uploaded[cache_key]
                    files.append({'kind': 'raw', 'original_name': f['original_name'], 'bundle_id': bundle['id'], 'blob_id': None})
                else:
                    cache_key = ('blob', f['sha256'])
                    if cache_key not in uploaded:
                        uploaded[cache_key] = client.upload_blob(Path(f['path']), lab_id)
                    blob_id = uploaded[cache_key]
                    files.append({'kind': f['kind'], 'original_name': f['original_name'], 'blob_id': blob_id, 'bundle_id': None})
            payload = {'lab_id': lab_id, 'fraction_id': uid(row.fraction_id) if row.fraction_id else None,
                           'element': row.element, 'run_name': row.run_name, 'barrel': row.parsed.get('barrel') or '',
                           'position': row.parsed.get('position') or '', 'state': row.state, 'note': row.note, 'files': files,
                           'content_key': acquisition_content_key(row.files)}
            identity = sha256(canonical_json({'lab_id': lab_id, 'fraction_id': payload['fraction_id'], 'element': row.element,
                                                  'digests': _signature(row.files)}))
            acquisition = client.create_acquisition(payload, identity=identity)
            if acquisition['element'] != row.element or acquisition.get('fraction_id') != row.fraction_id:
                # Replay never applies alternative metadata. A new link needs an
                # explicit expected-value write after the operator's confirmation.
                if acquisition['element'] == row.element and acquisition.get('fraction_id') is None and row.fraction_id:
                    acquisition = client.link_acquisition(acquisition['id'], row.fraction_id, expected_fraction_id=None,
                                                         note='Operator confirmed this attachment row and fraction')
                else:
                    raise DatabaseError('Acquisition link or element changed. Refresh and explicitly reconcile before attaching again.',
                                        status=409, code='current_conflict')
            results.append(acquisition)
            index[match_key] = acquisition
        journal.put(key, {**intent, 'state': 'sent', 'acquisition_ids': [a['id'] for a in results]})
        return results
    except ConnectionFailed:
        if not queue_offline:
            raise
        return [{'queued': key}]


def fraction_runs(client, overview):
    return client.acquisitions(fraction_id=overview['fraction_id']) if overview.get('runs_truncated') else overview['runs']


def workbook_choices(runs, element):
    return [(a, f) for a in runs if a['element'] == element and a.get('state', 'usable') == 'usable'
            for f in a['files'] if f['kind'] == 'xls']


def load_fraction(client, overview, selections, *, trip_selections=None, parent_detail=None):
    """selections maps Pb/U to explicit workbook file IDs. No rerun auto-choice."""
    runs = fraction_runs(client, overview)
    analyses, evidence, selected = {}, [], {}
    lab_id = None
    for element, file_id in selections.items():
        matches = [(a, f) for a in runs if a['element'] == element for f in a['files'] if f['id'] == file_id and f['kind'] == 'xls']
        if len(matches) != 1:
            raise ValueError('Choose an attached workbook for ' + element)
        acquisition, workbook = matches[0]
        if acquisition.get('fraction_id') != overview['fraction_id']:
            raise ValueError('Evidence is not explicitly linked to this fraction')
        lab_id = acquisition['lab_id']
        path = client.materialize_file(workbook)
        used = [workbook]
        raw_sources = {}
        # Retain and verify raw evidence even when reducing the exported workbook route.
        for raw in [f for f in acquisition['files'] if f['kind'] == 'raw']:
            import shutil
            import tempfile
            original = client.materialize_file(raw)
            # A private run view retains the normal .raw/workbook adjacency. It is
            # separate from immutable CAS blobs and other open sessions' inputs.
            root = client.reduction_journal().path.parent / 'run-views'
            root.mkdir(parents=True, exist_ok=True)
            view = Path(tempfile.mkdtemp(dir=root)) / original.name
            shutil.copytree(original, view)
            text, _ = raw_manifest(original)
            raw_sources = {f['path']: f['sha256'] for f in parse_canonical(text)['files']}
            client._copy_evidence(path, view / workbook['original_name'])
            path = view / workbook['original_name']
            used.append(raw)
        analysis = Analysis(open_run(path))
        trip_id = (trip_selections or {}).get(element)
        if trip_id:
            trip = next((f for f in acquisition['files'] if f['id'] == trip_id and f['kind'] == 'trip'), None)
            if not trip:
                raise ValueError('Choose a Tripoli project attached to the selected acquisition')
            from rawtims.projects import open_project
            analysis = open_project(client.materialize_file(trip), source=path)
            used.append(trip)
        analyses[element] = analysis
        evidence.extend({'file_id': f['id'], 'role': element} for f in used)
        selected[element] = {'acquisition_id': acquisition['id'], 'workbook_file_id': file_id,
                                 'trip_file_id': trip_id, 'raw_sha256': analysis.run.raw.sha256, 'raw_sources': raw_sources}
    if not analyses:
        raise ValueError('Choose at least one workbook')
    fraction = Fraction(overview['name'], pb=analyses.get('Pb'), u=analyses.get('U'))
    context = reduction_context(client, overview, lab_id, selected, evidence)
    if context['parent_id']:
        read_parent(client, context['parent_id'], detail=parent_detail)  # Cache comparison inputs for offline publication.
    return fraction, context


def read_parent(client, parent_id, *, detail=None):
    if not parent_id:
        return None, None, None
    import json
    parent = detail if detail is not None else client.reduction_get('ratio-revisions/' + uid(parent_id), cached=True)
    if parent['id'] != uid(parent_id):
        raise ValueError('Parent revision detail does not match the selected parent')
    if detail is not None:
        client.reduction_journal().put('get:ratio-revisions/' + uid(parent_id), {'payload': parent})
    parameters = client.reduction_get('parameter-sets/' + uid(parent['parameters_id']), cached=True)
    blob = client.reduction_get('blobs/' + uid(parent['session_blob_id']), cached=True)
    session = json.loads(client.download_blob({**blob, 'blob_id': blob['id']}).read_text(encoding='utf-8'))
    return parse_canonical(parent['canonical_row']), parse_canonical(parameters['canonical_json']), session


def reduction_context(client, overview, lab_id, selections, evidence):
    parent = overview.get('current_ratio')
    return {'server': client.server, 'lab_id': lab_id, 'fraction_id': overview['fraction_id'], 'fraction_name': overview['name'],
                'parent_id': parent['id'] if parent else None, 'expected_current_id': parent['id'] if parent else None,
                'selections': selections, 'evidence': evidence}


def bind_session_evidence(client, overview, fraction, selections, *, trip_selections=None):
    """Explicitly bind a locally reduced session to byte-identical attached workbooks."""
    runs = fraction_runs(client, overview)
    selected, evidence, lab_id = {}, [], None
    for element in ('Pb', 'U'):
        analysis = fraction.analysis(element)
        if analysis is None:
            if selections.get(element):
                raise ValueError('Selected element is absent from this session')
            continue
        file_id = selections.get(element)
        matches = [(a, f) for a in runs if a['element'] == element for f in a['files']
                   if f['kind'] == 'xls' and f['id'] == file_id]
        if len(matches) != 1 or matches[0][1]['sha256'] != analysis.run.raw.sha256:
            raise ValueError('Choose the byte-identical attached workbook feeding ' + element)
        acquisition, _workbook = matches[0]
        if acquisition.get('fraction_id') != overview['fraction_id']:
            raise ValueError('Selected evidence is not linked to this fraction')
        lab_id = acquisition['lab_id']
        selected[element] = {'acquisition_id': acquisition['id'], 'workbook_file_id': file_id,
                                 'trip_file_id': None, 'raw_sha256': analysis.run.raw.sha256}
        evidence.append({'file_id': file_id, 'role': element})
        trip_id = (trip_selections or {}).get(element)
        if trip_id:
            trip = next((f for f in acquisition['files'] if f['kind'] == 'trip' and f['id'] == trip_id), None)
            if not trip:
                raise ValueError('Choose a project attached to the selected workbook')
            from rawtims.projects import open_project
            # Validate the exact original source; keep the local analysis and all its later edits.
            open_project(client.materialize_file(trip), source=Path(analysis.run.raw.path))
            selected[element]['trip_file_id'] = trip_id
            evidence.append({'file_id': trip_id, 'role': element})
        # Raw-route sessions must pin the exact raw manifest as well as the workbook.
        raw_inputs = analysis.run.provenance.get('raw_inputs') or {}
        if analysis.run.reduction_parameters.route == 'raw' or raw_inputs:
            attached = []
            for f in acquisition['files']:
                if f['kind'] != 'raw':
                    continue
                bundle = client.reduction_get('bundles/' + uid(f['bundle_id']), cached=True)
                manifest = parse_canonical(bundle['canonical_manifest'])
                sources = {m['path']: m['sha256'] for m in manifest['files']}
                if sha256(bundle['canonical_manifest']) == f['sha256'] and raw_inputs and all(
                        sources.get(p) == digest for p, digest in raw_inputs.items()):
                    attached.append((f, sources))
            if len(attached) != 1:
                raise ValueError('Raw-route session needs its exact attached raw bundle; reopen from the database or attach it first')
            evidence.append({'file_id': attached[0][0]['id'], 'role': element})
            selected[element]['raw_sources'] = attached[0][1]
    if not selected:
        raise ValueError('This session has no reduction runs')
    return reduction_context(client, overview, lab_id, selected, evidence)


def prepare_publication(fraction, context, state: SessionState, *, author_id, allow_legacy=False):
    """Pure local preview. No writes, and no display rounding of the contract row."""
    if fraction.database_link and (fraction.database_link.fraction_uid != context['fraction_id']
                                   or fraction.database_link.server != context['server']):
        raise ValueError('Session fraction link differs from the selected database fraction')
    warnings, parameters = [], {}
    warnings.extend(database_link_warnings(fraction))
    chemistry = fraction.database_link.chemistry if fraction.database_link else None
    weight = fraction.database_link.sample_weight_mg if fraction.database_link else None
    if weight is None:
        warnings.append('No sample weight recorded in the database (mg); no default was supplied.')
    if not chemistry or not chemistry.spike_solution or not chemistry.spike_version_uid or chemistry.spike_weight_g is None:
        warnings.append('No recorded database spike addition; date reduction needs a pinned spike version and weight.')
    for element in ('Pb', 'U'):
        analysis = fraction.analysis(element)
        selection = context['selections'].get(element)
        if analysis is None:
            if selection:
                raise ValueError('Selected run is missing from the session')
            parameters[element] = None
            continue
        if not selection or analysis.run.raw.sha256 != selection['raw_sha256']:
            raise ValueError('Run selection changed; reopen this fraction and choose its evidence explicitly')
        if analysis.run.reduction_parameters.route == 'raw' or analysis.run.provenance.get('raw_inputs'):
            actual = analysis.run.provenance.get('raw_inputs') or {}
            expected = selection.get('raw_sources') or {}
            if not actual or any(expected.get(p) != digest for p, digest in actual.items()):
                raise ValueError('Raw numerical inputs differ from the selected attached bundle')
        parameters[element] = {'reduction': analysis.run.reduction_parameters.to_dict(), 'settings': analysis.settings.to_dict(),
                                   'mapping': {r: m.to_dict() for r, m in fraction.mapping(element).ratios.items()}}
        warnings.extend(f'{element}: {w}' for w in analysis.run.warnings)
        if analysis.legacy_pending:
            if not allow_legacy:
                raise ValueError('Legacy per-ratio masks need explicit approval before publication')
            warnings.append(f'{element}: FROZEN ARCHIVE; legacy per-ratio masks retained; not certified')
    if fraction.u is None:
        warnings.append('Pb-only fraction: U run is unavailable')
    if fraction.pb is None:
        warnings.append('U-only fraction: Pb run is unavailable')
    # Exported At is deliberately omitted; publication does not invent an acquisition time.
    stamp = datetime(2000, 1, 1, tzinfo=UTC)
    row = fraction_row(fraction, stamp, allow_legacy_per_ratio=allow_legacy)
    row = {**row.values, **row.extra, 'Fraction UID': uid(context['fraction_id']),
           'Fraction ID': context.get('fraction_name', fraction.fraction_id)}
    row.pop('Exported At', None)
    if fraction.database_link:
        # Publication follows the lab's recorded decimal, including missingness;
        # a typed local setup is not a substitute for the authoritative weight.
        row['Sample Weight (mg)'] = weight
    run_ids = {a.run.run_id for a in (fraction.pb, fraction.u) if a is not None}
    # A workspace may contain other samples/labs. Publish only this fraction's
    # session and history, retaining the mapping and statistics actually used.
    publication_state = SessionState(fractions=[fraction], stat_mode=state.stat_mode,
        mapping_edits={k: v for k, v in state.mapping_edits.items() if k in run_ids},
        mapping_sources={k: v for k, v in state.mapping_sources.items() if k in run_ids},
        saved_mappings={k: v for k, v in state.saved_mappings.items() if k in run_ids},
        presentation={'upbdb_reduction': {context['fraction_id']: context}})
    session = session_document(publication_state, None, saved_at=stamp)
    session.pop('saved_at', None)
    session['upbdb_publication'] = context
    return {'lab_id': uid(context['lab_id']), 'fraction_id': uid(context['fraction_id']), 'parent_id': context['parent_id'],
                'expected_current_id': context['expected_current_id'], 'author_id': uid(author_id),
                'engine_version': f'rawtims {branding.VERSION}', 'app_version': branding.RAW_APP_LABEL,
                'warnings': warnings, 'parameters': parameters, 'canonical_row': canonical_json(row),
                'evidence': context['evidence'], 'session': session}


def publication_details(client, overviews, *, parent_ids=()):
    """One bounded bulk selection for current/latest and opened parents."""
    ids = list(dict.fromkeys([r['id'] for o in overviews for key in ('current_ratio', 'latest_ratio')
                              if (r := o.get(key))] + [p for p in parent_ids if p]))
    return {r['id']: r for r in client.revision_details('ratio', ids)} if ids else {}


def publication_content_hash(spec):
    return sha256(canonical_json({k: spec[k] for k in ('lab_id', 'fraction_id', 'canonical_row',
                                                       'parameters', 'session', 'evidence')}))


def _session_content(session):
    """Scientific snapshot identity, excluding local handles and pointer bookkeeping.

    Preserve every parameter, provenance value, mapping, mask, undo/redo entry,
    selected file and chemistry value. Reopening verified evidence creates new
    run UUIDs/cache paths; those are not changes to the saved scientific state.
    """
    value = deepcopy(session)
    run_ids = {r['run_id']: r['element'] for r in value.get('runs', [])}
    for run in value.get('runs', []):
        run['run_id'] = run_ids[run['run_id']]
        for key in ('absolute', 'relative'):
            run.get('raw', {}).pop(key, None)
    for fraction in value.get('fractions', []):
        fraction['runs'] = {e: run_ids.get(r, r) for e, r in fraction.get('runs', {}).items()}
        link = fraction.get('database_link', {})
        for key in ('database_read_at', 'confirmed_at', 'confirmed_by'):
            link.pop(key, None)
    contexts = [value.get('upbdb_publication', {})]
    contexts.extend(value.get('presentation', {}).get('upbdb_reduction', {}).values())
    for context in contexts:
        context.pop('parent_id', None)
        context.pop('expected_current_id', None)
    return value


def reuse_publication(client, spec, overview, details, *, dependencies=None):
    """Reuse exact saved row/session bytes when current/latest scientific content agrees."""
    import json
    dependencies = dependencies if dependencies is not None else {}
    row = parse_canonical(spec['canonical_row'])
    row.pop('Database Read At', None)
    evidence = sorted((e['file_id'], e['role']) for e in spec['evidence'])
    for key in ('current_ratio', 'latest_ratio'):
        summary = overview.get(key)
        if not summary:
            continue
        revision = details.get(summary['id'])
        if not revision:
            raise DatabaseError('A comparison revision is missing or no longer visible. Refresh before publishing.')
        if revision['lab_id'] != spec['lab_id'] or revision['fraction_id'] != spec['fraction_id']:
            raise ValueError('Comparison revision belongs to another fraction or lab')
        old_row = parse_canonical(revision['canonical_row'])
        if sha256(revision['canonical_row']) != revision['row_hash']:
            raise DatabaseError('Comparison revision row hash failed verification')
        old_row.pop('Database Read At', None)
        if canonical_json(old_row) != canonical_json(row) or sorted((e['file_id'], e['role']) for e in revision['evidence']) != evidence:
            continue
        parameter_key = 'parameter-sets/' + uid(revision['parameters_id'])
        if parameter_key not in dependencies:
            dependencies[parameter_key] = client.reduction_get(parameter_key, cached=True)
        parameters = dependencies[parameter_key]
        if (parameters['schema_name'] != 'rawtims reduction parameters' or parameters['schema_version'] != '1'
                or parameters['sha256'] != sha256(canonical_json(spec['parameters']))):
            continue
        session_key = 'session:' + uid(revision['session_blob_id'])
        if session_key not in dependencies:
            blob = client.reduction_get('blobs/' + uid(revision['session_blob_id']), cached=True)
            dependencies[session_key] = json.loads(client.download_blob({**blob, 'blob_id': blob['id']}).read_text(encoding='utf-8'))
        session = dependencies[session_key]
        if canonical_json(_session_content(session)) != canonical_json(_session_content(spec['session'])):
            continue
        # Reuse the entire original snapshot, including its read/confirmation
        # timestamps and local replay handles. No new blob/parameter allocation.
        spec['canonical_row'] = revision['canonical_row']
        spec['session'] = session
        spec['evidence'] = [{'file_id': e['file_id'], 'role': e['role']} for e in revision['evidence']]
        return revision
    return None


def prepare_database_publication(client, fraction, context, state, *, author_id, allow_legacy=False,
                                 overview=None, link=None, details=None, dependencies=None):
    """Read-only preview with freshly fetched clarification-10 database context."""
    if fraction.database_link and (fraction.database_link.fraction_uid != context['fraction_id']
                                   or fraction.database_link.server != client.server):
        raise ValueError('Session fraction link differs from the selected database fraction')
    if overview is None:
        rows = client.overview(fraction_ids=[context['fraction_id']])
        if len(rows) != 1:
            raise DatabaseError('Fraction is missing or no longer visible. Refresh before publishing.')
        overview = rows[0]
    link = link if link is not None else client.publication_links([overview])[context['fraction_id']]
    selected = copy(fraction)
    apply_link(selected, link)
    spec = prepare_publication(selected, context, state, author_id=author_id, allow_legacy=allow_legacy)
    details = details if details is not None else publication_details(client, [overview], parent_ids=[context['parent_id']])
    existing = reuse_publication(client, spec, overview, details, dependencies=dependencies)
    spec['comparison'] = {'current_id': (overview.get('current_ratio') or {}).get('id'), 'existing_revision': existing,
                          'content_hash': publication_content_hash(spec)}
    return spec


def publication_changes(spec, parent_row=None, parent_parameters=None, parent_session=None):
    """Compact preview of parameters, masks, and full precision ratio cell changes."""
    row = parse_canonical(spec['canonical_row'])
    old = parent_row or {}
    def diff(a, b):
        return {k: {'before': a.get(k), 'after': b.get(k)} for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)}
    def masks(session):
        return {r['element']: {'mask_sha256': r.get('mask_sha256'), 'history': r.get('history', [])}
                for r in (session or {}).get('runs', [])}
    return {'parameters': diff(parent_parameters or {}, spec['parameters']), 'masks': diff(masks(parent_session), masks(spec['session'])),
                'ratios': diff(old, row), 'warnings': spec['warnings']}


def _publication_selection_guard(spec, make_current):
    row = parse_canonical(spec['canonical_row'])
    archive = bool(row.get('Selection Archive'))
    historical_split = any(r.get('legacy_pending') for r in spec.get('session', {}).get('runs', []))
    legacy = historical_split or str(row.get('Pb Strict Group Consistent')).lower() == 'false'
    legacy |= not row.get('Pb Selection Policy') and row.get('Pb Cycle Selection') == 'per_ratio'
    if legacy and not archive:
        raise ValueError('Legacy per-ratio strict masks require a labelled archive; prepare publication again')
    if make_current and archive:
        raise ValueError('A frozen archive cannot be made the current reduction')


def queue_publication(client, spec, *, make_current=False):
    """Durable intent before network writes; author/parent/content are pinned."""
    _publication_selection_guard(spec, make_current)
    if spec['session']['upbdb_publication']['server'] != client.server:
        raise ValueError('Publication belongs to another database server')
    key = 'outbox:ratio:' + sha256(canonical_json({'spec': spec, 'make_current': make_current}))
    journal = client.reduction_journal()
    journal.put_if_absent(key, {'spec': spec, 'make_current': make_current, 'state': 'pending', 'approval_key': str(uuid4())})
    return key


def send_publication(client, key):
    journal = client.reduction_journal()
    intent = journal.get(key)
    if not intent:
        raise ValueError('Unknown outbox entry')
    if intent['state'] == 'sent':
        return intent['revision']
    spec = intent['spec']
    _publication_selection_guard(spec, intent['make_current'])
    try:
        revision = intent.get('revision')
        if not revision:
            comparison = spec.get('comparison')
            if comparison and comparison.get('content_hash') != publication_content_hash(spec):
                comparison = None  # A caller edited the prepared content; recheck instead of trusting the preview.
            if comparison is None:
                overviews = client.overview(fraction_ids=[spec['fraction_id']])
                if len(overviews) != 1:
                    raise DatabaseError('Fraction is missing or no longer visible. Refresh before publishing.')
                overview = overviews[0]
                existing = reuse_publication(client, spec, overview, publication_details(client, [overview]))
                comparison = {'current_id': (overview.get('current_ratio') or {}).get('id'), 'existing_revision': existing}
            revision = comparison['existing_revision']
            intent['unchanged'] = revision is not None
            intent['already_current'] = bool(revision and comparison['current_id'] == revision['id'])
            if revision is None:
                params = client.parameter_set(spec['lab_id'], spec['parameters'])
                session_blob = client.upload_blob(canonical_json(spec['session']).encode('utf-8'), spec['lab_id'])
                envelope = {k: spec[k] for k in ('lab_id', 'fraction_id', 'parent_id', 'author_id', 'engine_version', 'app_version',
                                                'warnings', 'canonical_row', 'evidence')}
                revision = client.create_ratio_revision(dict(envelope, parameters_id=params['id'], session_blob_id=session_blob))
            intent.update(revision=revision, state='draft')
            journal.put(key, intent)
        made_current = False
        if intent['make_current'] and not intent.get('already_current'):
            result = client.set_current_ratio(revision, expected_current_id=spec['expected_current_id'], request_key=intent['approval_key'])
            intent['current'] = result
            made_current = True
        if intent.get('unchanged'):
            revision = {**revision, 'unchanged': True, 'made_current': made_current,
                        'message': 'Nothing changed; reused existing ratio revision.'}
            intent['revision'] = revision
        intent['state'] = 'sent'
        journal.put(key, intent)
        return revision
    except ConnectionFailed:
        return {'queued': key, 'draft': intent.get('revision')}
    except DatabaseError as e:
        if e.code == 'current_conflict':
            intent.update(state='conflict', error=str(e))
            journal.put(key, intent)
        raise


def flush_outbox(client):
    """Send this account/server's pending entries; conflicts require operator review."""
    results = []
    for key, intent in client.reduction_journal().entries('outbox:'):
        if intent['state'] in ('sent', 'conflict'):
            continue
        if key.startswith('outbox:attach:'):
            results.extend(attach_runs(client, intent['lab_id'], [AttachRun(**r) for r in intent['rows']]))
        else:
            results.append(send_publication(client, key))
    return results
