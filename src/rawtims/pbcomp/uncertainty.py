"""Reference Hamelin propagation and Rudge et al. (2009) check covariance.

The independently implemented Rudge equations use the implicit exponential
solution Jacobian. See THIRD_PARTY_NOTICES for the toolbox MIT attribution.
All covariance matrices are 1 sigma; reported absolute errors are 2 sigma.
"""
from __future__ import annotations
from dataclasses import dataclass
import numpy as np
from ._common import DM, vector, readonly
from .inversion import InversionResult, P

SCHEMES = ("hamelin_linear_2025", "rudge_exponential")


def covariance_from_se(values, se_pct):
    x = vector(values, 3, "primary ratios")
    e = vector(se_pct, 6, "ratio percent SE", positive=False)/100
    if np.any(e < 0):
        raise ValueError("ratio percent SE must be nonnegative")
    V = np.diag((e[:3]*x)**2)
    V[0, 1] = V[1, 0] = x[0]*x[1]*(e[0]**2+e[1]**2-e[5]**2)/2
    V[0, 2] = V[2, 0] = x[0]*x[2]*(e[0]**2+e[2]**2-e[3]**2)/2
    V[1, 2] = V[2, 1] = x[1]*x[2]*(e[1]**2+e[2]**2-e[4]**2)/2
    # Do not project or modify the reference covariance, even if empirical
    # six-ratio errors are slightly inconsistent with positive definiteness.
    return V


def exponential_jacobians(T, M, U, solution: InversionResult):
    """Return dN/dT, dN/dM and dN/dU for the exponential solution."""
    T, M, U = vector(T, 3, "T"), vector(M, 3, "M"), vector(U, 3, "U")
    lam, alpha, beta = solution.lambda_, solution.alpha, solution.beta
    N = U*np.exp(-alpha*P)
    Mx = M*np.exp(-beta*P)
    dfdy = np.column_stack([T-N*(1+alpha*P), -N*P, Mx*P])
    K = np.array([[1, 0, 0], [alpha/(1-lam), 1/(1-lam), 0], [0, 0, 1]])
    try:
        dzdT = -K@np.linalg.solve(dfdy, lam*np.eye(3))
        dzdM = -K@np.linalg.solve(dfdy, -np.diag(np.exp(-beta*P)))
        dzdU = -K@np.linalg.solve(dfdy, (1-lam)*np.diag(np.exp(-alpha*P)))
    except np.linalg.LinAlgError as error:
        raise ValueError("singular exponential uncertainty Jacobian") from error
    g = -N*P
    return (np.outer(g, dzdT[1]), np.outer(g, dzdM[1]),
            np.diag(np.exp(-alpha*P))+np.outer(g, dzdU[1]))


def rudge_exponential(T, M, U, VT, VM, VU, solution):
    JT, JM, JU = exponential_jacobians(T, M, U, solution)
    return JT@VT@JT.T+JM@VM@JM.T+JU@VU@JU.T


def _sqrt(value):
    value = np.asarray(value)
    if np.any(value < 0) or not np.all(np.isfinite(value)):
        raise ValueError("uncertainty propagation produced negative or nonfinite variance")
    return np.sqrt(value)


def _rhos(V, sigmas, ratios):
    s1, s2, s3, s4, s5, s6, s7 = sigmas
    _, _, _, u4, u5, u6, u7 = ratios
    cov76_86 = u6*u5*((s6/u6)**2+(s5/u5)**2-(s7/u7)**2)/2
    cov46_76 = u5*u4*((s5/u5)**2+(s4/u4)**2-(s2/ratios[1])**2)/2
    denominators = np.array([s2*s1, s3*s1, s5*s6, s4*s5])
    if np.any(denominators <= 0):
        raise ValueError("correlations require positive propagated uncertainties")
    return np.array([V[1, 0]/(s2*s1), V[2, 0]/(s3*s1),
                     cov76_86/(s5*s6), cov46_76/(s4*s5)])


def hamelin_linear_2025(U, VT, VM, VU, solution):
    U = vector(U, 3, "IC primary ratios")
    q, r, eU, A = solution.q, solution.r, solution.eU_linear, solution.A
    S = np.diag(1+eU*DM)
    R = np.diag(1+q+DM*r)
    C1 = q**2*VT+S@VU@S+R@VM@R
    invA = np.linalg.inv(A)
    VB = np.linalg.solve(A, C1)@invA.T
    s2eU = VB[2, 2]
    dmU = DM*U
    G = invA[2, :]*(1+eU*DM)
    SVUG = S@VU@G
    Vu = S@VU@S+s2eU*np.outer(dmU, dmU)+np.outer(SVUG, dmU)+np.outer(SVUG, dmU).T
    u1, u2, u3, u4, u5, u6, u7 = solution.linear_ratios
    s1, s2, s3 = _sqrt(np.diag(Vu))
    s4 = s1/u1*u4
    s5 = _sqrt((s2/u2)**2+(s1/u1)**2-2*Vu[0, 1]/(u2*u1))*u5
    s6 = _sqrt((s3/u3)**2+(s1/u1)**2-2*Vu[0, 2]/(u3*u1))*u6
    s7 = _sqrt((s3/u3)**2+(s2/u2)**2-2*Vu[1, 2]/(u3*u2))*u7
    sigmas = np.array([s1, s2, s3, s4, s5, s6, s7])
    return Vu, sigmas, _rhos(Vu, sigmas, solution.linear_ratios)


def _exponential_errors(V, solution):
    # Derivatives of the seven reported abundance quotients with respect to N.
    x1, x2, x3 = solution.N
    H = np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1], [-1/x1**2, 0, 0],
                  [-x2/x1**2, 1/x1, 0], [-x3/x1**2, 0, 1/x1], [0, -x3/x2**2, 1/x2]])
    sigmas = _sqrt(np.diag(H@V@H.T))
    return sigmas, _rhos(V, sigmas, solution.ratios)


@dataclass(frozen=True)
class UncertaintyResult:
    Vu: np.ndarray
    VN: np.ndarray
    sigma2: np.ndarray
    rhos: np.ndarray
    hamelin_sigma2: np.ndarray
    exponential_sigma2: np.ndarray


def propagate(T, M, U, T_se_pct, M_se_pct, U_se_pct, solution, *, scheme="hamelin_linear_2025"):
    if scheme not in SCHEMES:
        raise ValueError(f"unknown uncertainty scheme: {scheme}")
    VT = covariance_from_se(T, T_se_pct)
    VM = covariance_from_se(M, M_se_pct)
    VU = covariance_from_se(np.asarray(U)[:3], U_se_pct)
    Vu, hs, hr = hamelin_linear_2025(np.asarray(U)[:3], VT, VM, VU, solution)
    VN = rudge_exponential(T, M, np.asarray(U)[:3], VT, VM, VU, solution)
    # Matrix products can differ across the diagonal by floating point roundoff.
    # Store one symmetric result locally and remotely (upbdb requires equality).
    Vu = (Vu + Vu.T)/2
    VN = (VN + VN.T)/2
    es, er = _exponential_errors(VN, solution)
    sigmas, rhos = (hs, hr) if scheme == SCHEMES[0] else (es, er)
    if not np.all(np.isfinite([*sigmas, *rhos])):
        raise ValueError("nonfinite propagated uncertainty or correlation")
    return UncertaintyResult(readonly(Vu), readonly(VN), readonly(2*sigmas), readonly(rhos),
                             readonly(2*hs), readonly(2*es))
