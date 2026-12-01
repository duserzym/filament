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


def attach_and_publish(client, folders, *, lab_id, author_id, confirm_unique=False, matches=None,
                       selections=None, trip_selections=None, dry_run=False, make_current=False, allow_legacy=True):
    """Notebook/headless path; mappings key local run names, choices key fraction UUID/Pb|U.

    No UI imports. Ambiguous matches stay unlinked; reruns require an explicit
    workbook ID/name. Dry run reads catalogues but never writes or uploads.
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
    if dry_run:
        fractions = sorted({r.fraction_id for r in rows if r.confirmed and r.fraction_id})
        publication = []
        for fraction_id in fractions:
            usable = [r for r in rows if r.fraction_id == fraction_id and r.confirmed and r.state == 'usable']
            trip_choices, trip_replay = [], []
            for run in usable:
                projects = [f['original_name'] for f in run.files if f['kind'] == 'trip']
                requested = (trip_selections or {}).get(fraction_id, {})
                required = len(projects) > 1 and run.element not in requested
                selected = requested.get(run.element) if run.element in requested else (projects[0] if len(projects) == 1 else None)
                trip_choices.append({'element': run.element, 'run': run.run_name, 'projects': projects,
                                     'choice_required': required, 'selected': selected})
                if selected:
                    trip_replay.append(selected)
            publication.append({'fraction_id': fraction_id,
                'workbooks': {e: [f['original_name'] for r in usable if r.element == e for f in r.files if f['kind'] == 'xls'] for e in ('Pb', 'U')},
                'trip_replay': trip_replay, 'trip_choices': trip_choices,
                'trip_choice_required': any(c['choice_required'] for c in trip_choices),
                'warnings': ['Pb-only fraction: U run is unavailable'] if not any(r.element == 'U' for r in usable) else []})
        return {'dry_run': True, 'attach': plan, 'publish': publication, 'selections': selections or {},
                'trip_selections': trip_selections or {}, 'make_current': make_current}
    acquisitions = attach_runs(client, lab_id, rows)
    if any(a.get('queued') for a in acquisitions):
        return {'attach': plan, 'queued': acquisitions}
    fraction_ids = sorted({r.fraction_id for r in rows if r.confirmed and r.fraction_id})
    revisions, skipped = [], []
    overviews = client.overview(fraction_ids=fraction_ids)
    parent_ids = [o['current_ratio']['id'] for o in overviews if o.get('current_ratio')]
    parents = publication_details(client, overviews, parent_ids=parent_ids)
    if not set(parent_ids).issubset(parents):
        raise DatabaseError('An opened parent revision is missing or no longer visible. Refresh before publishing.')
    links = client.publication_links(overviews)
    dependencies = {}
    for overview in overviews:
        runs = fraction_runs(client, overview)
        overview = {**overview, 'runs': runs, 'runs_truncated': False}
        chosen, trips = {}, {}
        for element in ('Pb', 'U'):
            choices = workbook_choices(runs, element)
            requested = (selections or {}).get(overview['fraction_id'], {}).get(element)
            if requested:
                choices = [(a, f) for a, f in choices if requested in (f['id'], f['original_name'])]
            if len(choices) > 1:
                raise ValueError(f"{overview['fraction_id']} {element}: reruns need an explicit --selection")
            if requested and not choices:
                raise ValueError('Requested workbook is not attached: ' + requested)
            if choices:
                a, f = choices[0]
                chosen[element] = f['id']
                attached = [t for t in a['files'] if t['kind'] == 'trip']
                requested_trips = (trip_selections or {}).get(overview['fraction_id'], {})
                if element in requested_trips:
                    requested_trip = requested_trips[element]
                    attached = [t for t in attached if requested_trip in (t['id'], t['original_name'])] if requested_trip else []
                    if requested_trip and not attached:
                        raise ValueError('Requested Tripoli project is not attached to the chosen workbook')
                if len(attached) > 1:
                    raise ValueError('Several attached Tripoli projects; choose explicitly with --trip-selection')
                if attached:
                    trips[element] = attached[0]['id']
        if not chosen:
            skipped.append({'fraction_id': overview['fraction_id'], 'reason': 'No usable workbook'})
            continue
        parent = overview.get('current_ratio')
        fraction, context = load_fraction(client, overview, chosen, trip_selections=trips,
                                          parent_detail=parents.get(parent['id']) if parent else None)
        state = SessionState(fractions=[fraction])
        spec = prepare_database_publication(client, fraction, context, state, author_id=author_id, allow_legacy=allow_legacy,
                                            overview=overview, link=links[overview['fraction_id']],
                                            details=parents, dependencies=dependencies)
        key = queue_publication(client, spec, make_current=make_current)
        revisions.append(send_publication(client, key))
    return {'attach': plan, 'revisions': revisions, 'skipped': skipped}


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
                dry_run=args.dry_run, make_current=args.make_current, allow_legacy=not args.require_shared_masks)
        print(canonical_json(result))
        return 0
    except (DatabaseError, ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
