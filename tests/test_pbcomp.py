"""Synthetic tests for the standalone DS74 composition engine."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from numpy.testing import assert_allclose
from openpyxl import Workbook, load_workbook
from pbcomp_synthetic import forward, intensities, six, spike_dict, spike_toml, workbook

from rawtims.pbcomp._common import INPUT_RATIOS
from rawtims.pbcomp.combine import combine
from rawtims.pbcomp.dynamic import reduce_dynamic
from rawtims.pbcomp.inversion import epsilon, invert
from rawtims.pbcomp.legacy import load_spike, reduce_pair
from rawtims.pbcomp.uncertainty import (
    covariance_from_se,
    exponential_jacobians,
    propagate,
)
from rawtims.readers import UnsupportedFile, open_run, read_phoenix_pb_composition
from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS


def test_reader_metadata_hash_and_legacy_dispatch(tmp_path):
    path = workbook(tmp_path / "S1.xlsx")
    run = read_phoenix_pb_composition(path)
    assert run.file_name == "S1.xlsx"
    assert run.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (run.method_name, run.serial_number, run.analysis_filename) == ("208Pb Dyn H1-L2", "S1", "S1.TIMSDP")
    assert list(run.cycle_numbers) == list(range(1, 41))
    assert tuple(run.intensities) == INTENSITY_COLUMNS
    assert all(a.dtype == np.float64 for a in run.intensities.values())
    with pytest.raises(UnsupportedFile, match="zip container"):
        open_run(path)
    with pytest.raises(ValueError):
        run.intensities[INTENSITY_COLUMNS[0]][0] = 1


def test_reader_names_missing_columns(tmp_path):
    missing = INTENSITY_COLUMNS[1:3]
    path = workbook(tmp_path / "S1.xlsx", missing=missing)
    with pytest.raises(ValueError, match="208Pb Dyn H1-L2") as error:
        read_phoenix_pb_composition(path)
    assert all(name in str(error.value) for name in missing)


@pytest.mark.parametrize("bad", ["not_zip", "no_cycles", "bad_intensity", "fractional_cycle"])
def test_reader_refuses_invalid_workbooks(tmp_path, bad):
    path = tmp_path / "S1.xlsx"
    if bad == "not_zip":
        path.write_text("invented")
    elif bad == "no_cycles":
        book = Workbook()
        book.save(path)
        book.close()
    else:
        workbook(path)
        book = load_workbook(path)
        book["CYCLES"]["C3" if bad == "bad_intensity" else "A3"] = "bad" if bad == "bad_intensity" else 1.5
        book.save(path)
        book.close()
    with pytest.raises(ValueError):
        read_phoenix_pb_composition(path)


def test_dynamic_noiseless_ratios_and_exact_planted_masks(tmp_path):
    path = workbook(tmp_path / "S1.xlsx", noise=0.)
    result = reduce_dynamic(read_phoenix_pb_composition(path))
    assert (result.N1, result.N2, result.N3) == (40, 38, 36)
    assert np.flatnonzero(~result.intensity_mask).tolist() == [0, 1]
    assert np.flatnonzero(~result.outlier_mask).tolist() == [0, 1, 2, 3]
    assert_allclose(result.means, six([17.5, 15.5, 37.5]), rtol=0, atol=1e-12)
    original = read_phoenix_pb_composition(path)
    assert result.mean_I208S1 == np.mean(original.intensities["Pb208 S1 int"][2:])


def test_dynamic_six_cycle_independent_reference(tmp_path):
    # Six hand-chosen values in each collector sequence (not generated noise).
    data = np.array([[38., 16., 18., 1., 41., 17., 19., 35., 14., 16.],
                     [37., 15., 17., .98, 40., 16., 18., 36., 15., 17.],
                     [39., 16., 18., 1.03, 42., 17., 19., 37., 15., 17.],
                     [36., 15., 17., .96, 39., 16., 18., 34., 14., 16.],
                     [40., 17., 19., 1.06, 43., 18., 20., 38., 16., 18.],
                     [38., 16., 18., 1.01, 41., 17., 19., 36., 15., 17.]])
    arrays = dict(zip(INTENSITY_COLUMNS, data.T))
    run = read_phoenix_pb_composition(workbook(tmp_path / "S1.xlsx", arrays=arrays))
    result = reduce_dynamic(run)
    keep = data[:, 7] > .2*(data[:, 7].mean()+data[:, 7].std(ddof=1))

    def straightforward(d):
        r = [(row[1]/row[2], row[5]/row[4], row[5]/row[6], row[8]/row[7], row[3]/row[2],
              row[7]/row[9], row[0]/row[2], row[4]/row[6]) for row in d]
        r86 = np.array([(v[5]*v[6]*v[7])**(1/3) for v in r])
        avg = sum(r86)/len(r86)
        output = []
        for v, b in zip(r, r86):
            first = (v[0]*v[1]*avg)**.5
            second = (v[2]*v[3]*avg)**.5
            a = (first*second)**.5
            c = (v[4]*v[5])/avg
            output.append([1/c, a/c, b/c, 1/b, a/b, 1/a])
        return np.array(output)

    initial = straightforward(data[keep])
    mean, sd = initial[:, :2].mean(axis=0), initial[:, :2].std(axis=0, ddof=1)
    outlier = np.all((initial[:, :2] > mean-2*sd) & (initial[:, :2] < mean+2*sd), axis=1)
    final = straightforward(data[keep][outlier])
    assert np.array_equal(result.intensity_mask, keep)
    assert np.array_equal(result.outlier_mask, outlier)
    assert_allclose(result.means, final.mean(axis=0), rtol=1e-14)
    assert_allclose(result.se_pct, final.std(axis=0, ddof=1)/np.sqrt(len(final))/final.mean(axis=0)*100, rtol=1e-13)


def test_dynamic_zero_variance_and_invalid_parameters(tmp_path):
    arrays = intensities([16., 8., 32.], n=8, noise=0., low=(), outliers=(), gains=(1., 1., 1.))
    arrays = {name: np.full(8, value[0]) for name, value in arrays.items()}
    run = read_phoenix_pb_composition(workbook(tmp_path / "S1.xlsx", arrays=arrays))
    with pytest.raises(ValueError, match="zero variance"):
        reduce_dynamic(run)
    with pytest.raises(ValueError, match="min_relative"):
        reduce_dynamic(run, min_relative_intensity=-1)
    with pytest.raises(ValueError, match="outlier_sd"):
        reduce_dynamic(run, outlier_sd=0)
    with pytest.raises(ValueError, match="intensity filter"):
        reduce_dynamic(run, min_relative_intensity=100)


def test_exponential_forward_inversion_and_quirks():
    T, M, U, N = forward()
    result = invert(T, M, U)
    assert_allclose(result.ratios[:3], N, rtol=1e-12)
    assert_allclose([result.lambda_, result.alpha, result.beta], [.6, -.2, -.15], rtol=1e-12)
    # Check the seven exact normalized-abundance quotient forms.
    s = np.r_[1., result.N]/(1+sum(result.N))
    assert np.array_equal(result.ratios, [s[1]/s[0], s[2]/s[0], s[3]/s[0], s[0]/s[1], s[2]/s[1], s[3]/s[1], s[3]/s[2]])
    e = result.eU_linear
    expected = [*(U[:3]*(1+np.array([2, 3, 4])*e)), 1/U[0]*(1-2*e),
                1/U[5]*(1+e), 1/U[3]*(1+2*e), 1/U[4]*(1+e)]
    assert np.array_equal(result.linear_ratios, expected)
    legacy = invert(T, M, U, legacy_epsilon_mass=True)
    assert np.array_equal(result.ratios, legacy.ratios)
    assert legacy.eU == epsilon(result.alpha, legacy_epsilon_mass=True)
    assert legacy.eU != result.eU


def test_inversion_nonconvergence_and_lambda_errors():
    T, M, U, _ = forward()
    with pytest.raises(ValueError, match="did not converge"):
        invert(T, M, U, max_iterations=0)
    T, M, U, _ = forward(lam=-.2)
    with pytest.raises(ValueError, match="0 < lambda < 1"):
        invert(T, M, U)
    with pytest.raises(ValueError, match="inversion failed"):
        invert([1, 1, 1], [1, 1, 1], [1]*6)


def _uncertainty_case():
    T, M, U, N = forward()
    spike = load_spike(spike_dict())
    errors = np.array([.01, .01, .01, np.sqrt(2)*.01, np.sqrt(2)*.01, np.sqrt(2)*.01])
    solution = invert(T, M, U)
    return T, M, U, N, spike, errors, solution


def test_covariance_formula_and_schemes_agree():
    T, M, U, _, spike, errors, solution = _uncertainty_case()
    V = covariance_from_se(U[:3], errors)
    assert_allclose(V, np.diag((U[:3]*.0001)**2), atol=1e-20)
    result = propagate(T, M, U, spike.se_pct, errors, errors, solution)
    np.testing.assert_array_equal(result.Vu, result.Vu.T)
    np.testing.assert_array_equal(result.VN, result.VN.T)
    assert np.all(np.linalg.eigvalsh(result.Vu) > 0)
    assert_allclose(result.hamelin_sigma2, result.exponential_sigma2, rtol=.02)
    exponential = propagate(T, M, U, spike.se_pct, errors, errors, solution, scheme="rudge_exponential")
    assert np.array_equal(exponential.sigma2, exponential.exponential_sigma2)
    assert np.array_equal(result.sigma2, result.hamelin_sigma2)
    assert not np.array_equal(result.sigma2, exponential.sigma2)


def test_exponential_jacobians_finite_difference():
    T, M, U, _, _, _, solution = _uncertainty_case()
    analytic = exponential_jacobians(T, M, U[:3], solution)
    for which in range(3):
        numeric = np.zeros((3, 3))
        for column in range(3):
            args = [T.copy(), M.copy(), U[:3].copy()]
            # This scale balances the ill-conditioned alpha solution's rounding
            # against central-difference truncation; all ratios remain invented.
            step = args[which][column]*2e-5
            args[which][column] += step
            plus = invert(args[0], args[1], six(args[2])).N
            args[which][column] -= 2*step
            minus = invert(args[0], args[1], six(args[2])).N
            numeric[:, column] = (plus-minus)/(2*step)
        assert_allclose(analytic[which], numeric, rtol=1e-6, atol=1e-8)


@pytest.mark.parametrize("kind,factor", [("1sd_rel_pct", 1), ("2sd_rel_pct", .5), ("1sd_rel", 100),
                                          ("2sd_rel", 50), ("1sd_abs", None), ("2sd_abs", None)])
def test_spike_error_conversion(tmp_path, kind, factor):
    data = spike_dict()
    ratios = data["spike"]["versions"][0]["ratios"]
    for entry in ratios.values():
        entry["uncertainty_type"] = kind
    result = load_spike(data)
    for i, entry in enumerate(ratios.values()):
        expected = entry["uncertainty"]*(factor if factor is not None else (100 if kind == "1sd_abs" else 50)/entry["value"])
        assert result.se_pct[i] == expected
    toml_spike = load_spike(spike_toml(tmp_path / "spike.toml"))
    assert toml_spike.id == "TEST-DS74" and toml_spike.version == "test-1"


def test_spike_missing_and_unknown_uncertainties():
    data = spike_dict()
    ratios = data["spike"]["versions"][0]["ratios"]
    del ratios[INPUT_RATIOS[-1]]
    with pytest.raises(ValueError, match="206Pb/207Pb"):
        load_spike(data)
    data = spike_dict()
    del data["spike"]["versions"][0]["ratios"][INPUT_RATIOS[0]]["uncertainty"]
    with pytest.raises(ValueError, match="uncertainty"):
        load_spike(data)
    data = spike_dict()
    data["spike"]["versions"][0]["ratios"][INPUT_RATIOS[0]]["uncertainty_type"] = "unknown"
    with pytest.raises(ValueError, match="unsupported"):
        load_spike(data)


def test_combine_identical_half_covariance_and_inflation():
    x, V = np.array([17.5, 15.5, 37.5]), np.diag([.01, .02, .03])
    result = SimpleNamespace(ratios=x, covariance=V)
    identical = combine([result, result])
    assert_allclose(identical.value, x, rtol=1e-15)
    assert_allclose(identical.covariance, V/2)
    assert identical.MSWD < 1e-20 and not identical.inflated
    second = SimpleNamespace(ratios=x+1, covariance=V)
    ordinary = combine([result, second], inflate=False)
    inflated = combine([result, second])
    assert inflated.inflated and inflated.MSWD > 1
    assert inflated.overdispersion_rel > 0
    assert np.all(np.diag(inflated.covariance) > np.diag(ordinary.covariance))
    assert not np.allclose(inflated.covariance, ordinary.covariance*inflated.MSWD)
    assert combine([result]).MSWD is None
    with pytest.raises(ValueError, match="empty"):
        combine([])
    with pytest.raises(ValueError, match="positive definite"):
        combine([SimpleNamespace(ratios=x, covariance=-V)])


def _pair(tmp_path, label="S1"):
    _, M, U, _ = forward()
    ic = workbook(tmp_path / f"{label}-IC.xlsx", U[:3], noise=2e-5, seed=74+sum(map(ord, label)))
    ds = workbook(tmp_path / f"{label}-DS.xlsx", M, noise=2e-5, seed=75+sum(map(ord, label)))
    return ic, ds


def test_pair_result_provenance_serialization_and_scheme(tmp_path):
    ic, ds = _pair(tmp_path)
    result = reduce_pair(ic, ds, spike_dict())
    payload = result.to_dict()
    assert payload["ic"]["N3"] == 36
    assert payload["ds"]["N3"] == 36
    assert payload["ic"]["sha256"] == hashlib.sha256(ic.read_bytes()).hexdigest()
    assert len(payload["ratios"]) == len(payload["sigma2_abs"]) == 7
    assert json.dumps(payload, allow_nan=False) == json.dumps(result.to_dict(), allow_nan=False)
    assert_allclose(result.ratios[:3], [17.5, 15.5, 37.5], rtol=.002)
    with pytest.raises(FrozenInstanceError):
        result.engine_version = "bad"
    exp_result = reduce_pair(ic, ds, spike_dict(), scheme="rudge_exponential")
    assert np.array_equal(exp_result.covariance, exp_result.VN)
    assert np.array_equal(result.covariance, result.Vu)
    assert_allclose(combine([exp_result, exp_result]).covariance, exp_result.VN/2, rtol=1e-10)


def test_cli_two_pairs_and_atomic_failure(tmp_path):
    pairs = [_pair(tmp_path, name) for name in ("S1", "S2")]
    output = tmp_path / "out.json"
    command = [sys.executable, "scripts/pbcomp_reduce.py", "--json", str(output)]
    for ic, ds in pairs:
        command += ["--pair", str(ic), str(ds)]
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=environment,
                             check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode == 0, process.stderr
    payload = json.loads(output.read_text())
    assert payload["format"] == "filament-pb-ratios/1"
    assert len(payload["records"]) == 2
    assert all(p["publication"]["ic"]["N1"] == 40 and p["publication"]["ds"]["N3"] == 36 for p in payload["records"])
    original = output.read_bytes()
    process = subprocess.run(command+["--pair", str(tmp_path / "missing.xlsx"), str(pairs[0][1])],
                             cwd=Path(__file__).resolve().parents[1], env=environment,
                             check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode != 0 and "missing.xlsx" in process.stderr
    assert output.read_bytes() == original


def test_cli_rejects_duplicate_original_without_traceback(tmp_path):
    original = workbook(tmp_path/'same.xlsx')
    duplicate = tmp_path/'duplicate.xlsx'
    duplicate.write_bytes(original.read_bytes())
    command = [sys.executable, 'scripts/pbcomp_reduce.py', '--pair', str(original), str(duplicate),
               '--json', str(tmp_path/'output.json')]
    process = subprocess.run(command, check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode == 1 and 'distinct' in process.stderr
    assert 'Traceback' not in process.stderr


@pytest.mark.parametrize("bad", ["version_scalar", "ratios_scalar", "type_list", "no_error_type"])
def test_spike_malformed_schema_is_a_clear_error(tmp_path, bad):
    if bad == "version_scalar":
        text = '[spike]\nversions = [1]\n'
    elif bad == "ratios_scalar":
        text = '[spike]\nratios = 1\n'
    else:
        path = spike_toml(tmp_path / "spike.toml")
        text = path.read_text()
        text = text.replace('uncertainty_type = "1sd_rel_pct"', 'uncertainty_type = []' if bad == "type_list" else '', 1)
        if bad == "no_error_type":
            text = text.replace(',  }', ' }')
    path = tmp_path / "bad.toml"
    path.write_text(text)
    with pytest.raises(ValueError):
        load_spike(path)


def test_hamelin_independent_reference_equations():
    T, M, U, _, spike, errors, solution = _uncertainty_case()
    VT = covariance_from_se(T, spike.se_pct)
    VM, VU = covariance_from_se(M, errors), covariance_from_se(U[:3], errors)
    # Repeat the documented recipe directly, independent of the engine's helpers.
    A = np.array([[M[i]-T[i], (i+2)*M[i], -(i+2)*U[i]] for i in range(3)])
    q, r, e = np.linalg.solve(A, U[:3]-M)
    u = np.array([U[0]*(1+2*e), U[1]*(1+3*e), U[2]*(1+4*e), 1/U[0]*(1-2*e),
                  1/U[5]*(1+e), 1/U[3]*(1+2*e), 1/U[4]*(1+e)])
    d = np.array([2., 3., 4.])
    S = np.diag(1+e*d)
    R = np.diag(1+q+d*r)
    C = q*q*VT+S@VU@S+R@VM@R
    B = np.linalg.solve(A, C)@np.linalg.inv(A).T
    h = d*U[:3]
    G = np.linalg.inv(A)[2, :]*(1+e*d)
    b = S@VU@G
    V = S@VU@S+B[2, 2]*np.outer(h, h)+np.outer(b, h)+np.outer(b, h).T
    a, b, c = np.sqrt(np.diag(V))
    fourth = a/u[0]*u[3]
    fifth = np.sqrt((b/u[1])**2+(a/u[0])**2-2*V[0, 1]/(u[1]*u[0]))*u[4]
    sixth = np.sqrt((c/u[2])**2+(a/u[0])**2-2*V[0, 2]/(u[2]*u[0]))*u[5]
    seventh = np.sqrt((c/u[2])**2+(b/u[1])**2-2*V[1, 2]/(u[2]*u[1]))*u[6]
    sigmas = np.array([a, b, c, fourth, fifth, sixth, seventh])
    cov1 = u[5]*u[4]*((sixth/u[5])**2+(fifth/u[4])**2-(seventh/u[6])**2)/2
    cov2 = u[4]*u[3]*((fifth/u[4])**2+(fourth/u[3])**2-(b/u[1])**2)/2
    rhos = [V[1, 0]/(b*a), V[2, 0]/(c*a), cov1/(fifth*sixth), cov2/(fourth*fifth)]
    result = propagate(T, M, U, spike.se_pct, errors, errors, solution)
    assert_allclose(result.Vu, V, rtol=1e-14)
    assert_allclose(result.sigma2, 2*sigmas, rtol=1e-14)
    assert_allclose(result.rhos, rhos, rtol=1e-14)


def test_dynamic_negative_204_outlier_uses_reference_filter(tmp_path):
    arrays = intensities([17.5, 15.5, 37.5], noise=0.)
    arrays["Pb204+Hg204 S1 int"][2:4] *= -1
    result = reduce_dynamic(read_phoenix_pb_composition(workbook(tmp_path / 'S1.xlsx', arrays=arrays)))
    assert (result.N1, result.N2, result.N3) == (40, 38, 36)
    assert np.flatnonzero(~result.outlier_mask).tolist() == [0, 1, 2, 3]
    assert_allclose(result.means, six([17.5, 15.5, 37.5]), rtol=0, atol=1e-12)
