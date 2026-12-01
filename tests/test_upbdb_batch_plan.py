"""Synthetic multi-fraction plans and partial publication; no private fixtures."""
import json
from copy import deepcopy
from uuid import UUID

import pytest
from test_database_shared_round import legacy_projects
from test_upbdb import MemoryTokens
from test_upbdb_reduction import outputs
from upbdb_fake import AUTHOR, FRACTION, LAB, FakeServer

from rawtims.upbdb import Client
from rawtims.upbdb_publish import attach_and_publish
from scripts.make_synthetic_fixtures import pb_202_workbook, u_oxide_workbook, write_xls


@pytest.fixture
def batch(tmp_path):
    server, tokens = FakeServer(), MemoryTokens()
    tokens.set('https://synthetic.invalid', 'synthetic')
    client = Client('https://synthetic.invalid', cache_dir=tmp_path / 'cache', transport=server, token_store=tokens)
    client.use_token()
    folders, matches, projects = [], {}, {}
    ids = [FRACTION, str(UUID(int=20)), str(UUID(int=21))]
    for index, fraction_id in enumerate(ids, 1):
        root = tmp_path / f'z{index}'
        root.mkdir()
        folder = outputs(root, uranium=index != 3)
        for file in list(folder.glob('*.xls')):
            target = file.with_name(file.name.replace('z1', f'z{index}'))
            file.rename(target)
            if index > 1:
                sheets = pb_202_workbook() if ' Pb-' in target.name else u_oxide_workbook()
                sheets[1][1][99, 0] = f'SYNTHETIC fraction z{index}'
                write_xls(target, sheets)
        if index < 3:
            projects[fraction_id] = legacy_projects(folder)
        context = deepcopy(server.fraction_contexts[FRACTION])
        context.update(id=fraction_id, name=f'z{index}')
        server.fraction_contexts[fraction_id] = context
        if index == 2:
            original_u = next(p for p in folder.glob('*.xls') if ' U-' in p.name)
            rerun = folder / original_u.name.replace(' U-', ' U_2-')
            sheets = u_oxide_workbook()
            sheets[1][1][99, 0] = 'SYNTHETIC rerun'
            write_xls(rerun, sheets)
        matches.update({p.name: fraction_id for p in folder.glob('*.xls')})
        folders.append(folder)
    selected_u = next(p.name for p in folders[1].glob('*.xls') if ' U-' in p.name)
    kwargs = {'lab_id': LAB, 'author_id': AUTHOR, 'matches': matches,
              'selections': {ids[1]: {'U': selected_u}},
              'trip_selections': {ids[1]: {'U': projects[ids[1]][0]}}}
    return client, server, folders, ids, projects, kwargs


def test_dry_plan_names_every_fraction_and_honors_rerun_selection(batch):
    client, server, folders, ids, projects, kwargs = batch
    result = attach_and_publish(client, folders, dry_run=True, **kwargs)
    plan = {p['fraction_id']: p for p in result['publish']}
    assert set(plan) == set(ids) and not server.acquisitions and not server.ratios
    for index, fraction_id in enumerate(ids, 1):
        assert plan[fraction_id]['fraction_name'] == f'SYNTHETIC z{index}'
        assert [c['element'] for c in plan[fraction_id]['trip_choices']] == ['Pb', 'U']
    undecided = plan[ids[0]]
    assert not undecided['ready'] and undecided['trip_choice_required']
    assert all(name in undecided['warnings'][0] for name in projects[ids[0]])
    assert not undecided['trip_replay']
    decided = plan[ids[1]]
    u = next(c for c in decided['trip_choices'] if c['element'] == 'U')
    assert decided['ready'] and not u['choice_required']
    assert sorted(u['projects']) == sorted(projects[ids[1]])
    assert all(p['id'] is None for p in u['project_files'])  # Not server IDs before upload.
    assert u['workbook'] == kwargs['selections'][ids[1]]['U']
    assert decided['trip_replay'] == [projects[ids[1]][0]]  # Once, even with a rerun.
    assert plan[ids[2]]['ready'] and 'Pb-only' in plan[ids[2]]['warnings'][0]
    assert not any(r[0] != 'GET' and not r[1].endswith('/suggest-links') for r in server.requests)


def test_live_publishes_decided_fractions_and_names_undecided(batch):
    client, server, folders, ids, projects, kwargs = batch
    result = attach_and_publish(client, folders, **kwargs)
    assert {r['fraction_id'] for r in result['revisions']} == set(ids[1:])
    assert len(result['undecided']) == 1
    unresolved = result['undecided'][0]
    assert unresolved['fraction_name'] == 'SYNTHETIC z1'
    assert all(name in unresolved['issues'][0] for name in projects[ids[0]])
    assert len(server.ratios) == 2
    assert sum('/tims/batches/' in r[1] for r in server.requests) == 1
    preview = attach_and_publish(client, folders, dry_run=True, **kwargs)
    decided = next(p for p in preview['publish'] if p['fraction_id'] == ids[1])
    assert decided['trip_replay'] == [projects[ids[1]][0]]
    assert len(next(c for c in decided['trip_choices'] if c['element'] == 'U')['projects']) == 2
    assert all(p['id'] for c in decided['trip_choices'] for p in c['project_files'])
    # Resolve the remaining fraction explicitly; already-published fractions are no-ops.
    kwargs['trip_selections'][ids[0]] = {'U': None}
    finished = attach_and_publish(client, folders, **kwargs)
    assert not finished['undecided'] and len(finished['revisions']) == 3 and len(server.ratios) == 3
    assert sum(bool(r.get('unchanged')) for r in finished['revisions']) == 2


def test_cli_partial_result_is_json_and_nonzero_with_named_candidates(batch, tmp_path, monkeypatch, capsys):
    import rawtims.upbdb_publish as publish
    client, server, folders, _ids, projects, kwargs = batch
    monkeypatch.setattr(publish, 'Client', lambda *args, **kw: client)
    monkeypatch.delenv('UPBDB_TOKEN', raising=False)
    argv = [str(p) for p in folders] + ['--server', client.server, '--lab-id', LAB]
    for option, key in (('--matches', 'matches'), ('--selection', 'selections'), ('--trip-selection', 'trip_selections')):
        file = tmp_path / (key + '.json')
        file.write_text(json.dumps(kwargs[key]))
        argv += [option, str(file)]
    assert publish.main(argv) == 1
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert len(result['revisions']) == 2 and len(server.ratios) == 2
    assert 'SYNTHETIC z1 U' in captured.err and '--trip-selection' in captured.err
    assert all(name in captured.err for name in projects[FRACTION])


def test_project_from_other_rerun_is_not_silently_skipped(batch):
    client, _server, folders, ids, _projects, kwargs = batch
    rerun = next(p.name for p in folders[1].glob('*.xls') if ' U_2-' in p.name)
    kwargs['selections'][ids[1]]['U'] = rerun
    result = attach_and_publish(client, folders, dry_run=True, **kwargs)
    fraction = next(p for p in result['publish'] if p['fraction_id'] == ids[1])
    u = next(c for c in fraction['trip_choices'] if c['element'] == 'U')
    assert not fraction['ready'] and not u['projects'] and u['choice_required']
    assert not fraction['trip_replay'] and 'none attached to the chosen workbook' in fraction['issues'][0]


def test_unconfirmed_dry_run_never_reads_the_fraction_catalogue(batch):
    client, server, folders, *_ = batch
    result = attach_and_publish(client, folders, lab_id=LAB, author_id=AUTHOR, dry_run=True)
    assert not result['publish']
    assert not any(r[1].endswith('/fractions') for r in server.requests)
