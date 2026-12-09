"""Headless UPbDB publication: python -m rawtims.upbdb_publish --help."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from rawtims.session import SessionState
from rawtims.upbdb import Client, DatabaseError, app_data_dir, normalize_server
from rawtims.upbdb_auth import ProcessTokenStore
from rawtims.upbdb_transfer import canonical_json
from rawtims.upbdb_workflow import (
    attach_runs,
    flush_outbox,
    fraction_runs,
    load_fraction,
    prepare_database_publication,
    publication_details,
    queue_publication,
    scan_folders,
    send_publication,
    suggest_runs,
    workbook_choices,
)


def _publication_plan(overview, runs, selections, trip_selections):
    """Resolve the same workbook/project decisions for a preview and a live run."""
    fraction_id = overview['fraction_id']
    name = overview.get('name') or fraction_id
    sample = overview.get('sample_name') or ''
    label = f'{sample} {name}'.strip()
    chosen, trips, choices_by_element, trip_choices, replay, issues = {}, {}, {}, [], [], []
    for element in ('Pb', 'U'):
        choices = workbook_choices(runs, element)
        choices_by_element[element] = [f.get('original_name', f['id']) for _, f in choices]
        requested = (selections or {}).get(fraction_id, {}).get(element)
        eligible = [(a, f) for a, f in choices if requested in (f['id'], f.get('original_name'))] if requested else choices
        workbook_required = len(eligible) > 1
        if workbook_required:
            issues.append(f'{label} {element}: reruns need an explicit --selection')
        elif requested and not eligible:
            issues.append(f'{label} {element}: requested workbook is not attached: {requested}')
        selected = eligible[0] if len(eligible) == 1 else None
        projects = {}
        for acquisition, _ in ([selected] if selected else eligible):
            for project in acquisition['files']:
                if project['kind'] == 'trip':
                    projects[project['id']] = project
        candidates = list(projects.values())
        requested_trips = (trip_selections or {}).get(fraction_id, {})
        explicit = element in requested_trips
        requested_trip = requested_trips.get(element)
        matches = [p for p in candidates if requested_trip in (p['id'], p['original_name'])] if explicit else candidates
        skip = explicit and requested_trip is None
        required = not skip and (len(matches) != 1 if explicit else len(candidates) > 1)
        names = list(dict.fromkeys(p['original_name'] for p in candidates))
        selected_project = matches[0] if selected and not skip and len(matches) == 1 else None
        if required:
            issues.append(f"{label} {element}: choose explicitly with --trip-selection; candidates: {', '.join(names) or '(none attached to the chosen workbook)'}")
        entry = {'element': element, 'run': selected[0].get('run_name') if selected else None,
                 'workbook': selected[1].get('original_name', selected[1]['id']) if selected else None,
                 'workbook_choice_required': workbook_required,
                 'projects': names, 'project_files': [{'id': None if p.get('planned') else p['id'],
                                                       'name': p['original_name']} for p in candidates],
                 'choice_required': required, 'selected': selected_project['original_name'] if selected_project else None,
                 'explicit_skip': skip}
        trip_choices.append(entry)
        if selected:
            chosen[element] = selected[1]['id']
            if selected_project:
                trips[element] = selected_project['id']
                replay.append(selected_project['original_name'])
    warnings = list(issues)
    if chosen.get('Pb') and not chosen.get('U') and not choices_by_element['U']:
        warnings.append('Pb-only fraction: U run is unavailable')
    plan = {'fraction_id': fraction_id, 'fraction_name': label, 'workbooks': choices_by_element,
            'trip_choices': trip_choices, 'trip_replay': replay,
            'trip_choice_required': any(c['choice_required'] for c in trip_choices),
            'ready': bool(chosen) and not issues, 'warnings': warnings, 'issues': issues}
    return plan, chosen, trips


def _preview_runs(overview, rows):
    """Merge scanned evidence with attached evidence without allocating server IDs."""
    runs = list(overview['runs'])

    def signature(run):
        return run['element'], tuple(sorted((f['kind'], f['sha256']) for f in run['files']))

    known = {signature(run) for run in runs}
    for index, row in enumerate(rows):
        if not row.confirmed or row.fraction_id != overview['fraction_id']:
            continue
        run = {'element': row.element, 'run_name': row.run_name, 'state': row.state,
               'files': [{**f, 'id': f'planned:{index}:{j}', 'planned': True} for j, f in enumerate(row.files)]}
        key = signature(run)
        if key not in known:
            runs.append(run)
            known.add(key)
    return runs


def attach_and_publish(client, folders, *, lab_id, author_id, confirm_unique=False, matches=None,
                       selections=None, trip_selections=None, dry_run=False, make_current=False, allow_legacy=False):
    """Notebook/headless path; mappings key local run names, choices key fraction UUID/Pb|U.

    No UI imports. Ambiguous matches stay unlinked; reruns require an explicit
    workbook ID/name. Dry run reads catalogues but never writes or uploads.
    Live results contain revisions for decided fractions and named undecided
    plans for those needing choices; the CLI exits nonzero for partial results.
    """
    rows = suggest_runs(client, lab_id, scan_folders(folders))
    for row in rows:
        if row.run_name in (matches or {}):
            row.fraction_id, row.confirmed = matches[row.run_name], True
        elif confirm_unique and row.match_status == 'unique' and len(row.candidates) == 1:
            row.fraction_id, row.confirmed = row.candidates[0]['fraction_id'], True
    plan = [{'run': r.run_name, 'element': r.element, 'state': r.state, 'match': r.match_status,
                 'fraction_id': r.fraction_id, 'confirmed': r.confirmed,
                 'files': [{'kind': f['kind'], 'name': f['original_name'], 'sha256': f['sha256']} for f in r.files]} for r in rows]
    fraction_ids = sorted({r.fraction_id for r in rows if r.confirmed and r.fraction_id})
    if not fraction_ids:
        return {'dry_run': dry_run, 'attach': plan, 'publish': [], 'revisions': [], 'undecided': [], 'skipped': []}
    if dry_run:
        publication = []
        grouped = {}
        for row in rows:
            if row.confirmed and row.fraction_id:
                grouped.setdefault(row.fraction_id, []).append(row)
        for overview in client.overview(fraction_ids=fraction_ids):
            runs = fraction_runs(client, overview)
            preview = {**overview, 'runs': runs}
            item, _, _ = _publication_plan(overview, _preview_runs(preview, grouped[overview['fraction_id']]), selections, trip_selections)
            publication.append(item)
        return {'dry_run': True, 'attach': plan, 'publish': publication, 'selections': selections or {},
                'trip_selections': trip_selections or {}, 'make_current': make_current}
    acquisitions = attach_runs(client, lab_id, rows)
    if any(a.get('queued') for a in acquisitions):
        return {'attach': plan, 'queued': acquisitions}
    revisions, skipped, undecided, publication, decided = [], [], [], [], []
    for overview in client.overview(fraction_ids=fraction_ids):
        runs = fraction_runs(client, overview)
        overview = {**overview, 'runs': runs, 'runs_truncated': False}
        item, chosen, trips = _publication_plan(overview, runs, selections, trip_selections)
        publication.append(item)
        if item['issues']:
            undecided.append(item)
        elif not chosen:
            skipped.append({'fraction_id': overview['fraction_id'], 'fraction_name': item['fraction_name'],
                            'reason': 'No usable workbook'})
        else:
            decided.append((overview, chosen, trips))
    overviews = [overview for overview, _, _ in decided]
    parent_ids = [o['current_ratio']['id'] for o in overviews if o.get('current_ratio')]
    parents = publication_details(client, overviews, parent_ids=parent_ids)
    if not set(parent_ids).issubset(parents):
        raise DatabaseError('An opened parent revision is missing or no longer visible. Refresh before publishing.')
    links = client.publication_links(overviews)
    dependencies = {}
    for overview, chosen, trips in decided:
        parent = overview.get('current_ratio')
        fraction, context = load_fraction(client, overview, chosen, trip_selections=trips,
                                          parent_detail=parents.get(parent['id']) if parent else None)
        state = SessionState(fractions=[fraction])
        spec = prepare_database_publication(client, fraction, context, state, author_id=author_id, allow_legacy=allow_legacy,
                                            overview=overview, link=links[overview['fraction_id']],
                                            details=parents, dependencies=dependencies)
        key = queue_publication(client, spec, make_current=make_current)
        revisions.append(send_publication(client, key))
    return {'attach': plan, 'publish': publication, 'revisions': revisions, 'skipped': skipped, 'undecided': undecided}


def saved_server():
    """Qt-free copy of the last connection address, never credentials."""
    try:
        return json.loads((app_data_dir() / 'database' / 'connection.json').read_text())['server']
    except (OSError, ValueError, KeyError):
        raise ValueError('Connect in the app first, or supply --server for the existing connection') from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folders', nargs='*', type=Path)
    parser.add_argument('--server', help='Existing upbdb connection address (never read from a link)')
    parser.add_argument('--lab-id')
    parser.add_argument('--author-id', help='Authenticated account UUID; otherwise read from accounts/me')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--confirm-unique', action='store_true', help='Explicitly confirm every unique name suggestion')
    parser.add_argument('--matches', type=Path, help='JSON object mapping exact run names to explicitly chosen fraction UUIDs')
    parser.add_argument('--selection', type=Path, help='JSON {fraction_uuid: {Pb|U: workbook file UUID or exact name}} for reruns')
    parser.add_argument('--trip-selection', type=Path, help='JSON {fraction_uuid: {Pb|U: trip file UUID/name or null}} for multiple projects')
    parser.add_argument('--make-current', action='store_true')
    parser.add_argument('--archive-per-ratio', action='store_true', help='Publish a labelled frozen archive, never a certified reduction')
    parser.add_argument('--require-shared-masks', action='store_true', help='Refuse retained legacy per-ratio masks instead of publishing strict replay')
    parser.add_argument('--flush-outbox', action='store_true')
    args = parser.parse_args(argv)
    try:
        server = normalize_server(args.server or saved_server())
        automation_token = os.environ.get('UPBDB_TOKEN', '').strip()
        client = Client(server, **({'token_store': ProcessTokenStore(server, automation_token)} if automation_token else {}))
        client.use_token()  # OS keychain/process token; no command-line password or token.
        if args.flush_outbox:
            result = {'outbox': flush_outbox(client)}
        else:
            if not args.lab_id or not args.folders:
                parser.error('folders and --lab-id are required unless --flush-outbox is used')
            result = attach_and_publish(client, args.folders, lab_id=args.lab_id,
                author_id=args.author_id or client.account.get('id'), confirm_unique=args.confirm_unique,
                matches=json.loads(args.matches.read_text()) if args.matches else None,
                selections=json.loads(args.selection.read_text()) if args.selection else None,
                trip_selections=json.loads(args.trip_selection.read_text()) if args.trip_selection else None,
                dry_run=args.dry_run, make_current=args.make_current, allow_legacy=args.archive_per_ratio and not args.require_shared_masks)
        print(canonical_json(result))
        if not args.dry_run and result.get('undecided'):
            for item in result['undecided']:
                print('; '.join(item['issues']), file=sys.stderr)
            return 1
        return 0
    except (DatabaseError, ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
