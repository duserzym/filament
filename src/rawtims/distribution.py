"""Expected-noise GLS diagnostics for one ratio, run and block scopes.

Flags are evidence for review, never masks. Shape moment SEs and mixture BIC
are exploratory iid-normal approximations when samples are correlated.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from statistics import NormalDist

import numpy as np

from rawtims.expected_math import chi2_quantile

SPREAD_CONFIDENCE = .95
DRIFT_P_THRESHOLD = .001
CLUSTER_MIN_N = 50
CLUSTER_BIC_IMPROVEMENT = 10.
CLUSTER_SEPARATION = 2.
CLUSTER_MIN_WEIGHT = .1
QQ_PROBABILITIES = (.01, .05, .1, .25, .5, .75, .9, .95, .99)


def spread_interval(nu):
    if nu < 1:
        return (math.nan, math.nan)
    alpha = (1-SPREAD_CONFIDENCE)/2
    return tuple(math.sqrt(chi2_quantile(p, nu)/nu) for p in (alpha, 1-alpha))


class PrecisionCache:
    """Reuse the full covariance inverse across single mask edits.

    Removing rows from a covariance uses the Schur complement of its precision,
    so ordinary cycle edits need quadratic work, without refactoring the run.
    """
    def __init__(self, covariance, rows=None):
        covariance = np.asarray(covariance, dtype=float)
        self.rows = np.flatnonzero(np.isfinite(np.diag(covariance)) & (np.diag(covariance) > 0)) if rows is None else np.asarray(rows)
        self.covariance = covariance[np.ix_(self.rows, self.rows)]
        self.precision = np.linalg.inv(self.covariance)
        self.blocks = {}
        self.block_statistics = {}

    def subset(self, rows):
        requested = np.asarray(rows)
        rows = np.searchsorted(self.rows, requested)
        if np.any(rows >= len(self.rows)) or not np.array_equal(self.rows[rows], requested):
            raise ValueError("expected covariance unavailable for selected rows")
        removed = np.setdiff1d(np.arange(len(self.covariance)), rows, assume_unique=True)
        p = self.precision[np.ix_(rows, rows)].copy()
        if len(removed):
            cross = self.precision[np.ix_(rows, removed)]
            p -= cross @ np.linalg.solve(self.precision[np.ix_(removed, removed)], cross.T)
        return p


def gls_center(values, covariance, precision=None):
    y = np.asarray(values)
    p = np.linalg.inv(covariance) if precision is None else precision
    weights = p.sum(axis=1)
    mean_variance = 1/weights.sum()
    center = float(weights@y*mean_variance)
    residual = y-center
    residual_variance = np.diag(covariance)-mean_variance
    z = np.divide(residual, np.sqrt(np.maximum(residual_variance, 0)),
                  out=np.zeros_like(residual), where=residual_variance > 0)
    return center, mean_variance, residual, z, p


def two_clusters(x):
    result = {"delta_bic": 0., "separation": 0., "min_weight": 0., "flag": False,
              "approximation": "exploratory equal-variance Gaussian mixture; iid BIC"}
    if len(x) < CLUSTER_MIN_N:
        return result
    x = np.asarray(x, dtype=float)
    var0 = float(np.var(x))
    if var0 <= 1e-15:
        return result
    x = (x-x.mean())/math.sqrt(var0)
    means = np.quantile(x, [.2, .8])
    variance, weight = 1., .5
    for _ in range(60):
        log_odds = math.log(weight/(1-weight)) + ((x-means[1])**2-(x-means[0])**2)/(2*variance)
        r = 1/(1+np.exp(-np.clip(log_odds, -700, 700)))
        total = r.sum()
        if min(total, len(x)-total) < 1:
            return result
        updated = np.array([r@x/total, (1-r)@x/(len(x)-total)])
        newvar = max(float(np.sum(r*(x-updated[0])**2+(1-r)*(x-updated[1])**2)/len(x)), 1e-6)
        change = np.max(np.abs(updated-means)) + abs(newvar-variance)
        means, variance, weight = updated, newvar, float(total/len(x))
        if change < 1e-4:
            break
    logs0 = math.log(weight)-(x-means[0])**2/(2*variance)
    logs1 = math.log(1-weight)-(x-means[1])**2/(2*variance)
    ll2 = float(np.sum(np.logaddexp(logs0, logs1)-.5*math.log(2*math.pi*variance)))
    ll1 = -len(x)/2*(math.log(2*math.pi)+1)
    result.update(delta_bic=2*(ll2-ll1)-2*math.log(len(x)),
                  separation=float(abs(means[1]-means[0])/math.sqrt(variance)), min_weight=min(weight, 1-weight))
    result["flag"] = (result["delta_bic"] > CLUSTER_BIC_IMPROVEMENT and
                      result["separation"] > CLUSTER_SEPARATION and result["min_weight"] > CLUSTER_MIN_WEIGHT)
    return result


@dataclass
class DistributionStats:
    n: int = 0
    nu: int = 0
    mean: float = math.nan
    mean_se: float = math.nan
    q: float = math.nan
    mswd: float = math.nan
    spread: float = math.nan
    spread_interval: tuple[float, float] = (math.nan, math.nan)
    standardized_residuals: np.ndarray = field(default_factory=lambda: np.array([]))
    rows: np.ndarray = field(default_factory=lambda: np.array([], dtype=int))
    skew: float = math.nan
    skew_se: float = math.nan
    excess_kurtosis: float = math.nan
    kurtosis_se: float = math.nan
    qq_normal: tuple[float, ...] = ()
    qq_observed: tuple[float, ...] = ()
    drift_slope: float = math.nan
    drift_se: float = math.nan
    drift_p: float = math.nan
    detrended_q: float = math.nan
    detrended_nu: int = 0
    clusters: dict = field(default_factory=dict)
    flags: tuple[str, ...] = ()
    reason: str = ""


def describe(values, covariance, cycles=None, *, rows=None, precision=None):
    y = np.asarray(values, dtype=float)
    n = len(y)
    result = DistributionStats(n=n, nu=max(0, n-1), rows=np.arange(n) if rows is None else np.asarray(rows))
    if n < 2:
        result.reason = "at least two retained cycles are required"
        return result
    center, vm, residual, z, p = gls_center(y, covariance, precision)
    q = float(residual @ p @ residual)
    result.mean, result.mean_se, result.q = center, math.sqrt(vm), q
    result.mswd = max(q, 0)/(n-1)
    result.spread = math.sqrt(result.mswd)
    result.spread_interval = spread_interval(n-1)
    result.standardized_residuals = z
    u = z-z.mean()
    variance = np.mean(u*u)
    if variance > 0:
        result.skew = float(np.mean(u**3)/variance**1.5)
        result.excess_kurtosis = float(np.mean(u**4)/variance**2-3)
    result.skew_se, result.kurtosis_se = math.sqrt(6/n), math.sqrt(24/n)
    result.qq_normal = tuple(NormalDist().inv_cdf(v) for v in QQ_PROBABILITIES)
    result.qq_observed = tuple(float(v) for v in np.quantile(z, QQ_PROBABILITIES))
    flags = ["spread"] if result.spread > result.spread_interval[1] else []
    detrended = z
    x = np.arange(n, dtype=float) if cycles is None else np.asarray(cycles, dtype=float)
    x = x-x.mean()
    if n >= 3 and np.ptp(x) > 0:
        design = np.column_stack([np.ones(n), x])
        parameter_cov = np.linalg.inv(design.T @ p @ design)
        coefficients = parameter_cov @ (design.T @ p @ y)
        result.drift_slope = float(coefficients[1])
        result.drift_se = math.sqrt(parameter_cov[1, 1])
        result.drift_p = math.erfc(abs(result.drift_slope/result.drift_se)/math.sqrt(2))
        error = y-design@coefficients
        result.detrended_q = float(error@p@error)
        result.detrended_nu = n-2
        detrended = error/np.sqrt(np.diag(covariance))
        if result.drift_p < DRIFT_P_THRESHOLD:
            flags.append("drift")
    result.clusters = two_clusters(detrended)
    if result.clusters["flag"]:
        flags.append("two_clusters")
    result.flags = tuple(flags)
    return result


@dataclass
class Distribution:
    run: DistributionStats
    blocks: dict[int, DistributionStats]
    model_id: str
    input_hash: str
    reason: str = ""


def distribution(analysis, key, model, *, precision_cache=None):
    model.require(key)
    cov = model.covariance(key)
    include = analysis.included_for(key)
    selected = np.flatnonzero(include)
    def stats(rows, block=None):
        if len(rows) < 2:
            return DistributionStats(n=len(rows), rows=rows, reason="at least two retained cycles are required")
        c = cov[np.ix_(rows, rows)]
        precision = None
        if precision_cache is not None:
            if block is None:
                precision = precision_cache.subset(rows)
            else:
                scope_rows = np.flatnonzero(analysis.run.block == block)
                if block not in precision_cache.blocks:
                    scope_rows = np.intersect1d(scope_rows, precision_cache.rows)
                    precision_cache.blocks[block] = PrecisionCache(cov, scope_rows)
                precision = precision_cache.blocks[block].subset(rows)
        return describe(analysis.column(key)[rows], c, analysis.run.cycle[rows], rows=rows, precision=precision)
    run_stats = stats(selected)
    blocks = {}
    for b in analysis.blocks:
        rows = np.flatnonzero(include & (analysis.run.block == b))
        signature = (rows.tobytes(), analysis.column(key)[rows].tobytes(), analysis.run.cycle[rows].tobytes())
        cached = precision_cache.block_statistics.get(int(b)) if precision_cache is not None else None
        if np.array_equal(rows, selected):
            block_stats = run_stats
        elif cached is not None and cached[0] == signature:
            block_stats = cached[1]
        else:
            block_stats = stats(rows, int(b))
        blocks[int(b)] = block_stats
        if precision_cache is not None:
            precision_cache.block_statistics[int(b)] = (signature, block_stats)
    return Distribution(run_stats, blocks, model.model_id, model.input_hash)
