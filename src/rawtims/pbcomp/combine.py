"""Multivariate inverse-covariance weighted Pb composition means."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ._common import readonly, vector


@dataclass(frozen=True)
class CombinedComposition:
    value: np.ndarray
    covariance: np.ndarray
    MSWD: float | None
    n: int
    inflated: bool
    overdispersion_rel: float = 0.0

    def to_dict(self):
        return {"value": self.value.tolist(), "covariance": self.covariance.tolist(),
                "MSWD": self.MSWD, "n": self.n, "inflated": self.inflated,
                "overdispersion_rel": self.overdispersion_rel}


def combine(results, *, inflate=True) -> CombinedComposition:
    """Contract D.2 relative random-effects mean (independent input records).

    ``inflate=False`` retains the fixed-effects option for existing callers.
    ``inflated`` now means a positive fitted relative dispersion, never MSWD
    multiplication. Covariance is inverse summed precision at the optimum.
    """
    results = list(results)
    if not results:
        raise ValueError("cannot combine an empty result list")
    values, weights, covariances = [], [], []
    for result in results:
        value = vector(result.ratios[:3], 3, "composition")
        covariance = np.asarray(result.covariance, dtype=float)
        if covariance.shape != (3, 3) or not np.all(np.isfinite(covariance)):
            raise ValueError("combination requires finite 3x3 covariances")
        if not np.allclose(covariance, covariance.T, rtol=1e-12, atol=0):
            raise ValueError("combination requires symmetric covariances")
        try:
            np.linalg.cholesky(covariance)
            weight = np.linalg.inv(covariance)
        except np.linalg.LinAlgError as error:
            raise ValueError("combination requires positive definite covariances") from error
        values.append(value)
        weights.append(weight)
        covariances.append(covariance)
    if len(results) == 1:
        return CombinedComposition(readonly(values[0]), readonly(covariances[0]), None, 1, False)
    covariance = np.linalg.inv(np.sum(weights, axis=0))
    # Center the GLS solve to avoid cancellation between large absolute ratios
    # in highly correlated covariances (identical records stay exactly equal).
    anchor = values[0]
    offsets = np.asarray(values) - anchor
    value = anchor + np.linalg.solve(np.sum(weights, axis=0),
                                    np.sum([w@x for w, x in zip(weights, offsets)], axis=0))
    n = len(results)
    chi2 = float(sum((x-value)@w@(x-value) for x, w in zip(values, weights)))
    mswd = chi2/(3*(n-1)) if n > 1 else None
    if not inflate:
        return CombinedComposition(readonly(value), readonly(covariance), mswd, n, False)
    baseline = value.copy()

    def fit(omega):
        mu = baseline.copy()
        # Fixed-point GLS, as specified by the shared contract. Damping avoids
        # oscillation for inputs with very different relative precision.
        for _ in range(1000):
            matrices = np.asarray(covariances) + np.diag((omega * mu)**2)
            w = np.linalg.inv(matrices)
            updated = anchor + np.linalg.solve(w.sum(axis=0), np.einsum('nij,nj->i', w, offsets))
            if np.max(np.abs((updated - mu) / mu)) < 1e-13:
                mu = updated
                break
            mu = (mu + updated) / 2
        else:
            raise ValueError('relative-overdispersion mean did not converge')
        matrices = np.asarray(covariances) + np.diag((omega * mu)**2)
        w = np.linalg.inv(matrices)
        residual = np.asarray(values) - mu
        objective = float(np.linalg.slogdet(matrices)[1].sum()
                          + np.einsum('ni,nij,nj->', residual, w, residual))
        return objective, mu, np.linalg.inv(w.sum(axis=0))

    # Work in scaled omega to resolve small (~1e-5) dispersions as accurately
    # as broad ones. Bracket until likelihood rises; zero is an exact candidate.
    scale = max(float(np.max(np.std(values, axis=0) / baseline)),
                float(np.max(np.sqrt(np.diagonal(covariances, axis1=1, axis2=2)) / baseline)), 1e-12)
    upper = scale
    for _ in range(64):
        if fit(upper * 2)[0] >= fit(upper)[0]:
            upper *= 2
            break
        upper *= 2
    else:
        raise ValueError('could not bracket relative overdispersion')
    a, b, golden = 0., upper / scale, (np.sqrt(5.) - 1.) / 2.
    c, d = b - golden * (b-a), a + golden * (b-a)
    fc, fd = fit(c * scale)[0], fit(d * scale)[0]
    for _ in range(100):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - golden * (b-a)
            fc = fit(c * scale)[0]
        else:
            a, c, fc = c, d, fd
            d = a + golden * (b-a)
            fd = fit(d * scale)[0]
    omega = (a+b) / 2 * scale
    optimum = fit(omega)
    if fit(0)[0] <= optimum[0]:
        omega, optimum = 0., fit(0)
    return CombinedComposition(readonly(optimum[1]), readonly(optimum[2]), mswd, n,
                               omega > 0, omega)
