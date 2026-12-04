"""Dynamic Phoenix Pb ratios, preserving the 2025 reference operation order."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS, PhoenixPbRun

from ._common import INPUT_RATIOS, readonly


@dataclass(frozen=True)
class DynamicResult:
    N1: int
    N2: int
    N3: int
    mean_I208S1: float
    means: np.ndarray
    se_pct: np.ndarray
    intensity_mask: np.ndarray
    outlier_mask: np.ndarray
    accepted_mask: np.ndarray
    manual_mask: np.ndarray

    def to_dict(self):
        return {"N1": self.N1, "N2": self.N2, "N3": self.N3, "mean_I208S1": self.mean_I208S1,
                "means": dict(zip(INPUT_RATIOS, map(float, self.means))),
                "se_pct": dict(zip(INPUT_RATIOS, map(float, self.se_pct))),
                "intensity_mask": self.intensity_mask.tolist(), "outlier_mask": self.outlier_mask.tolist(),
                "accepted_mask": self.accepted_mask.tolist(), "manual_mask": self.manual_mask.tolist()}


def _ratios(r, reference=None):
    r1, r2, r3, r4, r5, r6, r10, r11 = r
    R86 = (r6*r10*r11)**(1/3)
    R86bar = np.mean(R86 if reference is None else R86[reference])
    UF1 = (r1*r2*R86bar)**0.5
    UF2 = (r3*r4*R86bar)**0.5
    R76 = (UF1*UF2)**0.5
    UF4 = (r5*r6)/R86bar
    return np.array([1/UF4, R76/UF4, R86/UF4, 1/R86, R76/R86, 1/R76])


def cycle_ratios(run: PhoenixPbRun, intensity_mask=None):
    """Dynamic per-cycle values for review, before filtering."""
    a, b, c, d, e, f, g, h, i, j = [np.asarray(run.intensities[k]) for k in INTENSITY_COLUMNS]
    with np.errstate(divide='ignore', invalid='ignore'):
        return _ratios(np.array([b/c, f/e, f/g, i/h, d/c, h/j, a/c, e/g]), intensity_mask)


def reduce_dynamic(run: PhoenixPbRun, *, min_relative_intensity=0.2, outlier_sd=2.0,
                   mask=None) -> DynamicResult:
    """Apply one strict two-ratio outlier pass and then recompute dynamic ratios.

    A zero-width strict acceptance interval rejects every cycle; it is an
    explicit insufficient-cycles error, including for perfectly constant data.
    """
    if not np.isfinite(min_relative_intensity) or min_relative_intensity < 0:
        raise ValueError("min_relative_intensity must be finite and nonnegative")
    if not np.isfinite(outlier_sd) or outlier_sd <= 0:
        raise ValueError("outlier_sd must be finite and positive")
    overrides = mask
    arrays = [np.asarray(run.intensities[name], dtype=np.float64) for name in INTENSITY_COLUMNS]
    n = len(run.cycle_numbers)
    if n < 2 or any(a.shape != (n,) or not np.all(np.isfinite(a)) for a in arrays):
        raise ValueError("dynamic reduction needs at least two finite, aligned cycles")
    I208S1, I207S1, I206S1, I204S1, I208S2, I207S2, I206S2, I208S3, I207S3, I206S3 = arrays
    mask = I208S3 > min_relative_intensity*(np.mean(I208S3)+np.std(I208S3, ddof=1))
    n2 = int(np.sum(mask))
    if n2 < 2:
        raise ValueError("intensity filter retained fewer than two cycles")
    kept = [a[mask] for a in arrays]
    I208S1, I207S1, I206S1, I204S1, I208S2, I207S2, I206S2, I208S3, I207S3, I206S3 = kept
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        try:
            r = np.array([I207S1/I206S1, I207S2/I208S2, I207S2/I206S2, I207S3/I208S3,
                          I204S1/I206S1, I208S3/I206S3, I208S1/I206S1, I208S2/I206S2])
            initial = _ratios(r)
            mean, sd = np.mean(initial[:2], axis=1), np.std(initial[:2], axis=1, ddof=1)
            outlier = np.all((initial[:2] > (mean-outlier_sd*sd)[:, None]) &
                             (initial[:2] < (mean+outlier_sd*sd)[:, None]), axis=0)
            automatic = np.zeros(n, dtype=bool)
            automatic[np.flatnonzero(mask)] = outlier
            manual = np.ones(n, dtype=bool)
            # A manual mask can exclude cycles; it never overrides automatic rejection.
            for cycle, include in (overrides or {}).items():
                matches = np.flatnonzero(run.cycle_numbers == int(cycle))
                if len(matches) != 1 or not isinstance(include, bool):
                    raise ValueError('manual mask requires unique cycle numbers and boolean values')
                manual[matches[0]] = include
            accepted = automatic & manual
            n3 = int(np.sum(accepted))
            if n3 < 2:
                raise ValueError("strict outlier filter retained fewer than two cycles (possibly zero variance)")
            all_arrays = [np.asarray(run.intensities[k]) for k in INTENSITY_COLUMNS]
            a, b, c, d, e, f, g, h, i, j = [v[accepted] for v in all_arrays]
            final = _ratios(np.array([b/c, f/e, f/g, i/h, d/c, h/j, a/c, e/g]))
            means = np.mean(final, axis=1)
            se = (np.std(final, axis=1, ddof=1)/np.sqrt(n3))/means*100
        except FloatingPointError as error:
            raise ValueError("dynamic ratio calculation is nonfinite") from error
    return DynamicResult(n, n2, n3, float(np.mean(I208S1)), readonly(means), readonly(se),
                         readonly(mask, bool), readonly(automatic, bool), readonly(accepted, bool), readonly(manual, bool))
