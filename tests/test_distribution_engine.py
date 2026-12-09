"""Synthetic distribution, objective-rule, replay and export coverage."""
import csv
import io
import json
from dataclasses import replace

import numpy as np
import pytest

from rawtims.analysis import Analysis, replay
from rawtims.contract import csv_text, parse_csv_text
from rawtims.distribution import (
    PrecisionCache,
    chi2_quantile,
    describe,
    distribution,
    two_clusters,
)
from rawtims.expected_sigma import (
    ExpectedUnavailable,
    NoiseInputs,
    compute_expected_sigma,
)
from rawtims.exports import cycles_csv_text
from rawtims.filter_provenance import filter_rule_json, spread_json
from rawtims.fractions import Fraction, filter_rule_text
from rawtims.readers import open_run
from rawtims.rules import RuleProposal, propose_expected
from rawtims.session import SessionState, load_session, save_session
from scripts.make_raw_fixture import synthetic_raw, write_synthetic_workbook
from tests.expected_sigma_simulator import simulate


def test_gls_shared_blank_limits_and_quantiles():
    assert chi2_quantile(.95, 2) == pytest.approx(-2*np.log(.05), abs=1e-12)
    assert chi2_quantile(.975, 10) == pytest.approx(20.483177350807388, abs=1e-10)
    rng = np.random.default_rng(61208)
    y = 2+rng.normal(size=228)
    independent = describe(y, np.eye(228))
    correlated = describe(y, np.eye(228)+.7*np.ones((228, 228)))
    assert correlated.mean == pytest.approx(y.mean())
    assert correlated.q == pytest.approx(independent.q)
    assert correlated.mean_se**2 == pytest.approx(1/228+.7)
    np.testing.assert_allclose(correlated.standardized_residuals, independent.standardized_residuals)
    assert correlated.nu == 227 and correlated.detrended_nu == 226
    assert len(correlated.qq_normal) == len(correlated.qq_observed) == 9


def test_spread_drift_two_cluster_flags_never_reject():
    rng = np.random.default_rng(17)
    n = 228
    clean = rng.normal(size=n)
    cov = np.eye(n)
    assert "spread" in describe(2*clean, cov).flags
    drift = describe(clean + np.linspace(-4, 4, n), cov)
    assert "drift" in drift.flags and drift.drift_p < .001
    labels = np.tile([-1., 1.], n//2)
    rng.shuffle(labels)
    clusters = describe(clean+3*labels, cov)
    assert "two_clusters" in clusters.flags
    assert not two_clusters(np.ones(60))["flag"]
    assert not two_clusters(np.arange(49))["flag"]


def test_precision_mask_downdate_matches_full_inverse():
    rng = np.random.default_rng(42)
    a = rng.normal(size=(30, 30))
    c = a@a.T+np.eye(30)
    cache = PrecisionCache(c)
    for excluded in ([3], [2, 4, 7], list(range(20))):
        rows = np.setdiff1d(np.arange(30), excluded)
        np.testing.assert_allclose(cache.subset(rows), np.linalg.inv(c[np.ix_(rows, rows)]), atol=2e-14)


def test_default_4_sigma_chauvenet_one_pass_and_threshold_validation(tmp_path):
    analysis = simulate(tmp_path, n=60, outlier_cycle=7)
    model = compute_expected_sigma(analysis)
    keys = ["206/205 D"]
    y = np.full((60, 1), 2.)
    # Known variance creates a fixed width even if empirical scatter is huge.
    model.factors = {keys[0]: np.eye(60)*.01}
    model._covariance.clear()
    y[4] += .10
    include = np.ones(y.shape, bool)
    for name in ("expected_sigma_k", "expected_chauvenet"):
        p = propose_expected(name, y, include, keys, model)
        assert p.cycles == (4,) and p.params["passes"] == 1
        assert p.scope == "run"
    with pytest.raises(ValueError):
        propose_expected("expected_sigma_k", y, include, keys, model, k=float("nan"))


def test_shared_selection_preview_staleness_history_and_reinclude(tmp_path):
    analysis = simulate(tmp_path, n=60, outlier_cycle=7)
    before = analysis.included.copy()
    proposal = analysis.propose_expected_sigma_k(k=3)
    assert proposal.params["k"] == 3 and proposal.params["version"] == 1
    assert proposal.params["model_id"] == "expected-sigma/1"
    assert proposal.params["input_hash"] and proposal.params["mask_hash"] and proposal.params["data_hash"]
    assert all(rows == proposal.cycles for rows in proposal.targets.values())
    assert 7 in proposal.cycles and all(7 in rows for rows in proposal.targets.values())
    restored = RuleProposal.from_dict(proposal.to_dict())
    assert restored.to_dict() == proposal.to_dict()
    op = analysis.apply_rule(proposal)
    after = analysis.included.copy()
    analysis.undo()
    np.testing.assert_array_equal(analysis.included, before)
    analysis.redo()
    np.testing.assert_array_equal(analysis.included, after)
    assert op["targets"] == {k: list(v) for k, v in proposal.targets.items()}
    back = replay(analysis.run, analysis.history)
    np.testing.assert_array_equal(back.included, after)
    # Re-inclusion is a later explicit shared edit and is also replayed verbatim.
    analysis.toggle_cycles([0], include=True)
    np.testing.assert_array_equal(replay(analysis.run, analysis.history).included, analysis.included)
    stale = analysis.propose_expected_sigma_k()
    analysis.toggle_cycles([1], include=False)
    with pytest.raises(ValueError, match="stale"):
        analysis.apply_rule(stale)
    with pytest.raises(ValueError, match="whole-run"):
        analysis.propose_expected_sigma_k(scope="block")
    assert "expected σ" in filter_rule_text(analysis)
    payload = json.loads(filter_rule_json(analysis))
    assert payload["operations"][0]["targets"] == op["targets"]
    csv_rows = list(csv.DictReader(io.StringIO(cycles_csv_text(analysis))))
    assert csv_rows[0]["Filter Rule JSON"] == filter_rule_json(analysis)
    free = analysis.propose_expected_sigma_k(['206/208 F H1'], synced=False)
    assert not free.synced and free.free_synced is False and 'per function' in free.describe()


def test_multiple_block_diagnostics_and_run_rule_scope(tmp_path):
    analysis = simulate(tmp_path, n=228, blocks=4, interpolate=True)
    key = "206/205 D"
    result = analysis.distribution(key)
    assert result.run.n == 228 and {b.n for b in result.blocks.values()} == {57}
    analysis.toggle_cycles([0], include=False)
    edited = analysis.distribution(key)
    assert edited.blocks[1].n == 56 and edited.blocks[2].n == 57
    proposal = analysis.propose_expected_sigma_k()
    assert proposal.scope == "run" and proposal.params["counts"][key] == 227


def test_run_block_statistics_cache_and_unavailable(tmp_path):
    analysis = simulate(tmp_path, n=60, interpolate=True)
    mask = analysis.included.copy()
    first = analysis.distribution("206/205 D")
    assert first is analysis.distribution("206/205 D")
    np.testing.assert_array_equal(mask, analysis.included)
    analysis.toggle_cycles([0], include=False)
    second = analysis.distribution("206/205 D")
    assert first is not second and second.run.n == 59
    assert second.blocks[1].n == 59
    direct = distribution(analysis, "206/205 D", analysis.expected_sigma())
    assert direct.run.q == pytest.approx(second.run.q)
    assert json.loads(spread_json(analysis))["ratios"]["206/205 D"]["run"]["n"] == 59
    analysis.run = replace(analysis.run, reduction_parameters=replace(analysis.run.reduction_parameters, route="workbook"))
    analysis._derive()
    with pytest.raises(ExpectedUnavailable, match="expected unavailable"):
        analysis.propose_expected_sigma_k()


def test_objective_session_noise_inputs_and_old_session_compatibility(tmp_path, monkeypatch):
    folder, params = synthetic_raw(tmp_path, cycles=5)
    xls = write_synthetic_workbook(folder, params)
    analysis = Analysis(open_run(xls))
    analysis.set_reduction_parameters(params, noise_inputs=NoiseInputs(temperature_k=300))
    analysis.apply_rule(analysis.propose_expected_sigma_k(min_n=2))
    analysis.apply_rule(analysis.propose_expected_chauvenet(min_n=2))
    analysis.undo()
    path = save_session(SessionState(fractions=[Fraction("synthetic", pb=analysis)]), tmp_path/"objective.rawtims")
    # Session replay must never run a criterion or regenerate its targets.
    monkeypatch.setattr("rawtims.rules.propose_expected", lambda *a, **k: pytest.fail("rule rerun during replay"))
    loaded, problems = load_session(path)
    assert not problems
    back = loaded.fractions[0].pb
    np.testing.assert_array_equal(back.included, analysis.included)
    assert back.can_redo and back.expected_sigma().input_hash == analysis.expected_sigma().input_hash
    back.redo()
    back.undo()
    assert back.run.provenance["expected_sigma_inputs"]["temperature_k"] == 300
    # Optional JSON columns survive a contract round-trip, including unknown ones.
    from rawtims.contract import FractionRow
    payload = filter_rule_json(back)
    row = FractionRow({"Contract": "idtims-fractions/1", "Fraction ID": "synthetic", "Pb Filter Rule JSON": payload})
    assert parse_csv_text(csv_text([row]))[0].get("Pb Filter Rule JSON") == payload
    old = Analysis(open_run(xls))
    path = save_session(SessionState(fractions=[Fraction("synthetic", pb=old)]), tmp_path/"old.rawtims")
    document = json.loads(path.read_text())
    for key in ("initial_reduction_parameters", "reduction_parameters", "reduction_provenance"):
        document["runs"][0].pop(key, None)
    path.write_text(json.dumps(document))
    loaded, problems = load_session(path)
    assert not problems and loaded.fractions[0].pb.history == []


def test_contract_and_review_table_provenance_including_long_xlsx(tmp_path):
    from datetime import UTC, datetime

    from openpyxl import load_workbook

    from rawtims.fractions import fraction_row
    from rawtims_gui.table_exports import tables, write_xlsx
    analysis = simulate(tmp_path, n=60, outlier_cycle=7)
    analysis.apply_rule(analysis.propose_expected_sigma_k())
    fraction = Fraction("SYNTHETIC", pb=analysis)
    row = fraction_row(fraction, datetime.now(UTC))
    payload = filter_rule_json(analysis)
    assert row.get("Pb Filter Rule JSON") == payload
    assert json.loads(row.get("Pb Spread vs Expected JSON"))["schema"] == "filament-spread/1"
    data = tables([row], [fraction])
    column = data["Cycles"][0].index("Filter Rule JSON")
    assert all(c[column] == payload for c in data["Cycles"][1:])
    # A valid, long audit string must survive Excel's cell limit intact.
    row.values["Notes"] = "synthetic " * 4000
    path = write_xlsx(tmp_path/"synthetic.xlsx", [row], [fraction])
    book = load_workbook(path, read_only=True)
    try:
        restored = ''.join(r[2] for r in list(book["Long Text"].values)[1:])
        assert restored == row.get("Notes")
        records = list(book["Provenance"].values)
        assert records[1][records[0].index("Filter Rule JSON")] == payload
    finally:
        book.close()


def test_invalid_cycle_does_not_disable_valid_cycles(tmp_path):
    with np.errstate(divide='ignore', invalid='ignore'):
        analysis = simulate(tmp_path, 'U', n=60, zero_u_denominator_cycle=7)
    model = analysis.expected_sigma()
    model.require('265/267')
    assert np.isnan(model.sigma('265/267')[7])
    assert analysis.distribution('265/267').run.n == 59
    assert analysis.propose_expected_sigma_k(['265/267']).params['counts']['265/267'] == 59


def test_modified_proposal_and_source_changes_are_blocked(tmp_path):
    analysis = simulate(tmp_path, n=60, outlier_cycle=7)
    proposal = analysis.propose_expected_sigma_k()
    proposal.params['k'] = 3
    with pytest.raises(ValueError, match='modified'):
        analysis.apply_rule(proposal)
    proposal = analysis.propose_expected_sigma_k()
    path = tmp_path/'SYNTHETIC.raw'/'_FUNC001.DAT'
    content = bytearray(path.read_bytes())
    content[-1] ^= 1
    path.write_bytes(content)
    with pytest.raises(ValueError, match='SHA-256'):
        analysis.apply_rule(proposal)
    assert analysis.history == []


def test_one_available_ratio_can_share_targets_with_unavailable_diagnostics(tmp_path):
    original = simulate(tmp_path, n=60, outlier_cycle=7)
    run = replace(original.run, provenance={**original.run.provenance, 'expected_sigma_inputs': {}})
    analysis = Analysis(run)
    # Loose Faraday temperature diagnostics no longer disable the strict detector.
    assert analysis.propose_expected_sigma_k()
    with pytest.raises(ExpectedUnavailable, match='temperature'):
        analysis.propose_expected_sigma_k(['208/205 D'])
    proposal = analysis.propose_expected_sigma_k(['206/205 D'])
    assert 7 in proposal.cycles
    assert '208/205 D' not in proposal.group_keys
    analysis.apply_rule(proposal)
    assert all(not analysis.included[7, analysis.index(k)] for k in analysis.group_keys)
