"""Small offline chi-square probability helper for expected-noise validation."""
import math
from functools import lru_cache


def _gamma_cdf(a, x):
    if x <= 0:
        return 0.
    scale = math.exp(-x + a*math.log(x)-math.lgamma(a))
    if x < a+1:
        term = total = 1/a
        for k in range(1, 10000):
            term *= x/(a+k)
            total += term
            if abs(term) < abs(total)*1e-14:
                return min(1., total*scale)
    b, c = x+1-a, 1e300
    d = 1/b
    h = d
    for k in range(1, 10000):
        an = -k*(k-a)
        b += 2
        d = an*d+b
        c = b+an/c
        d = 1/(d if abs(d) > 1e-300 else 1e-300)
        c = c if abs(c) > 1e-300 else 1e-300
        delta = d*c
        h *= delta
        if abs(delta-1) < 1e-14:
            return max(0., 1-scale*h)
    raise ArithmeticError("incomplete gamma did not converge")


@lru_cache(maxsize=4096)
def chi2_quantile(probability, nu):
    if not 0 < probability < 1 or nu < 1:
        raise ValueError("chi-square requires 0<p<1 and positive degrees of freedom")
    lo, hi = 0., float(nu*2+20)
    while _gamma_cdf(nu/2, hi/2) < probability:
        hi *= 2
    for _ in range(64):
        mid = (lo+hi)/2
        if _gamma_cdf(nu/2, mid/2) < probability:
            lo = mid
        else:
            hi = mid
    return (lo+hi)/2


