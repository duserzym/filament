"""Compatibility statistics for legacy Tripoli, isolated from the reduction core.

RawRatio.CalcStats uses two naive binary64 sums in accepted cycle order.
Do not replace these loops with sum, NumPy reductions or a centred variance.
The operation order is also transcribed in parity.py's original reference and
tripoli_exchange.py's OG writer; percent SE multiplies by 100 before dividing.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext


@dataclass(frozen=True)
class TripoliStatistics:
    mean: float
    sd: float
    se: float
    se_pct: float
    n_used: int


def tripoli_statistics(accepted) -> TripoliStatistics:
    """Legacy statistics of finite positive accepted values, in cycle order.

    Callers select accepted cycles; signs/zero padding must not be interpreted
    as observations. Invalid inputs raise ValueError instead of silently
    dropping cycles. Empty input returns zeros; one observation has zero
    spread. Negative variance from cancellation returns NaN SD/SE/%SE, as
    C# Math.Sqrt does; it is never clamped into a misleading zero error.
    Overflow propagates IEEE infinity/NaN without changing the arithmetic.
    """
    total = squares = 0.0
    n = 0
    for item in accepted:
        x = float(item)
        if not math.isfinite(x) or x <= 0:
            raise ValueError('Tripoli accepted values must be finite and positive')
        total += x
        squares += x * x
        n += 1
    mean = total / n if n else 0.0
    variance = (squares - total * total / n) / (n - 1) if n > 1 else 0.0
    sd = math.sqrt(variance) if variance >= 0 else math.nan
    se = sd / math.sqrt(n) if n else 0.0
    return TripoliStatistics(mean, sd, se, 100 * se / mean if mean else 0.0, n)


def legacy_e7(value: float) -> str:
    """en-US .NET Framework E7: 8 digits, signed 3-digit exponent.

    Framework E7 first converts the binary64 value to 15 decimal digits,
    then rounds to eight, with midpoints away from zero. This intermediate
    conversion matters immediately below a decimal midpoint. See the legacy
    runtime's FormatDouble/DOUBLE_PRECISION and RoundNumber (docs/tripoli-parity.md).
    Negative zero prints as zero.
    """
    value = float(value)
    if not math.isfinite(value):
        return 'NaN' if math.isnan(value) else ('-Infinity' if value < 0 else 'Infinity')
    if value == 0:
        return '0.0000000E+000'
    with localcontext() as context:
        context.prec = 1100  # includes every binary64 subnormal exactly
        context.rounding = ROUND_HALF_UP
        number = Decimal(format(Decimal.from_float(value), '.14E'))
        mantissa, exponent = format(number, '.7E').split('E')
    return f'{mantissa}E{int(exponent):+04d}'


def is_legacy_replay(analysis) -> bool:
    """Use the existing persisted replay provenance, including session reloads."""
    return any(op.get('label', '').startswith('Imported from Tripoli project ')
               for op in analysis._history_view())


def analysis_tripoli_statistics(analysis, key, *, mapped=None) -> TripoliStatistics:
    """Select currently accepted valid cycles without changing Analysis."""
    import numpy as np

    if mapped is None:
        values = analysis.column(key)
        included = analysis.included_for(key)
    else:
        from rawtims.mapping import mapped_values
        values, included = mapped_values(analysis, mapped)
    accepted = values[included & np.isfinite(values) & (values > 0)]
    return tripoli_statistics(accepted)
