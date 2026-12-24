"""Synthetic method coverage; no copied acquisition values or identities."""
from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from rawtims.analysis import Analysis, replay
from rawtims.expected_sigma import ExpectedUnavailable, compute_expected_sigma
from rawtims.fractions import Fraction, fraction_row
from rawtims.mapping import MethodMapping
from rawtims.readers import UnsupportedFile, open_run
from rawtims.readers.ionvantage_raw import decode_raw, rejection_mean, U_DALY_METHODS
from rawtims.reduction_params import as_acquired
from rawtims.reprocess import reprocess
from rawtims.session import SessionState, load_session, save_session
from tests.daly_fixture import PB_VARIABLE_METHOD, daly_fixture, truncate_scans


METHOD_CASES = [
    ("U", "U oxide 270-265_Daly_250 ratios", 15),
    ("U", "U oxide 270-265_Daly_225 ratios", 15),
    ("U", "U oxide 270-265_Daly_150 ratios", 15),
    ("U", "U oxide 270-265_Daly_300 ratios", 15),
    ("Pb", "Pb 202-205 Daly 160 ratios wo 208", 17),
    ("Pb", PB_VARIABLE_METHOD, 19),
]


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
@pytest.mark.parametrize("route", ["workbook", "raw"])
def test_routes_identity_and_injected_dead_time(tmp_path, element, method, rows, route):
    folder, path, p, expected, _ = daly_fixture(tmp_path, element, method=method)
    run = open_run(path)
    assert as_acquired(run) == p
    identity = reprocess(run, p)
    assert identity.values.tobytes() == run.values.tobytes()
    assert identity.keys == run.keys
    target = replace(p, route=route, daly_dead_time_ns=43.125)
    result = reprocess(run, target)
    columns, times = expected(target.daly_dead_time_ns)
    assert result.keys == run.keys
    for key, column in columns.items():
        np.testing.assert_allclose(result.column(key), column, rtol=2e-14, atol=1e-12, err_msg=key)
    # Recover the injected tau, independently, in ns (zero baseline/constant scans).
    mass, rate = (265, 100000.) if element == "U" else (206, 240000.)
    beam = result.column(str(mass) if element == "U" else f"{mass} D")
    recovered = (1/rate-1/beam)*1e9
    np.testing.assert_allclose(recovered, target.daly_dead_time_ns, rtol=0, atol=1e-9)
    if route == "raw":
        np.testing.assert_allclose(result.time, times, rtol=0, atol=1e-12)
        assert result.provenance["workbook_comparison"]["max_relative_difference"] < 1e-12
        assert result.decoded_acquisition.noise_trace is not None
    else:
        for key in ("Tl205 S2 int", "Pb206+At206 S2 int", "Pb208 S4 int", "Pb208 S5 int") if element == "Pb" else ():
            assert result.column(key).tobytes() == run.column(key).tobytes()


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_precycles_each_block_and_measured_baselines(tmp_path, element, method, rows):
    _, path, p, expected, _ = daly_fixture(tmp_path, element, method=method, blocks=2, drift=True, baseline=20)
    result = reprocess(path, replace(p, route="raw", daly_dead_time_ns=41))
    columns, times = expected(41)
    assert result.n_cycles == (2*rows)
    np.testing.assert_array_equal(result.block, np.repeat([1, 2], result.n_cycles//2))
    np.testing.assert_allclose(result.time, times, rtol=0, atol=1e-12)
    for key, column in columns.items():
        np.testing.assert_allclose(result.column(key), column, rtol=1e-13, atol=1e-10, err_msg=key)


@pytest.mark.parametrize("route", ["workbook", "raw"])
def test_u_families_alpha_and_ambiguous_change(tmp_path, route):
    _, path, p, expected, write = daly_fixture(tmp_path)
    result = reprocess(path, replace(p, route=route, daly_dead_time_ns=42))
    assert result.function("233/235 oxide R18 0.002").metadata["oxide_r18"] == .002
    assert result.function("233/235 oxide R18 0.00206").metadata["oxide_r18"] == .00206
    with pytest.raises(ValueError, match="ambiguous.*multiple"):
        reprocess(path, replace(p, route=route, oxide_r18=.003))
    columns, times = expected(p.daly_dead_time_ns)
    columns["Alpha"] = columns["Alpha"].copy()
    columns["Alpha"][0] += .001
    write(columns, times)
    with pytest.raises(UnsupportedFile, match="not constant"):
        reprocess(path, replace(p, route=route, daly_dead_time_ns=42))


def test_u_single_family_changed_r18(tmp_path):
    _, path, p, _, _ = daly_fixture(tmp_path, families=(.00206,))
    result = reprocess(path, replace(p, oxide_r18=.003))
    x, y, z = (result.column(str(m)) for m in (265, 267, 270))
    np.testing.assert_array_equal(result.column("233/235 oxide R18 0.00206"), x/(y-2*.003*x))
    np.testing.assert_array_equal(result.column("238/235 oxide R18 0.00206"), z/(y-2*.003*x))
    assert result.function("233/235 oxide R18 0.00206").metadata["oxide_r18"] == .003


def test_u_partial_terminal_cycle_retains_invalid_row(tmp_path):
    folder, path, p, _, _ = daly_fixture(tmp_path)
    truncate_scans(folder, 6)  # complete 265, four 267 scans, no 270
    result = reprocess(path, replace(p, route="raw", daly_dead_time_ns=42))
    assert result.n_cycles == 15 and np.isnan(result.values[-1]).all()
    assert result.invalid[-1].all() and not result.invalid[:-1].any()
    assert any("invalid/missing terminal raw row" in w for w in result.warnings)
    assert result.time[-1] == open_run(path).time[-1]
    assert result.decoded_acquisition.noise_trace is not None


@pytest.mark.parametrize("source", ["extern", "current"])
@pytest.mark.parametrize("selected", U_DALY_METHODS)
@pytest.mark.parametrize("other", ["U oxide 270-265_Daly_225 ratios", "U oxide 270-265_Ax-L2_300 ratios"])
def test_two_ief_metadata_selection(tmp_path, source, selected, other):
    folder, path, p, _, _ = daly_fixture(tmp_path, method=selected)
    first = next(folder.glob("*.ief"))
    other = U_DALY_METHODS[0] if selected == other else other
    (folder/(other+".ief")).write_bytes(first.read_bytes())
    with pytest.raises(UnsupportedFile, match="ambiguous"):
        decode_raw(folder, p)
    if source == "extern":
        (folder/"_extern.inf").write_text(f"Parameters for SYNTHETIC\\{selected}.EXP\n")
    else:
        (folder/"MLCURTXT.TXT").write_text(f"MS File=SYNTHETIC\\{selected}.EXP\n")
    assert decode_raw(folder, p).method == selected
    assert ("_extern.inf" if source == "extern" else "MLCURTXT.TXT") in decode_raw(folder, p).hashes
    assert reprocess(path, replace(p, route="raw")).provenance["raw_method"] == selected


@pytest.mark.parametrize("route", ["workbook", "raw"])
@pytest.mark.parametrize("changed", [False, True])
def test_selected_method_must_match_workbook(tmp_path, route, changed):
    folder, path, p, _, write = daly_fixture(tmp_path)
    first = next(folder.glob("*.ief"))
    other = "U oxide 270-265_Daly_150 ratios"
    (folder/(other+".ief")).write_bytes(first.read_bytes())
    (folder/"_extern.inf").write_text(f"Parameters for SYNTHETIC\\{first.stem}.EXP\n")
    write(method=other)
    params = replace(p, route=route, daly_dead_time_ns=42 if changed else p.daly_dead_time_ns)
    if route == "raw":
        with pytest.raises(UnsupportedFile, match="acquisition method and workbook method disagree"):
            reprocess(path, params)
    else:
        # The workbook stands on its own: it only loses the measured baseline.
        out = reprocess(path, params)
        assert not out.invalid.any()
        assert any("workbook method disagree" in w for w in out.warnings) == changed


def test_single_ief_hashes_ignore_acquisition_selectors(tmp_path):
    from rawtims.readers.ionvantage_raw import input_hashes
    folder, _, p, _, _ = daly_fixture(tmp_path)
    before = input_hashes(folder)
    assert set(before) == {"_FUNC001.DAT", "_FUNC001.IDX", "_FUNC001.STS", "_AcqParams.000",
                           U_DALY_METHODS[0]+".ief"}
    (folder/"_extern.inf").write_text("Parameters for SYNTHETIC\\Missing.EXP\n")
    (folder/"MLCURTXT.TXT").write_text("MS File=SYNTHETIC\\Other.EXP\n")
    assert input_hashes(folder) == before
    assert decode_raw(folder, p).hashes == before


@pytest.mark.parametrize("selector", ["_extern.inf", "MLCURTXT.TXT"])
def test_two_ief_selector_hash_protects_session_replay(tmp_path, selector):
    folder, path, p, _, _ = daly_fixture(tmp_path, "Pb", method=PB_VARIABLE_METHOD)
    first = next(folder.glob("*.ief"))
    (folder/"Unrelated.ief").write_bytes(first.read_bytes())
    metadata = folder/selector
    metadata.write_text(("Parameters for " if selector == "_extern.inf" else "MS File=") +
                        f"SYNTHETIC\\{first.stem}.EXP\n")
    analysis = Analysis(open_run(path))
    analysis.set_reduction_parameters(replace(p, route="raw", daly_dead_time_ns=42))
    analysis.undo()
    session = save_session(SessionState(fractions=[Fraction("synthetic", pb=analysis)]),
                           tmp_path/"synthetic.rawtims")
    loaded, problems = load_session(session)
    assert not problems
    loaded.fractions[0].pb.redo()
    # Even a selector edit that keeps the same choice invalidates saved sources.
    metadata.write_text(metadata.read_text()+"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        analysis.redo()
    assert analysis.can_redo
    loaded, problems = load_session(session)
    assert loaded.fractions[0].pb is None
    assert len(problems) == 1 and "SHA-256" in problems[0].message


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_zero_row_workbook_opens_but_has_no_raw_route(tmp_path, element, method, rows):
    _, path, p, expected, write = daly_fixture(tmp_path, element, method=method)
    columns, times = expected(p.daly_dead_time_ns)
    write({key: values[:0] for key, values in columns.items()}, times[:0])
    assert open_run(path).n_cycles == 0
    assert reprocess(path, replace(p, route="workbook")).n_cycles == 0
    with pytest.raises(UnsupportedFile, match="^the workbook has no cycle rows$"):
        reprocess(path, replace(p, route="raw"))


@pytest.mark.parametrize("element,method", [
    ("U", "U oxide 270-265_Daly_100 ratios"),
    ("Pb", "Pb 202-205 Daly variable unknown ratios wo 208"),
])
def test_unknown_method_with_valid_family_scans_is_refused(tmp_path, element, method):
    folder, _, p, _, write = daly_fixture(tmp_path, element)
    next(folder.glob("*.ief")).rename(folder/(method+".ief"))
    path = write(method=method)
    with pytest.raises(UnsupportedFile, match="unverified"):
        decode_raw(folder, p)
    for route in ("workbook", "raw"):
        with pytest.raises(UnsupportedFile, match="unverified"):
            reprocess(path, replace(p, route=route, daly_dead_time_ns=42))


@pytest.mark.parametrize("method,rows,scans", [
    ("Pb 202-205 Daly 160 ratios wo 208", 17, 630),
    (PB_VARIABLE_METHOD, 19, 690),
])
def test_pb_eight_scan_new_baseline_keeps_one_missing_row(tmp_path, method, rows, scans):
    folder, path, p, expected, write = daly_fixture(tmp_path, "Pb", method=method,
                                                  blocks=2, baseline=20, drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    columns = {key: values[:rows+1] for key, values in columns.items()}
    write(columns, times[:rows+1])
    truncate_scans(folder, scans-8)
    run = open_run(path)
    out = reprocess(run, replace(p, route="raw", daly_dead_time_ns=42))
    assert out.n_cycles == rows+1
    np.testing.assert_array_equal(out.block, [1]*rows+[2])
    assert np.isnan(out.values[-1]).all() and out.invalid[-1].all()
    assert not out.invalid[:-1].any()
    assert out.time[-1] == run.time[-1]
    for key, values in expected(42)[0].items():
        np.testing.assert_allclose(out.column(key)[:-1], values[:rows], rtol=1e-13, atol=1e-10)
    assert any("baseline-only" in w for w in out.warnings)
    assert any("invalid/missing terminal raw row" in w for w in out.warnings)
    workbook = reprocess(run, replace(p, daly_dead_time_ns=42))
    assert not workbook.invalid.any()
    assert not any("zero baseline" in w for w in workbook.warnings)


def test_variable_pb_refuses_short_nonterminal_block(tmp_path):
    folder, _, p, _, _ = daly_fixture(tmp_path, "Pb", blocks=2)
    next(folder.glob("*.ief")).rename(folder/(PB_VARIABLE_METHOD+".ief"))
    with pytest.raises(UnsupportedFile, match="expected at most 21 cycles per block"):
        decode_raw(folder, p)


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_wrong_structures_and_unknown_functions_refused(tmp_path, element, method, rows):
    folder, path, p, expected, write = daly_fixture(tmp_path, element, method=method)
    columns, times = expected(p.daly_dead_time_ns)
    columns["unverified formula"] = np.ones(len(times))
    write(columns, times)
    for route in ("workbook", "raw"):
        with pytest.raises(UnsupportedFile, match="unverified function"):
            reprocess(path, replace(p, route=route, daly_dead_time_ns=42))
    ief = next(folder.glob("*.ief"))
    text = ief.read_text().replace("SET_MAGNET,267", "SET_MAGNET,268") if element == "U" else ief.read_text().replace("SET_MAGNET,202", "SET_MAGNET,201")
    ief.write_text(text)
    with pytest.raises(UnsupportedFile, match="structure"):
        decode_raw(folder, p)


def test_pb_faraday_geometry_must_verify_at_acquired_settings(tmp_path):
    _, path, p, expected, write = daly_fixture(tmp_path, "Pb", drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    columns["Pb208 S4 int"] = columns["Pb208 S4 int"]*1.001
    write(columns, times)
    with pytest.raises(UnsupportedFile, match="Pb208 S4 int disagrees"):
        reprocess(path, replace(p, route="raw", daly_dead_time_ns=42))


def test_u_raw_discrepancy_counts_warning_and_retains_raw(tmp_path):
    _, path, p, expected, write = daly_fixture(tmp_path)
    columns, times = expected(p.daly_dead_time_ns)
    columns["265"] = columns["265"].copy()
    columns["265"][:2] *= 1.001
    write(columns, times)
    result = reprocess(path, replace(p, route="raw"))
    assert any("2 cycles differ" in w for w in result.warnings)
    np.testing.assert_allclose(result.column("265"), expected(p.daly_dead_time_ns)[0]["265"], rtol=1e-15)


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
@pytest.mark.parametrize("route", ["workbook", "raw"])
def test_history_masks_session_parameters_and_noise_refusal(tmp_path, element, method, rows, route):
    _, path, p, _, _ = daly_fixture(tmp_path, element, method=method)
    run = open_run(path)
    a = Analysis(run)
    if element == "U":
        # A workbook with two r18 families needs an explicit contract mapping.
        # FC labels remain subject to the existing oxide-only export refusal.
        a.set_mapping(MethodMapping(run.metadata.method, "U", {
            "233U/235U": {"function": "233/235 oxide R18 0.00206"},
            "238U/235U": {"function": "238/235 oxide R18 0.00206"},
            "238U/233U": {"function": "238/233 oxide"},
        }).apply(a))
    key = "233/235 oxide R18 0.00206" if element == "U" else "206/205 D"
    a.toggle_cycles([0], [key], False)
    mask = a.included.copy()
    changed = replace(p, route=route, daly_dead_time_ns=43)
    a.set_reduction_parameters(changed)
    values = a.values.tobytes()
    np.testing.assert_array_equal(a.included, mask)
    assert a.run.provenance["acquired_daly_dead_time_ns"] == p.daly_dead_time_ns
    a.undo()
    assert a.values.tobytes() == run.values.tobytes()
    a.redo()
    assert a.values.tobytes() == values
    assert replay(run, a.history).values.tobytes() == values
    fraction = Fraction("synthetic", **{element.lower(): a, element.lower()+"_mapping": a.mapping})
    row = fraction_row(fraction, datetime.now(UTC), allow_legacy_per_ratio=True)
    assert row.get(f"{element} Reduction Parameters") == changed.canonical_json()
    state, problems = load_session(save_session(SessionState(fractions=[fraction]), tmp_path/"synthetic.rawtims"))
    assert not problems
    restored = getattr(state.fractions[0], element.lower())
    assert restored.values.tobytes() == values
    np.testing.assert_array_equal(restored.included, mask)
    assert restored.run.reduction_parameters == changed
    model = compute_expected_sigma(a)
    assert not model.available
    with pytest.raises(ExpectedUnavailable, match="not validated" if route == "raw" else "decoded .raw"):
        model.require(key)


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_checker_read_only_both_routes(tmp_path, element, method, rows):
    folder, path, p, _, _ = daly_fixture(tmp_path, element, method=method, baseline=20, drift=True)
    def hashes():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    before = hashes()
    proc = subprocess.run([sys.executable, "scripts/check_daly_routes.py", str(folder), "--dead-time", "43"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout+proc.stderr
    lines = proc.stdout.splitlines()
    assert len(lines) == 3 and "route=workbook" in lines[0] and "route=raw" in lines[1]
    assert all(f"rows={rows}" in line and "invalid_rows=0" in line and
               "max_rel=" in line and "median_change=" in line for line in lines[:2])
    assert "workbook_vs_raw max_abs=" in lines[2] and "max_rel=" in lines[2]
    outputs = [reprocess(path, replace(p, route=route, daly_dead_time_ns=43)).values for route in ("workbook", "raw")]
    difference = np.abs(outputs[0]-outputs[1])
    assert float(lines[2].split("max_abs=")[1].split()[0]) == pytest.approx(difference.max())
    assert float(lines[2].split("max_rel=")[1]) == pytest.approx((difference/np.abs(outputs[0])).max())
    assert before == hashes()


def test_five_scans_two_sample_sd_cannot_reject_an_outlier():
    for x in ([0, 0, 0, 0, 100], [1, 1, 1, 1, 1], [1, 2, 3, 4, 10000]):
        value, keep = rejection_mean(x, return_keep=True)
        assert keep.all() and value == np.mean(x)


@pytest.mark.parametrize("element,method", [("U", U_DALY_METHODS[1]), ("Pb", "Pb 202-205 Daly 175 ratios wo 208")])
def test_additional_stems_both_routes(tmp_path, element, method):
    folder, _, p, expected, write = daly_fixture(tmp_path, element)
    next(folder.glob("*.ief")).rename(folder/(method+".ief"))
    columns, times = expected(p.daly_dead_time_ns)
    path = write(columns, times, method)
    for route in ("workbook", "raw"):
        out = reprocess(path, replace(p, route=route, daly_dead_time_ns=42))
        assert out.metadata.method == method and out.n_cycles == (15 if element == "U" else 17)


def test_static_u_dead_time_has_no_effect_in_either_route(tmp_path, monkeypatch):
    from tests.expected_sigma_simulator import simulate
    a = simulate(tmp_path, "U", n=4)
    run = a.run
    acquired = replace(run.reduction_parameters, route="workbook")
    run.metadata.extra["acquired_reduction_parameters"] = acquired.to_dict()
    monkeypatch.setattr("rawtims.readers.open_run", lambda _: run)
    for route in ("workbook", "raw"):
        old = reprocess(run, replace(acquired, route=route))
        new = reprocess(run, replace(acquired, route=route, daly_dead_time_ns=42))
        assert old.values.tobytes() == new.values.tobytes()


@pytest.mark.parametrize("matches", [True, False])
def test_existing_pb_partial_terminal_requires_workbook_verification(tmp_path, monkeypatch, matches):
    from tests.expected_sigma_simulator import simulate
    a = simulate(tmp_path, "Pb", n=4)
    run = a.run
    acquired = replace(run.reduction_parameters, route="workbook")
    run.metadata.extra["acquired_reduction_parameters"] = acquired.to_dict()
    # The workbook contains only the three complete exported cycles. The last
    # raw cycle now ends during 205, before 206 and 207.
    for name in ("values", "invalid", "cycle", "block", "time"):
        setattr(run, name, getattr(run, name)[:-1])
    if not matches:
        run.values[:, run.function("206/205 D").index] *= 1.01
    folder = Path(run.raw.path).parent
    truncate_scans(folder, 12)
    monkeypatch.setattr("rawtims.readers.open_run", lambda _: run)
    target = replace(acquired, route="raw", daly_dead_time_ns=42)
    if matches:
        out = reprocess(run, target)
        assert out.n_cycles == 3
        assert any("partial terminal Pb cycle ignored" in w for w in out.warnings)
    else:
        with pytest.raises(UnsupportedFile, match="complete cycles fail workbook verification"):
            reprocess(run, target)


@pytest.mark.parametrize("element,digest", [
    ("Pb", "4045b3fdf216aef5471061ef729e1c390e9692d7863afab429b98f03a87fbce6"),
    ("U", "ece729bd919095842d8c83fa756fe443fec966e92cd6e33c66b40848bc292bdf"),
])
def test_existing_decoder_bits_match_prechange_synthetic_results(tmp_path, element, digest):
    from scripts.make_raw_fixture import synthetic_raw
    folder, p = synthetic_raw(tmp_path, element, cycles=5)
    # Established by decoding these invented scans with the prechange decoder.
    assert hashlib.sha256(decode_raw(folder, p).intensities.tobytes()).hexdigest() == digest


def test_pb_misleading_faraday_label_resolved_from_geometry(tmp_path):
    _, path, p, expected, write = daly_fixture(tmp_path, "Pb", drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    # Pb206 can also be measured at magnet 205 on High1 (physical channel 4).
    # Retain its printed S2 while supplying the alternate acquired beam.
    decoded = decode_raw(path.parent, replace(p, route="raw"))
    # This assertion tests resolution rather than synthesizing another reducer:
    # use a beam whose independently validated interpolation was tested above.
    columns["Pb206+At206 S2 int"] = decoded.intensities[:, 2, decoded.collectors.index("High1")].copy()
    columns["Faraday-Daly gain"] = columns["Pb206+At206 S2 int"] / columns["206 D"]
    columns["208/205 D"] = columns["Pb208 S4 int"] / (columns["Faraday-Daly gain"]*columns["205 D"])
    columns["206/208 F H2"] = columns["Pb206+At206 S2 int"] / columns["Pb208 S4 int"]
    write(columns, times)
    result = reprocess(path, replace(p, route="raw", daly_dead_time_ns=42))
    info = result.provenance["faraday_geometry"]["Pb206+At206 S2 int"]
    assert info["sequence"] == 3 and info["collector"] == "High1"
    assert result.column("Pb206+At206 S2 int").tobytes() == columns["Pb206+At206 S2 int"].tobytes()


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_daly_dead_time_field_enabled_and_used(tmp_path, element, method, rows):
    from PySide6 import QtWidgets
    from rawtims_gui.reduction_panel import ReductionPanel
    _app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    _, path, _, _, _ = daly_fixture(tmp_path, element, method=method)
    a = Analysis(open_run(path))
    panel = ReductionPanel()
    panel.update_panel(a, (True, "synthetic raw data"))
    assert panel.dead_time.isEnabled()
    panel.dead_time.setText("42")
    a.set_reduction_parameters(panel.parameters())
    assert a.run.reduction_parameters.daly_dead_time_ns == 42
    assert a.run.provenance["daly_dead_time_ns"] == 42
    panel.close()


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
def test_exported_block_geometry_and_acquire_vs_apply_interpolation(tmp_path, element, method, rows):
    folder, path, _, _, write = daly_fixture(tmp_path, element, method=method, blocks=2)
    if element == "U":
        (folder/"SYNTHETIC.ipf").write_text("[Corrections]\nAcquireBeamInterpCycles=TRUE\nApplyBeamInterpolation=FALSE\n")
        write(acquire_bi=True)
    else:
        write(method_cycles=17)
    run = open_run(path)
    assert run.metadata.cycles_per_block == rows
    assert as_acquired(run).beam_interpolation.enabled == (element == "Pb")
    result = reprocess(run, replace(as_acquired(run), route="raw"))
    assert result.n_cycles == (2*rows)


def test_pb_ambiguous_faraday_geometry_refused(tmp_path):
    folder, path, p, _, _ = daly_fixture(tmp_path, "Pb")
    a = np.fromfile(folder/"_FUNC001.DAT", dtype="<f4").reshape(-1, 32, 2)
    # Tl205 at magnet 205/Axial is now indistinguishable from magnet 204/High1.
    # A shared intensity alone cannot establish which gain belongs to the column.
    for k in range(19):
        start = 60+k*30
        a[start+15:start+20, 3, 0] = a[start+5, 4, 0]
    a.tofile(folder/"_FUNC001.DAT")
    with pytest.raises(UnsupportedFile, match="ambiguous mass-compatible"):
        reprocess(path, replace(p, route="raw"))


@pytest.mark.parametrize("metadata", ["absent", "unknown", "conflicting", "three_iefs"])
def test_metadata_must_select_exactly_one_of_two_iefs(tmp_path, metadata):
    folder, _, p, _, _ = daly_fixture(tmp_path)
    first = next(folder.glob("*.ief"))
    (folder/"Unverified.ief").write_bytes(first.read_bytes())
    if metadata != "absent":
        selected = "Missing" if metadata == "unknown" else first.stem
        (folder/"_extern.inf").write_text(f"Parameters for SYNTHETIC\\{selected}.EXP\n")
    if metadata == "conflicting":
        (folder/"MLCURTXT.TXT").write_text("MS File=SYNTHETIC\\Unverified.EXP\n")
    elif metadata == "three_iefs":
        (folder/"Another.ief").write_bytes(first.read_bytes())
    with pytest.raises(UnsupportedFile, match="ambiguous"):
        decode_raw(folder, p)


@pytest.mark.parametrize("element,method,blocks,lines,rows,scans", [
    ("U", U_DALY_METHODS[0], 18, 252, 15, 300),
    ("U", U_DALY_METHODS[1], 15, 210, 15, 300),
    ("U", "U oxide 270-265_Daly_150 ratios", 10, 140, 15, 300),
    ("U", "U oxide 270-265_Daly_300 ratios", 20, 280, 15, 300),
    ("Pb", "Pb 202-205 Daly 160 ratios wo 208", 10, 220, 17, 630),
    ("Pb", PB_VARIABLE_METHOD, 10, 220, 19, 690),
])
def test_real_shaped_event_blocks(tmp_path, element, method, blocks, lines, rows, scans):
    folder, _, p, _, write = daly_fixture(tmp_path, element, method=method, blocks=blocks)
    ief = next(folder.glob("*.ief"))
    target = folder/(method+".ief")
    ief.rename(target)
    path = write(method=method)
    assert target.read_text().count("SET_MAGNET,") == lines
    assert (folder/"_FUNC001.DAT").stat().st_size == blocks*scans*256
    result = reprocess(path, replace(p, route="raw"))
    assert result.n_cycles == blocks*rows
    assert not result.invalid.any()


@pytest.mark.parametrize("element,method,rows", METHOD_CASES)
@pytest.mark.parametrize("damage", [None, "empty", "no_repeat", "partial_repeat", "wrong_order", "extra_mass", "missing_baseline", "bad_mass", "numeric_prefix"])
def test_event_grammar_whole_repeats_only(tmp_path, element, method, rows, damage):
    folder, _, p, _, _ = daly_fixture(tmp_path, element, method=method, blocks=2)
    bm = [264.5, 265.5] if element == "U" else [203.5, 204.5]
    seq = [265, 267, 270] if element == "U" else [202, 204, 205, 206, 207]
    masses = bm+seq+bm+seq*3  # k may differ between blocks; k >= 1.
    if damage == "empty":
        masses = []
    elif damage == "no_repeat":
        masses += bm
    elif damage == "partial_repeat":
        masses += seq[:-1]
    elif damage == "wrong_order":
        masses[2:4] = masses[3:1:-1]
    elif damage == "extra_mass":
        masses.insert(3, 999)
    elif damage == "missing_baseline":
        del masses[len(bm)+len(seq)+1]
    elif damage in ("bad_mass", "numeric_prefix"):
        masses.insert(3, "invalid" if damage == "bad_mass" else "270oops")
    next(folder.glob("*.ief")).write_text("\n".join(
        f"SET_MAGNET,{m},1000\nINTEGRATE,5000,1000,TRUE,TRUE" for m in masses))
    if damage:
        with pytest.raises(UnsupportedFile, match="structure"):
            decode_raw(folder, p)
    else:
        assert len(decode_raw(folder, p).time) == (2*rows)


def test_u_complete_cycle_workbook_copy_is_known_duplicate(tmp_path):
    _, path, p, expected, write = daly_fixture(tmp_path, drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    for values in columns.values():
        values[-1] = values[-2]
    # Model the copied row being recalculated with a slightly different baseline.
    for key in ("265", "UOO265 S1 int", "267", "UOO267 S2 int"):
        columns[key][-1] *= 1+1e-7
    for key in ("270", "UOO270 S3 int"):
        columns[key][-1] *= 1+1e-5
    times[-1] = times[-2]
    write(columns, times)
    result = reprocess(path, replace(p, route="raw", daly_dead_time_ns=42))
    assert result.n_cycles == 15 and not result.invalid.any()
    np.testing.assert_allclose(result.column("265"), expected(42)[0]["265"], rtol=1e-14)
    assert result.time[-1] == expected(42)[1][-1]
    assert any("known duplicate terminal" in w for w in result.warnings)
    assert result.provenance["workbook_comparison"]["max_relative_difference"] < 1e-12


@pytest.mark.parametrize("tail", ["cycle", "precycles", "baseline", "complete_baselines"])
def test_u_stopped_tail_keeps_one_missing_workbook_copy(tmp_path, tail):
    blocks = 1 if tail == "cycle" else 2
    folder, path, p, expected, write = daly_fixture(tmp_path, blocks=blocks, drift=True, baseline=20)
    columns, times = expected(p.daly_dead_time_ns)
    n = 15 if tail == "cycle" else 16
    for key, values in columns.items():
        columns[key] = values[:n].copy()
        columns[key][-1] = columns[key][-2]
    times = times[:n].copy()
    times[-1] = times[-2]
    write(columns, times)
    # The second block ends after its 30 baselines + 39 precycle scans.
    truncate_scans(folder, 6 if tail == "cycle" else 300-{"precycles": 69, "baseline": 20, "complete_baselines": 30}[tail])
    run = open_run(path)
    out = reprocess(run, replace(p, route="raw", daly_dead_time_ns=42))
    assert out.n_cycles == n and out.invalid[-1].all() and not out.invalid[:-1].any()
    assert np.isnan(out.values[-1]).all()
    assert out.time[-1] == run.time[-1] and out.block[-1] == run.block[-1]
    np.testing.assert_allclose(out.column("265")[:-1], expected(42)[0]["265"][:n-1], rtol=1e-14)
    assert any("invalid/missing terminal raw row" in w for w in out.warnings)
    workbook = reprocess(run, replace(p, daly_dead_time_ns=42))
    assert not workbook.invalid.any()


@pytest.mark.parametrize("bad", ["two_extra", "wrong_block", "nonterminal", "mismatch", "prefix_time"])
def test_terminal_exceptions_do_not_hide_correspondence_errors(tmp_path, bad):
    folder, path, p, expected, write = daly_fixture(tmp_path, drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    truncate_scans(folder, 6)
    if bad == "two_extra":
        columns = {key: np.r_[values, values[-1]] for key, values in columns.items()}
        times = np.r_[times, times[-1]]
    elif bad == "wrong_block":
        # Put all rows in block 2 via the reopened run below.
        pass
    elif bad == "nonterminal":
        columns = {key: np.delete(values, 4) for key, values in columns.items()}
        times = np.delete(times, 4)
    elif bad == "prefix_time":
        times[3] += .5
    else:
        columns["265"][3] *= 1.01
    write(columns, times)
    run = open_run(path)
    if bad == "wrong_block":
        run.block[:] = 2
    # Reprocess always reopens the workbook; use this object as that immutable
    # workbook snapshot for the synthetic block corruption case.
    from unittest.mock import patch
    with patch("rawtims.readers.open_run", return_value=run):
        with pytest.raises(UnsupportedFile, match="correspondence|verification|nonfinite"):
            reprocess(run, replace(p, route="raw"))


def _stopped_existing_pb(tmp_path, monkeypatch):
    from tests.expected_sigma_simulator import simulate
    from rawtims.readers.ionvantage_raw import PB_METHOD
    run = simulate(tmp_path, "Pb", n=4).run
    run.metadata.method = PB_METHOD
    acquired = replace(run.reduction_parameters, route="workbook")
    run.metadata.extra["acquired_reduction_parameters"] = acquired.to_dict()
    # The acquired workbook contains one half-step terminal row.
    run.time[-1] = run.time[-2]+12.5
    truncate_scans(Path(run.raw.path).parent, 12)
    monkeypatch.setattr("rawtims.readers.open_run", lambda _: run)
    return run, acquired


@pytest.mark.parametrize("element", ["Pb205", "Pb202", PB_VARIABLE_METHOD])
@pytest.mark.parametrize("prefix_offset,accepted", [(0, True), (.001074, True), (.0049, True), (.0051, False), (1, False)])
def test_stopped_pb_half_step_terminal_both_routes(tmp_path, monkeypatch, element, prefix_offset, accepted):
    if element == "Pb205":
        run, p = _stopped_existing_pb(tmp_path, monkeypatch)
        run.time[0] += prefix_offset
    else:
        method = PB_VARIABLE_METHOD if element == PB_VARIABLE_METHOD else None
        folder, path, p, expected, write = daly_fixture(tmp_path, "Pb", method=method, baseline=20, drift=True)
        columns, times = expected(p.daly_dead_time_ns)
        times[0] += prefix_offset
        times[-1] = times[-2]+15
        write(columns, times)
        truncate_scans(folder, 10)
        run = open_run(path)
    if not accepted:
        with pytest.raises(UnsupportedFile, match="correspondence differs before the terminal row"):
            reprocess(run, replace(p, route="raw", daly_dead_time_ns=42))
        return
    raw = reprocess(run, replace(p, route="raw", daly_dead_time_ns=42))
    assert raw.n_cycles == run.n_cycles
    assert raw.invalid[-1].all() and not raw.invalid[:-1].any()
    assert np.isnan(raw.values[-1]).all()
    assert raw.time[-1] == run.time[-1] and raw.block[-1] == run.block[-1]
    assert any("invalid/missing terminal raw row" in w for w in raw.warnings)
    workbook = reprocess(run, replace(p, daly_dead_time_ns=42))
    assert not workbook.invalid.any()
    assert not any("zero baseline" in w for w in workbook.warnings)
    d = decode_raw(Path(run.raw.path).parent, replace(p, route="raw"), allow_partial_pb=True)
    b = np.r_[d.baselines[:, d.collectors.index("Multiplier")], d.last_baseline[d.collectors.index("Multiplier")]]
    from rawtims.reprocess import change_dead_time
    np.testing.assert_array_equal(workbook.column("205 D"), change_dead_time(run.column("205 D")+b, 42-p.daly_dead_time_ns)-b)


@pytest.mark.parametrize("mismatch", ["count", "block"])
def test_workbook_ununderstood_baseline_correspondence_falls_back(tmp_path, monkeypatch, mismatch):
    run, p = _stopped_existing_pb(tmp_path, monkeypatch)
    if mismatch == "count":
        for name in ("values", "invalid", "cycle", "block", "time"):
            a = getattr(run, name)
            setattr(run, name, np.concatenate((a, a[-1:])))
    else:
        run.block[1] = 2
    out = reprocess(run, replace(p, daly_dead_time_ns=42))
    assert any("measured baseline unavailable" in w and "correspondence" in w for w in out.warnings)
    assert any("zero baseline" in w for w in out.warnings)
    from rawtims.reprocess import change_dead_time
    np.testing.assert_array_equal(out.column("205 D"), change_dead_time(run.column("205 D"), 42-p.daly_dead_time_ns))


def test_fifteen_scan_baseline_rejection_crosses_five_percent_limit():
    scans = np.r_[np.full(14, 20.), 26.]
    value, keep = rejection_mean(scans, return_keep=True)
    assert keep.sum() == 14 and value == 20
    assert 100*(1-keep.mean()) > 5
    assert np.mean(scans)-value == pytest.approx(.4)


def test_u_small_block_baseline_offsets_are_reported(tmp_path):
    _, path, p, _, write = daly_fixture(tmp_path, blocks=2, rates=(200000, 100000, 1000))
    run = open_run(path)
    from rawtims.reprocess import _functions
    values = run.values.copy()
    for mass in (265, 267, 270):
        for key in (str(mass), f"UOO{mass} S{(265,267,270).index(mass)+1} int"):
            values[:, run.function(key).index] += np.repeat([.008, .016], 15)
    _functions(run, values, p)
    write({key: values[:, run.function(key).index] for key in run.keys}, run.time)
    out = reprocess(path, replace(p, route="raw"))
    assert any("30 cycles have small block-constant baseline offsets" in w and
               "largest offset 0.016 counts/s" in w for w in out.warnings)
    assert any("15-scan baseline" in w for w in out.warnings)
    assert not any("five-scan rejection is not fully explained" in w for w in out.warnings)


@pytest.mark.parametrize("route", ["workbook", "raw"])
def test_existing_u_all_oxide_functions_keep_r18_metadata(tmp_path, monkeypatch, route):
    from tests.expected_sigma_simulator import simulate
    run = simulate(tmp_path, "U", n=4).run
    acquired = replace(run.reduction_parameters, route="workbook")
    run.metadata.extra["acquired_reduction_parameters"] = acquired.to_dict()
    monkeypatch.setattr("rawtims.readers.open_run", lambda _: run)
    out = reprocess(run, replace(acquired, route=route, oxide_r18=.003))
    oxide = [f for f in out.functions if f.metadata.get("oxide_corrected")]
    assert any(f.key == "238/233 oxide" for f in oxide)
    assert all(f.metadata["oxide_r18"] == .003 for f in oxide)


def test_checker_counts_missing_terminal_rows(tmp_path):
    folder, _, _, _, _ = daly_fixture(tmp_path)
    truncate_scans(folder, 6)
    proc = subprocess.run([sys.executable, "scripts/check_daly_routes.py", str(folder), "--dead-time", "43"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout+proc.stderr
    assert "route=workbook rows=15 invalid_rows=0" in proc.stdout
    assert "route=raw rows=15 invalid_rows=1" in proc.stdout
    assert "workbook_vs_raw max_abs=" in proc.stdout


@pytest.mark.parametrize("offset,accepted", [(.36, True), (.6, False)])
def test_u_stopped_run_with_a_faded_beam_allows_only_a_baseline_offset(tmp_path, offset, accepted):
    """0.36 counts/s is >1 % of a dying 270 beam but still only a baseline offset."""
    from rawtims.reprocess import _functions
    folder, path, p, _, write = daly_fixture(tmp_path, rates=(4600, 4000, 24))
    run = open_run(path)
    values = run.values.copy()
    for s, mass in enumerate((265, 267, 270), 1):
        for key in (str(mass), f"UOO{mass} S{s} int"):
            values[:, run.function(key).index] += offset
    _functions(run, values, p)
    values[-1], times = values[-2], run.time.copy()
    times[-1] = times[-2]
    write({key: values[:, run.function(key).index] for key in run.keys}, times)
    truncate_scans(folder, 6)
    if not accepted:
        with pytest.raises(UnsupportedFile, match="verification"):
            reprocess(path, replace(p, route="raw"))
        return
    out = reprocess(path, replace(p, route="raw", daly_dead_time_ns=34))
    assert out.invalid[-1].all() and not out.invalid[:-1].any()
    assert any("largest offset 0.36 counts/s" in w for w in out.warnings)


@pytest.mark.parametrize("method", ["Pb202", PB_VARIABLE_METHOD, "Pb205"])
@pytest.mark.parametrize("damage", [None, "two_rows", "two_times", "not_half", "raw_half"])
def test_complete_pb_half_step_workbook_tail(tmp_path, monkeypatch, method, damage):
    from rawtims.readers.ionvantage_raw import PB_METHOD
    from rawtims.reprocess import PB_INTENSITIES, PB202_INTENSITIES
    if method == "Pb205":
        from tests.expected_sigma_simulator import simulate
        run = simulate(tmp_path, "Pb", n=4).run
        run.metadata.method = PB_METHOD
        p = replace(run.reduction_parameters, route="workbook")
        run.metadata.extra["acquired_reduction_parameters"] = p.to_dict()
        monkeypatch.setattr("rawtims.readers.open_run", lambda _: replace(run, time=run.time.copy()))
        mapping = PB_INTENSITIES
    else:
        _, path, p, _, _ = daly_fixture(tmp_path, "Pb", method=None if method == "Pb202" else method, drift=True)
        run = open_run(path)
        monkeypatch.setattr("rawtims.readers.open_run", lambda _: replace(run, time=run.time.copy()))
        mapping = PB202_INTENSITIES
    reference = reprocess(run, replace(p, route="raw", daly_dead_time_ns=43.125))
    run.time[-1] = run.time[-2]+(run.time[-2]-run.time[-3])/2
    for i, key in enumerate(mapping):
        run.values[-1, run.function(key).index] *= 1.002+(i % 7)*.001
    if damage == "two_rows":
        run.values[-2, run.function("205 D").index] *= 1.01
    elif damage == "two_times":
        run.time[0] += .02
    elif damage == "not_half":
        run.time[-1] += .006
    elif damage == "raw_half":
        original = decode_raw
        def raw_half(*args, **kwargs):
            d = original(*args, **kwargs)
            d.time[-1] = d.time[-2]+(d.time[-2]-d.time[-3])/2
            return d
        monkeypatch.setattr("rawtims.reprocess.decode_raw", raw_half)
    if damage and method != "Pb205":
        with pytest.raises(UnsupportedFile, match="correspondence|disagrees"):
            reprocess(run, replace(p, route="raw", daly_dead_time_ns=43.125))
        return
    out = reprocess(run, replace(p, route="raw", daly_dead_time_ns=43.125))
    # Existing Pb205 acceptance stays unchanged, including unrecognized tails.
    assert out.values.tobytes() == reference.values.tobytes()
    assert any("half-step time" in w for w in out.warnings) == (damage is None)
    if damage:
        assert out.provenance["workbook_comparison"]["compared_values"] == run.n_cycles*len(run.keys)
    if damage is None:
        assert out.time.tobytes() == reference.time.tobytes()
        assert not out.invalid.any()
        assert out.provenance["workbook_comparison"]["compared_values"] == (run.n_cycles-1)*len(run.keys)
        assert out.provenance["workbook_comparison"]["max_relative_difference"] < 1e-12


@pytest.mark.parametrize("last_step,recognized", [(17.73, True), (17.74, True), (17.7299, False), (17.7401, False)])
def test_pb_half_step_five_millisecond_rounding_edge(tmp_path, last_step, recognized):
    from rawtims.reprocess import _pb_half_step_terminal
    folder, path, p, _, _ = daly_fixture(tmp_path, "Pb")
    run = open_run(path)
    decoded = decode_raw(folder, replace(p, route="raw"))
    decoded.time = 10000+np.arange(run.n_cycles)*35.47
    run.time = decoded.time.copy()
    run.time[-1] = run.time[-2]+last_step
    assert bool(_pb_half_step_terminal(run, decoded)) == recognized


# Stay just inside the 0.4 cps limit: 84.4-84 already rounds to slightly above 0.4.
@pytest.mark.parametrize("offset,accepted", [(1.42e-5*240000, True), (.07, True), (.399999, True), (.401, False), (1.02e-4*240000, False)])
def test_pb202_multiplier_relative_or_absolute_beam_check(tmp_path, offset, accepted):
    from rawtims.reprocess import _functions
    _, path, p, _, write = daly_fixture(tmp_path, "Pb", rates=(10000, 84, 80000, 240000, 90000))
    reference = reprocess(path, replace(p, route="raw", daly_dead_time_ns=43.125))
    run = open_run(path)
    values = run.values.copy()
    # One 5-scan mean differs by 1.42e-5 relative; a weak beam has a
    # separate constant 0.07 cps block offset. Ratios follow these beams.
    mass, rows = (206, [4]) if offset > 1 else (204, slice(None))
    key = "Pb206+At206 S4 int" if mass == 206 else "Pb204+Hg204 S2 int"
    for name in (key, f"{mass} D"):
        values[rows, run.function(name).index] += offset
    _functions(run, values, p)
    write({key: values[:, run.function(key).index] for key in run.keys}, run.time)
    if not accepted:
        with pytest.raises(UnsupportedFile, match="beam tolerance"):
            reprocess(path, replace(p, route="raw", daly_dead_time_ns=43.125))
        return
    out = reprocess(path, replace(p, route="raw", daly_dead_time_ns=43.125))
    assert out.values.tobytes() == reference.values.tobytes()


@pytest.mark.parametrize("tau", [38, 43.125])
@pytest.mark.parametrize("damage", [None, "nonconstant", "collector_mismatch", "5se", "no_trace", "wrong_block_noise", "ratio"])
def test_pb202_block_faraday_offsets_require_own_baseline_se(tmp_path, monkeypatch, tau, damage):
    from rawtims.reprocess import PB202_INTENSITIES, _functions, _pb_baseline_se
    folder, path, p, expected, write = daly_fixture(tmp_path, "Pb", blocks=3, drift=True)
    columns, times = expected(p.daly_dead_time_ns)
    a = np.fromfile(folder/"_FUNC001.DAT", dtype="<f4").reshape(-1, 32, 2)
    for b in range(3):
        start = b*630
        for channel in (4, 5):
            a[start+60:start+630, channel, 0] = p.adc_zero+15*(a[start+60:start+630, channel, 0]-p.adc_zero)
            # Symmetric scans give exactly zero baseline mean, with measured
            # scatter near 1200 cps only in the affected block.
            amplitude = (0 if damage == "wrong_block_noise" else 161) if b == 1 else 16
            a[start:start+60, channel, 0] = p.adc_zero+np.tile([-amplitude, amplitude], 30)
    a.tofile(folder/"_FUNC001.DAT")
    for key, (_, collector) in PB202_INTENSITIES.items():
        if collector != "Multiplier":
            columns[key] *= 15
    write(columns, times)
    run = open_run(path)
    _functions(run, run.values, p)
    write({key: run.column(key) for key in run.keys}, times)
    reference = reprocess(path, replace(p, route="raw", daly_dead_time_ns=tau))
    decoded = decode_raw(folder, replace(p, route="raw"), capture_noise=True)
    se = _pb_baseline_se(decoded, 2, "High2")
    if damage != "wrong_block_noise":
        assert 150 < se < 160
    values = run.values.copy()
    rows = run.block == 2
    for key, (_, collector) in PB202_INTENSITIES.items():
        if collector != "Multiplier":
            offset = 14.5 if collector == "High1" else (5*se if damage == "5se" else 287.)
            values[rows, run.function(key).index] += offset
    if damage == "nonconstant":
        values[np.flatnonzero(rows)[3], run.function("Pb208 S4 int").index] += 2
    elif damage == "collector_mismatch":
        values[rows, run.function("Pb208 S4 int").index] += 2
    _functions(run, values, p)
    if damage == "ratio":
        values[rows, run.function("206/205 D").index] *= 1.01
    write({key: values[:, run.function(key).index] for key in run.keys}, times)
    if damage == "no_trace":
        monkeypatch.setattr("rawtims.reprocess.decode_raw", lambda *a, **kw: replace(decode_raw(*a, **kw), noise_trace=None))
    if damage:
        with pytest.raises(UnsupportedFile, match="beam tolerance|functions disagree"):
            reprocess(path, replace(p, route="raw", daly_dead_time_ns=tau))
        return
    out = reprocess(path, replace(p, route="raw", daly_dead_time_ns=tau))
    assert out.values.tobytes() == reference.values.tobytes()
    assert any("17 cycles" in w and "High1" in w and "14.5 counts/s" in w for w in out.warnings)
    assert any("17 cycles" in w and "High2" in w and "287 counts/s" in w for w in out.warnings)
    assert out.provenance["faraday_geometry"]["Pb208 S4 int"]["median_relative_difference"] < 1e-12
    assert out.provenance["faraday_geometry"]["Pb208 S4 int"]["max_relative_difference"] > 1e-4


# Frozen from HEAD (75c444c) using two invented blocks, drift and a 20 cps baseline.
@pytest.mark.parametrize("element,method,route,tau,digest", [
    ('U', 'U oxide 270-265_Daly_250 ratios', 'workbook', 31.04, '982efc5bc8ba8c99147c4521159b8cb12cb9b1dbcca1b6ddbb4cec05bc0bb10e'),
    ('U', 'U oxide 270-265_Daly_250 ratios', 'workbook', 43.125, '39ba75094018e3c1dd4f7a44f42a751805d1b6f62a9f854e34071df803fad4cf'),
    ('U', 'U oxide 270-265_Daly_250 ratios', 'raw', 31.04, '2cc0681bf846ec5d167d5c363a895bf3eb3025aecf81702e057b0072c2971b01'),
    ('U', 'U oxide 270-265_Daly_250 ratios', 'raw', 43.125, '5e6263c42c754828c92c404b00fb6729517ddacc57ed858c5663764ba8842335'),
    ('U', 'U oxide 270-265_Daly_225 ratios', 'workbook', 31.04, '982efc5bc8ba8c99147c4521159b8cb12cb9b1dbcca1b6ddbb4cec05bc0bb10e'),
    ('U', 'U oxide 270-265_Daly_225 ratios', 'workbook', 43.125, '39ba75094018e3c1dd4f7a44f42a751805d1b6f62a9f854e34071df803fad4cf'),
    ('U', 'U oxide 270-265_Daly_225 ratios', 'raw', 31.04, '2cc0681bf846ec5d167d5c363a895bf3eb3025aecf81702e057b0072c2971b01'),
    ('U', 'U oxide 270-265_Daly_225 ratios', 'raw', 43.125, '5e6263c42c754828c92c404b00fb6729517ddacc57ed858c5663764ba8842335'),
    ('Pb', 'Pb 202-205 Daly 160 ratios wo 208', 'workbook', 38.0, '278c6bded05aacf5e80c6fee5d3f3c8f939cd6deee463277fae126c5487a5fec'),
    ('Pb', 'Pb 202-205 Daly 160 ratios wo 208', 'workbook', 43.125, 'ff3bf56beb95402d6de6957b2c643de0807bf8729389fd19040761c0f73ba711'),
    ('Pb', 'Pb 202-205 Daly 160 ratios wo 208', 'raw', 38.0, '278c6bded05aacf5e80c6fee5d3f3c8f939cd6deee463277fae126c5487a5fec'),
    ('Pb', 'Pb 202-205 Daly 160 ratios wo 208', 'raw', 43.125, '224eff54fe023a9b20765ae14fcce8ae8a4539937a0770eb68456c5f5807c06e'),
    ('Pb', 'Pb 202-205 Daly 175 ratios wo 208', 'workbook', 38.0, '278c6bded05aacf5e80c6fee5d3f3c8f939cd6deee463277fae126c5487a5fec'),
    ('Pb', 'Pb 202-205 Daly 175 ratios wo 208', 'workbook', 43.125, 'ff3bf56beb95402d6de6957b2c643de0807bf8729389fd19040761c0f73ba711'),
    ('Pb', 'Pb 202-205 Daly 175 ratios wo 208', 'raw', 38.0, '278c6bded05aacf5e80c6fee5d3f3c8f939cd6deee463277fae126c5487a5fec'),
    ('Pb', 'Pb 202-205 Daly 175 ratios wo 208', 'raw', 43.125, '224eff54fe023a9b20765ae14fcce8ae8a4539937a0770eb68456c5f5807c06e'),

])
def test_existing_daly_results_match_head_bits(tmp_path, element, method, route, tau, digest):
    _, path, p, _, _ = daly_fixture(tmp_path, element, method=method, blocks=2, drift=True, baseline=20)
    result = reprocess(path, replace(p, route=route, daly_dead_time_ns=tau))
    payload = result.values.tobytes()+result.time.tobytes()+result.block.tobytes()
    assert hashlib.sha256(payload).hexdigest() == digest


@pytest.mark.parametrize("families", [(.00206, .002), (.00206,)])
@pytest.mark.parametrize("route", ["raw", "workbook"])
def test_window_applies_u_daly_dead_time_and_reopens_session(tmp_path, monkeypatch, qt_settings_folder, families, route):
    """Two stored 18O/16O families leave no single r18; the window must still refresh and reopen."""
    from PySide6 import QtCore
    from rawtims_gui import main as gui, recovery
    from rawtims_gui.studio.theme import build_application
    app = build_application(["test"], theme_mode="light")
    monkeypatch.setenv(recovery.CACHE_ENV, str(tmp_path/"cache"))
    _, path, _, _, _ = daly_fixture(tmp_path, "U", blocks=2, families=families)
    windows = []

    def window():
        w = gui.MainWindow(restore_geometry=False)
        w.unsaved_prompt = lambda _name: "discard"
        windows.append(w)
        return w

    def check(w):
        a = w.analysis
        assert a.run.reduction_parameters.daly_dead_time_ns == 34
        assert a.run.provenance["oxide_recomputed"]
        text = w.corrections_panel.oxide_status.text()
        assert "Reprocessed from intensities" in text
        for r18 in families:
            assert f"{r18:g}" in text
        return a.run.values.tobytes()

    try:
        w = window()
        w.open_paths([path], synchronous=True)
        panel = w.reduction_panel
        deadline = time.monotonic()+30
        while w.analysis not in w.reduction_controller.support and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.005)
        assert w.reduction_controller.support[w.analysis][0]
        panel.route.setCurrentIndex(panel.route.findData(route))
        panel.dead_time.setText("34")
        w.reduction_controller.apply(synchronous=True)
        assert panel.status.text().startswith("Applied in"), panel.status.text()
        values = check(w)
        saved = w.save_session_as(tmp_path/"changed.json")
        assert saved is not None
        reopened = window()
        reopened.open_session(saved, synchronous=True)
        assert check(reopened) == values
    finally:
        for w in windows:
            w.close()
            w.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
