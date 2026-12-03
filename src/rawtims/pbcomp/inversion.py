"""Linear and exponential Pb double-spike inversion.

The exponential equations follow Rudge et al. (2009), The double spike
toolbox, Chemical Geology 265, 420–431, doi:10.1016/j.chemgeo.2009.05.010. Independently implemented from the equations;
see THIRD_PARTY_NOTICES for the MIT attribution to John F. Rudge.
"""
from __future__ import annotations
from dataclasses import dataclass
import numpy as np
from ._common import DM, vector, readonly

MASSES = np.array([203.97302, 205.97444, 206.975872, 207.976627])
P = np.log(MASSES[1:]/MASSES[0])


@dataclass(frozen=True)
class InversionResult:
    ratios: np.ndarray
    N: np.ndarray
    q: float
    r: float
    eU_linear: float
    eM_linear: float
    linear_ratios: np.ndarray
    A: np.ndarray
    p: float
    lambda_: float
    alpha: float
    beta: float
    eU: float
    eM: float
    residual: np.ndarray
    iterations: int


def epsilon(x, *, legacy_epsilon_mass=False):
    ma = 205.944653 if legacy_epsilon_mass else 205.9744653
    mb = 203.9730436
    return float(((ma/mb)**(-x)-1)/(ma-mb))


def _state(y, T, M, U):
    lam, weighted_alpha, beta = y
    if lam == 1:
        raise ValueError("exponential inversion reached lambda = 1")
    alpha = weighted_alpha/(1-lam)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        N = U*np.exp(-alpha*P)
        Mx = M*np.exp(-beta*P)
        f = lam*T+(1-lam)*N-Mx
        J = np.column_stack([T-N*(1+alpha*P), -N*P, Mx*P])
    return alpha, N, Mx, f, J


def invert(T, M, U, *, legacy_epsilon_mass=False, max_iterations=50) -> InversionResult:
    """Solve the supplied reference laws using NumPy alone.

    U contains all six run ratios. Derived linear ratios and normalized
    exponential abundance quotients intentionally retain reference quirks.
    """
    T, M, U6 = vector(T, 3, "spike ratios"), vector(M, 3, "DS ratios"), vector(U, 6, "IC ratios")
    U = U6[:3]
    if not isinstance(max_iterations, int) or not 0 <= max_iterations <= 50:
        raise ValueError("max_iterations must be an integer from 0 to 50")
    A = np.column_stack([M-T, DM*M, -DM*U])
    try:
        q, r, eU = np.linalg.solve(A, U-M)
        u1, u2, u3 = U*(1+DM*eU)
        u4 = 1/U[0]*(1-2*eU)
        u5 = 1/U6[5]*(1+eU)
        u6 = 1/U6[3]*(1+2*eU)
        u7 = 1/U6[4]*(1+eU)
        eM_linear = r/(1+q)
        Q = q/(q+1)
        p = 1/(1+((1-Q)/Q)*((1+u1+u2+u3)/(1+T[0]+T[1]+T[2])))
        y = np.linalg.solve(np.column_stack([T-U, -U*P, M*P]), M-U)
        iterations = 0
        for iterations in range(1, max_iterations+1):
            _, _, _, f, J = _state(y, T, M, U)
            dy = np.linalg.solve(J, -f)
            y += dy
            if np.max(np.abs(dy)) < 1e-17:
                break
        alpha, N, _, f, _ = _state(y, T, M, U)
    except (np.linalg.LinAlgError, FloatingPointError, ZeroDivisionError) as error:
        raise ValueError(f"double-spike inversion failed: {error}") from error
    if not np.all(np.isfinite(f)) or np.max(np.abs(f)) > 1e-13*np.max(np.abs(M)):
        raise ValueError(f"exponential inversion did not converge after {max_iterations} iterations")
    lam, _, beta = map(float, y)
    if not 0 < lam < 1:
        raise ValueError(f"exponential inversion requires 0 < lambda < 1; got {lam}")
    s = np.array([1, *N])/(1+N[0]+N[1]+N[2])
    ratios = np.array([s[1]/s[0], s[2]/s[0], s[3]/s[0], s[0]/s[1], s[2]/s[1], s[3]/s[1], s[3]/s[2]])
    linear = np.array([u1, u2, u3, u4, u5, u6, u7])
    if not np.all(np.isfinite([*linear, p, eM_linear])) or np.any(linear <= 0):
        raise ValueError("linear inversion produced invalid ratios or spike proportion")
    return InversionResult(readonly(ratios), readonly(N), float(q), float(r), float(eU), float(eM_linear),
                           readonly(linear), readonly(A), float(p), lam, float(alpha), beta,
                           epsilon(alpha, legacy_epsilon_mass=legacy_epsilon_mass),
                           epsilon(beta, legacy_epsilon_mass=legacy_epsilon_mass), readonly(f), iterations)
