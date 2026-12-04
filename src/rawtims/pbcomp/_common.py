"""Shared measured-ratio ordering and immutable arrays."""
from __future__ import annotations

import numpy as np

INPUT_RATIOS = ("206Pb/204Pb", "207Pb/204Pb", "208Pb/204Pb", "206Pb/208Pb", "207Pb/208Pb", "206Pb/207Pb")


def readonly(value, dtype=np.float64):
    array = np.array(value, dtype=dtype, copy=True)
    array.setflags(write=False)
    return array
