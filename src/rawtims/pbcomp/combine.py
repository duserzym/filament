"""Multivariate inverse-covariance weighted Pb composition means."""
from __future__ import annotations
from dataclasses import dataclass
import numpy as np
from ._common import vector, readonly


@dataclass(frozen=True)
class CombinedComposition:
    value: np.ndarray
    covariance: np.ndarray
    MSWD: float | None
    n: int
    inflated: bool

    def to_dict(self):
        return {"value": self.value.tolist(), "covariance": self.covariance.tolist(),
                "MSWD": self.MSWD, "n": self.n, "inflated": self.inflated}


def combine(results, *, inflate=True) -> CombinedComposition:
    """Use each result's selected-scheme covariance; n=1 has undefined MSWD."""
    results = list(results)
    if not results:
        raise ValueError("cannot combine an empty result list")
    values, weights = [], []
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
    covariance = np.linalg.inv(np.sum(weights, axis=0))
    value = covariance@np.sum([w@x for w, x in zip(weights, values)], axis=0)
    n = len(results)
    chi2 = float(sum((x-value)@w@(x-value) for x, w in zip(values, weights)))
    mswd = chi2/(3*(n-1)) if n > 1 else None
    inflated = bool(inflate and mswd is not None and mswd > 1)
    if inflated:
        covariance *= mswd
    return CombinedComposition(readonly(value), readonly(covariance), mswd, n, inflated)
