"""Shared ratio ordering and numerical input validation."""
from __future__ import annotations
import numpy as np

INPUT_RATIOS = ("206Pb/204Pb", "207Pb/204Pb", "208Pb/204Pb", "206Pb/208Pb", "207Pb/208Pb", "206Pb/207Pb")
OUTPUT_RATIOS = (*INPUT_RATIOS[:3], "204Pb/206Pb", "207Pb/206Pb", "208Pb/206Pb", "208Pb/207Pb")
DM = np.array([2., 3., 4.])


def vector(value, size, name, *, positive=True):
    result = np.asarray(value, dtype=np.float64)
    if result.shape != (size,) or not np.all(np.isfinite(result)):
        raise ValueError(f"{name} must contain {size} finite values")
    if positive and np.any(result <= 0):
        raise ValueError(f"{name} must be positive")
    return result.copy()


def readonly(value, dtype=np.float64):
    array = np.array(value, dtype=dtype, copy=True)
    array.setflags(write=False)
    return array
