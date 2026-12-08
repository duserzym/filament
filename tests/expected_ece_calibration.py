"""Offline synthetic normal location-family calibration of vendor ECE.

For iid Gaussian integrations, the full mean M is independent of centred
residuals and thus of the translation-invariant ECE selection. If T is the
retained mean and k survive from n, Var(T | k)=sigma²/n + E[(T-M)² | k].
Relative to fixed-weight sigma²/k this gives k/n+k*E[(T-M)²|k]. No measured
ratio or intensity scatter enters this calibration. Use generate() to reproduce
the shipped ece-selection/1 table; rare outcomes need adequate MC support.
"""
import numpy as np

from rawtims.readers.ionvantage_raw import rejection_mean

SEED = 20261209
REPLICATES = 4_000_000


def calibrate(n, *, replicates=REPLICATES, batch=20_000):
    rng = np.random.default_rng(SEED+n)
    counts = np.zeros(n+1, dtype=np.int64)
    sums = np.zeros(n+1)
    sums2 = np.zeros(n+1)
    for start in range(0, replicates, batch):
        values = rng.normal(size=(n, min(batch, replicates-start)))
        mean, keep = rejection_mean(values, 2., 5., return_keep=True)
        retained = keep.sum(axis=0)
        delta2 = (mean-values.mean(axis=0))**2
        counts += np.bincount(retained, minlength=n+1)
        sums += np.bincount(retained, weights=delta2, minlength=n+1)
        sums2 += np.bincount(retained, weights=delta2**2, minlength=n+1)
    table = {}
    for k in np.flatnonzero(counts):
        conditional = sums[k]/counts[k]
        scale = k/n+k*conditional
        se = k*np.sqrt(max(0, sums2[k]/counts[k]-conditional**2)/counts[k])
        table[str(k)] = {"count": int(counts[k]), "scale": float(scale), "se": float(se)}
    return table


def generate():
    return {"schema": "ece-selection/1", "seed": SEED, "replicates": REPLICATES,
            "sigma": 2.0, "max_percent": 5.0, "synthetic_only": True, "generator": "numpy.PCG64",
            "tables": {str(n): calibrate(n) for n in (6, 7, 8, 9, 10, 30)}}
