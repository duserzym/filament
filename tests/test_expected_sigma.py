"""Public, synthetic detector uncertainty validation."""
import hashlib

import numpy as np
import pytest

from rawtims.analysis import Analysis
from rawtims.expected_sigma import (
    BOLTZMANN,
    ExpectedUnavailable,
    NoiseInputs,
    compute_expected_sigma,
    daly_variance,
    faraday_variance,
)
from rawtims.readers import open_run
from rawtims.reprocess import reprocess
from scripts.make_raw_fixture import synthetic_raw, write_synthetic_workbook
from tests.expected_sigma_simulator import simulate


def test_analytic_detector_limits_and_dead_time():
    assert daly_variance(1000, 2) == 500
    assert daly_variance(1000, 2, 100) > daly_variance(1000, 2, 0)
    assert faraday_variance(0, 2, 1e11, 300) == 4*BOLTZMANN*300*1e11/4
    johnson = faraday_variance(0, 1, 1e11, 300)
    assert faraday_variance(0, 1, 1e11, 300, blank_variance_v2=2*johnson) == 2*johnson
    assert faraday_variance(.1, 1, 1e11, 300)-johnson == pytest.approx(1.6021892e-19*.1*1e11)
    with pytest.raises(ValueError):
        daly_variance(1e9, 1, 100)


def test_raw_fixture_end_to_end_and_explicit_unavailable(tmp_path):
    folder, p = synthetic_raw(tmp_path, cycles=5)
    run = open_run(write_synthetic_workbook(folder, p))
    unavailable = compute_expected_sigma(Analysis(run))
    assert not unavailable.available and "decoded .raw" in unavailable.reason
    raw = reprocess(run, p, noise_inputs=NoiseInputs(temperature_k=300))
    model = compute_expected_sigma(Analysis(raw))
    assert model.available and not model.reasons
    assert model.sigma("206/205 D").shape == (3,)
    assert model.input_hash == hashlib.sha256(model.input_json.encode()).hexdigest()
    assert model.input_hash == compute_expected_sigma(Analysis(raw)).input_hash
    missing = compute_expected_sigma(Analysis(raw), NoiseInputs())
    assert missing.sigma("206/205 D").min() > 0
    with pytest.raises(ExpectedUnavailable, match="temperature"):
        missing.require("206/208 F H1")


def test_correlated_interpolation_shared_beams_and_systematics(tmp_path):
    analysis = simulate(tmp_path, n=60, interpolate=True)
    model = compute_expected_sigma(analysis, NoiseInputs(temperature_k=300, multiplier_gain_relative_se=.01,
                                                        daly_dead_time_se_ns=1, r18_se=.00001))
    cov = model.covariance("206/205 D")
    assert np.any(np.abs(np.diag(cov, 1)) > 0)
    cross = model.covariance("206/205 D", "207/205 D")
    assert np.diag(cross).min() > 0  # shared denominator
    # A common multiplier gain cancels from Daly/Daly ratios.
    systematic = model.systematic_factors["206/205 D"]
    assert np.max(np.abs(systematic[:, :-2])) < 1e-12
    assert np.any(model.covariance("206/205 D", systematic=True) != cov)
    assert np.linalg.eigvalsh(cov).min() > 0


@pytest.mark.parametrize("kind,key", [("Pb", "206/205 D"), ("Pb", "206/208 F H1"), ("U", "233/235 oxide R18 0.002"), ("U", "238/235 oxide R18 0.002")])
def test_seeded_forward_scatter_chi_square(tmp_path, kind, key):
    # Aggregate eight independent runs: Q has sum(n-1) degrees of freedom.
    from rawtims.expected_math import chi2_quantile
    q = 0.
    nu = 0
    flagged = 0
    count = 0
    for seed in range(8):
        path = tmp_path/str(seed)
        path.mkdir()
        analysis = simulate(path, kind, seed=1742+seed, n=128)
        model = compute_expected_sigma(analysis)
        y = analysis.column(key)
        c = model.covariance(key)
        weight = np.linalg.solve(c, np.ones(len(y)))
        mean = weight@y/weight.sum()
        residual = y-mean
        q += residual@np.linalg.solve(c, residual)
        nu += len(y)-1
        z = residual/np.sqrt(np.diag(c)-1/weight.sum())
        flagged += int(np.sum(np.abs(z) > 4))
        count += len(y)
    assert chi2_quantile(.025, nu) < q < chi2_quantile(.975, nu), (q, nu)
    assert flagged <= 2, (flagged, count)  # nominal expectation 0.065 over 1024


def test_nominal_four_sigma_false_positive_rate():
    # Independent high-count Poisson arrivals, five retained integrations per
    # cycle, no dead time. 500k forward cycles resolve a nominal 6.33e-5 tail.
    import math
    rng = np.random.default_rng(20261208)
    n = 500_000
    numerator = rng.poisson(20_000, (n, 5)).mean(axis=1)
    denominator = rng.poisson(10_000, (n, 5)).mean(axis=1)
    ratio = numerator/denominator
    variance = (20_000/5)/10_000**2 + 20_000**2*(10_000/5)/10_000**4
    z = (ratio-ratio.mean())/np.sqrt(variance*(1-1/n))
    flagged = int((np.abs(z) > 4).sum())
    nominal = math.erfc(4/math.sqrt(2))
    se = math.sqrt(nominal*(1-nominal)/n)
    assert abs(flagged/n-nominal) < 1.96*se, (flagged, n, nominal)


def test_oxide_analytic_jacobian_and_shared_r18(tmp_path):
    from rawtims.expected_sigma import _functions
    analysis = simulate(tmp_path, "U", n=60)
    d = analysis.run.decoded_acquisition
    jets, _ = _functions(analysis, d)
    x, y = (analysis.column(str(m)) for m in (265, 267))
    h = 2*analysis.run.reduction_parameters.oxide_r18
    denom = y-h*x
    nc = len(d.collectors)
    expected = np.zeros((60, nc+1))
    expected[:, d.collectors.index("Low3")] = y/denom**2
    expected[:, d.collectors.index("Low2")] = -x/denom**2
    expected[:, -1] = 2*x*x/denom**2
    np.testing.assert_allclose(jets["233/235 oxide R18 0.002"].g, expected)
    model = compute_expected_sigma(analysis, NoiseInputs(temperature_k=300, r18_se=1e-5))
    shared = model.systematic_factors["233/235 oxide R18 0.002"][:, -1]
    np.testing.assert_allclose(shared, 2*x*x/denom**2*1e-5)
    assert np.diag(model.covariance("233/235 oxide R18 0.002", "238/235 oxide R18 0.002")).min() > 0


def test_ece_retained_counts_and_multiple_block_covariance(tmp_path):
    analysis = simulate(tmp_path, n=100, blocks=2, ece=True, interpolate=True)
    model = compute_expected_sigma(analysis)
    assert model.available
    trace = analysis.run.decoded_acquisition.noise_trace
    assert any(not group["keep"].all() for group in trace["averages"])
    cov = model.covariance("206/205 D")
    np.testing.assert_array_equal(cov[:50, 50:], 0)  # independent block baselines
    assert np.any(np.abs(np.diag(cov[:50, :50], 1)) > 0)
    # Retained weights are provenance inputs, not inferred from cycle counts.
    import json
    assert json.loads(model.input_json)["retained"][0]["keep"] == trace["averages"][0]["keep"].tolist()


def test_full_ratio_variance_formula_and_covariance_cancellation(tmp_path):
    analysis = simulate(tmp_path, n=60, interpolate=True)
    model = compute_expected_sigma(analysis)
    a, b = analysis.column('206 D'), analysis.column('205 D')
    va = np.diag(model.intensity_covariance((2, 'Multiplier')))
    vb = np.diag(model.intensity_covariance((1, 'Multiplier')))
    cab = np.diag(model.intensity_covariance((2, 'Multiplier'), (1, 'Multiplier')))
    expected = va/b**2+a*a*vb/b**4-2*a*cab/b**3
    np.testing.assert_allclose(model.variance('206/205 D'), expected, rtol=1e-13)


def test_partial_terminal_variance_uses_retained_three_integrations(tmp_path):
    analysis = simulate(tmp_path, 'U', n=2, terminal_integrations=3)
    model = compute_expected_sigma(analysis)
    covariance = model.intensity_covariance((0, 'Low3'))
    independent = np.diag(covariance)-covariance[0, 1]
    assert independent[1]/independent[0] == pytest.approx(10/3, rel=.01)
    trace = analysis.run.decoded_acquisition.noise_trace
    assert len(trace['averages'][-1]['keep']) == 3


@pytest.mark.parametrize('interpolate', [False, True])
def test_seeded_ece_scatter_through_baseline_and_interpolation(tmp_path, interpolate):
    from rawtims.expected_math import chi2_quantile
    q, nu = 0., 0
    for seed in range(8):
        path = tmp_path/str(seed)
        path.mkdir()
        analysis = simulate(path, seed=1742+seed, n=128, blocks=2, ece=True, interpolate=interpolate)
        model = compute_expected_sigma(analysis)
        # 204 has ten acquisitions: unlike a five-scan mean it can trigger the
        # decoder's strict 2 sample-SD ECE rejection on Gaussian peak noise.
        y = analysis.column('206/204 D')
        cov = model.covariance('206/204 D')
        weights = np.linalg.solve(cov, np.ones(len(y)))
        residual = y-weights@y/weights.sum()
        q += residual@np.linalg.solve(cov, residual)
        nu += len(y)-1
    assert chi2_quantile(.025, nu) < q < chi2_quantile(.975, nu), (q, nu)


def test_ece_conditional_variance_calibration_is_reproducible_and_gated():
    from rawtims.expected_ece import ECEUnavailable, calibration, variance_multiplier
    from tests.expected_ece_calibration import calibrate
    reference = calibration()['tables']['10']['9']
    synthetic = calibrate(10, replicates=200_000)['9']
    assert abs(synthetic['scale']-reference['scale']) < 4*np.hypot(synthetic['se'], reference['se'])
    assert variance_multiplier(10, 10, 2, 5) == 1
    assert variance_multiplier(10, 9, 2, 5) > 1
    assert variance_multiplier(10, 8, 2, 5) < 1
    with pytest.raises(ECEUnavailable, match='calibration'):
        variance_multiplier(10, 9, 3, 5)
    with pytest.raises(ECEUnavailable, match='calibration'):
        variance_multiplier(30, 24, 2, 5)


def test_ece_four_sigma_false_positive_rate():
    import math

    from rawtims.expected_ece import variance_multiplier
    from rawtims.readers.ionvantage_raw import rejection_mean
    rng = np.random.default_rng(20261210)
    n = 500_000
    x = rng.poisson(16080., (5, n)).astype(float)
    a, ka = rejection_mean(x, 2, 5, return_keep=True)
    va = np.sum(x*ka, axis=0)/ka.sum(axis=0)**2
    x = rng.poisson(2080., (10, n)).astype(float)
    b, kb = rejection_mean(x, 2, 5, return_keep=True)
    k = kb.sum(axis=0)
    vb = np.sum(x*kb, axis=0)/k**2
    for retained in np.unique(k):
        vb[k == retained] *= variance_multiplier(10, int(retained), 2, 5)
    a -= 80  # Known synthetic blank; a shared estimate cancels from centring.
    b -= 80
    y = a/b
    variance = va/b**2+a*a*vb/b**4
    w = 1/variance
    center = w@y/w.sum()
    z = (y-center)/np.sqrt(variance-1/w.sum())
    flags = int(np.sum(np.abs(z) > 4))
    nominal = math.erfc(4/math.sqrt(2))
    assert abs(flags/n-nominal) < 1.96*math.sqrt(nominal*(1-nominal)/n), (flags, n)
