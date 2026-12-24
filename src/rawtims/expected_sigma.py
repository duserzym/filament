"""Acquisition counting-noise model, with explicit unavailable results.

The decoded linear operator retains ECE weights, interpolation and shared block
blanks. Function Jacobians act on that operator; covariance is never guessed
from the scatter of the ratio being tested. See docs/expected-sigma.md.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field

import numpy as np

MODEL_ID = "expected-sigma/1"
BOLTZMANN = 1.380649e-23


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def array_hash(value):
    a = np.ascontiguousarray(value)
    return hashlib.sha256(str(a.shape).encode() + a.dtype.str.encode() + a.tobytes()).hexdigest()


@dataclass(frozen=True)
class NoiseInputs:
    # Temperature must be supplied: acquisition files do not record it.
    temperature_k: float | None = None
    daly_dead_time_se_ns: float = 0.0
    multiplier_gain_relative_se: float = 0.0
    faraday_gain_relative_se: dict[str, float] = field(default_factory=dict)
    r18_se: float = 0.0

    def __post_init__(self):
        for name, value in asdict(self).items():
            entries = value.values() if isinstance(value, dict) else [value]
            if any(not (v is None and name == "temperature_k") and
                   (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0)
                   for v in entries):
                raise ValueError(f"{name} must be finite and nonnegative")
        if self.temperature_k is not None and self.temperature_k <= 0:
            raise ValueError("temperature_k must be positive")
        from rawtims.reduction_params import COLLECTORS
        if set(self.faraday_gain_relative_se) - set(COLLECTORS):
            raise ValueError("unknown Faraday calibration collector")

    def to_dict(self):
        return asdict(self)


def daly_variance(measured_cps, integration_s, tau_ns=0.0, gain=1.0, *, corrected=True):
    """Fixed-window nonparalysable renewal variance (long-count limit).

    Var(N/t)=m(1-m*tau)^2/t, propagated through g*m/(1-m*tau).
    Thus the corrected variance is g²*m/[t*(1-m*tau)²].
    """
    m = np.asarray(measured_cps, dtype=float)
    f = 1 - m * tau_ns * 1e-9
    if integration_s <= 0 or np.any(m < 0) or np.any(f <= 0):
        raise ValueError("invalid/saturated Daly counting input")
    return gain**2 * m / integration_s * (f**-2 if corrected else f**2)


def faraday_variance(signal_v, integration_s, resistance_ohm, temperature_k, *,
                     blank_variance_v2=0.0, gain=1.0, charge_c=1.6021892e-19):
    """Ideal boxcar ENBW=1/(2t); blank total replaces, rather than adds to, Johnson.

    signal_v is the pre-gain net signal. Blank variance is measured before gain.
    The zero-signal noise floor is max(Johnson, measured total blank scatter).
    """
    if integration_s <= 0 or resistance_ohm <= 0 or temperature_k <= 0:
        raise ValueError("positive duration, resistor and temperature required")
    johnson = 4 * BOLTZMANN * temperature_k * resistance_ohm / (2 * integration_s)
    shot = charge_c * np.abs(signal_v) * resistance_ohm / integration_s
    return gain**2 * (np.maximum(johnson, blank_variance_v2) + shot)


class ExpectedUnavailable(ValueError):
    """Objective filtering cannot be evaluated for these inputs."""


class _Operator:
    """Linear storage for the few integrations/baselines contributing per beam."""
    def __init__(self, rows, sequences):
        width = max((len(entries) for row in rows for entries in row), default=0)
        self.indices = np.zeros((len(rows), sequences, width), dtype=np.int64)
        self.weights = np.zeros(self.indices.shape)
        for n, row in enumerate(rows):
            for s, entries in enumerate(row):
                for j, (a, weight) in enumerate(entries):
                    self.indices[n, s, j] = a
                    self.weights[n, s, j] = weight

    def apply(self, averages):
        return np.sum(self.weights[:, :, :, None, None]*averages[self.indices], axis=2)


class _Factors:
    """Materialize only requested functions and their active acquisition groups."""
    def __init__(self, gradient, operator, roots):
        self.gradient, self.operator, self.roots = gradient, operator, roots
        self._terms = None

    @property
    def terms(self):
        if self._terms is None:
            self._terms = {}
            for c in range(self.gradient.shape[2]):
                g = self.gradient[:, :, c]
                if not np.any(g):
                    continue
                coefficients = g[:, :, None]*self.operator.weights
                indices = self.operator.indices
                coefficients = coefficients*self.roots[indices, c]
                mask = coefficients != 0
                active = np.unique(indices[mask])
                factor = np.zeros((len(g), len(active)))
                rows = np.broadcast_to(np.arange(len(g))[:, None, None], mask.shape)[mask]
                np.add.at(factor, (rows, np.searchsorted(active, indices[mask])), coefficients[mask])
                factor.setflags(write=False)
                self._terms[c] = (active, factor)
        return self._terms


def _terms(factor):
    # An explicit matrix also supports analytic/synthetic model validation.
    return factor.terms if isinstance(factor, _Factors) else {None: (np.arange(factor.shape[1]), factor)}


def _cross_covariance(left, right):
    a, b = _terms(left), _terms(right)
    n = next(iter(a.values()))[1].shape[0] if a else left.gradient.shape[0]
    m = next(iter(b.values()))[1].shape[0] if b else right.gradient.shape[0]
    result = np.zeros((n, m))
    for c in a.keys() & b.keys():
        _, i, j = np.intersect1d(a[c][0], b[c][0], assume_unique=True, return_indices=True)
        result += a[c][1][:, i] @ b[c][1][:, j].T
    return result


@dataclass
class ExpectedSigma:
    model_id: str = MODEL_ID
    input_json: str = ""
    input_hash: str = ""
    reason: str = ""
    reasons: dict[str, str] = field(default_factory=dict)
    valid_rows: dict[str, np.ndarray] = field(default_factory=dict, repr=False)
    # Statistical factors have independent columns; systematic columns are shared.
    factors: dict[str, _Factors | np.ndarray] = field(default_factory=dict, repr=False)
    systematic_factors: dict[str, np.ndarray] = field(default_factory=dict, repr=False)
    beam_factors: dict[tuple[int, str], _Factors] = field(default_factory=dict, repr=False)
    systematic_beam_factors: dict[tuple[int, str], np.ndarray] = field(default_factory=dict, repr=False)
    _covariance: dict[tuple[str, str, bool], np.ndarray] = field(default_factory=dict, repr=False)

    @property
    def available(self):
        return bool(self.factors)

    def require(self, key):
        if key not in self.factors:
            raise ExpectedUnavailable("expected unavailable: " + self.reasons.get(key, self.reason or "unverified function"))

    def covariance(self, key, other=None, *, systematic=False):
        other = key if other is None else other
        self.require(key)
        self.require(other)
        cache_key = (key, other, systematic)
        if cache_key not in self._covariance:
            result = _cross_covariance(self.factors[key], self.factors[other])
            if systematic:
                result += self.systematic_factors[key] @ self.systematic_factors[other].T
            if key in self.valid_rows:
                result[~self.valid_rows[key], :] = np.nan
            if other in self.valid_rows:
                result[:, ~self.valid_rows[other]] = np.nan
            result.setflags(write=False)
            self._covariance[cache_key] = result
        return self._covariance[cache_key]

    def variance(self, key, *, systematic=False):
        self.require(key)
        terms = _terms(self.factors[key])
        v = sum((np.einsum("ij,ij->i", f, f) for _, f in terms.values()),
                np.zeros(len(self.systematic_factors[key])))
        if systematic:
            v += np.einsum("ij,ij->i", self.systematic_factors[key], self.systematic_factors[key])
        if key in self.valid_rows:
            v[~self.valid_rows[key]] = np.nan
        return v

    def sigma(self, key):
        return np.sqrt(self.variance(key))

    def intensity_covariance(self, beam, other=None, *, systematic=False):
        """Covariance of corrected (sequence index, collector name) intensities."""
        other = beam if other is None else other
        if beam not in self.beam_factors or other not in self.beam_factors:
            raise ExpectedUnavailable("expected unavailable: missing detector inputs for corrected intensity")
        cov = _cross_covariance(self.beam_factors[beam], self.beam_factors[other])
        if systematic:
            cov += self.systematic_beam_factors[beam] @ self.systematic_beam_factors[other].T
        return cov


class _Jet:
    """Small forward Jacobian for verified function algebra (no numerical steps)."""
    def __init__(self, value, gradient):
        self.v, self.g = value, gradient

    def __add__(self, b):
        if not isinstance(b, _Jet):
            return _Jet(self.v + b, self.g)
        return _Jet(self.v + b.v, self.g + b.g)

    __radd__ = __add__

    def __neg__(self):
        return _Jet(-self.v, -self.g)

    def __sub__(self, b):
        return self + (-b)

    def __mul__(self, b):
        if not isinstance(b, _Jet):
            return _Jet(self.v * b, self.g * b)
        return _Jet(self.v*b.v, self.g*b.v[:, None] + b.g*self.v[:, None])

    __rmul__ = __mul__

    def __truediv__(self, b):
        if not isinstance(b, _Jet):
            return _Jet(self.v/b, self.g/b)
        return _Jet(self.v/b.v, (self.g - b.g*(self.v/b.v)[:, None])/b.v[:, None])

    def sqrt(self):
        v = np.sqrt(self.v)
        return _Jet(v, self.g/(2*v[:, None]))


def _functions(analysis, decoded):
    from rawtims.reprocess import PB_INTENSITIES, U_INTENSITIES
    n, ns, nc = decoded.intensities.shape
    nb = ns*nc
    beams = {}
    for s in range(ns):
        for c, collector in enumerate(decoded.collectors):
            g = np.zeros((n, nb+1))
            g[:, s*nc+c] = 1
            beams[s, collector] = _Jet(decoded.intensities[:, s, c], g)
    mapping = PB_INTENSITIES if decoded.element == "Pb" else U_INTENSITIES
    out = {k: beams[v] for k, v in mapping.items()}
    if decoded.element == "Pb":
        d = {m: out[f"{m} D"] for m in (204, 205, 206, 207)}
        gain = out["Pb206+At206 S2 int"] / d[206]
        out["Faraday-Daly Gain"] = gain
        for m, p in ((206, 204), (206, 207), (206, 205), (207, 205), (204, 205)):
            out[f"{m}/{p} D"] = d[m]/d[p]
        out["208/205 D"] = out["Pb208 S4 int"]/(gain*d[205])
        h1 = out["Pb206+At206 S2 int"]/out["Pb208 S4 int"]
        h2 = out["Pb206+At206 S1 int"]/out["Pb208 S3 int"]
        out.update({"206/208 F H1": h1, "206/208 F H2": h2,
                    "206/208 F average": (h1*h2).sqrt(), "208 F (H1)": out["Pb208 S4 int"]})
    else:
        x, y, z = (out[str(m)] for m in (265, 267, 270))
        out.update({"265/267": x/y, "270/265": z/x,
                    "270/267": z if analysis.run.metadata.extra.get("270/267_intensity_alias") else z/y})
        for f in analysis.functions:
            if f.metadata.get("oxide_corrected") or f.metadata.get("derived") == "oxide":
                derived = f.metadata.get("derived") == "oxide"
                r18 = analysis.settings.r18 if derived else analysis.run.reduction_parameters.oxide_r18
                if r18 is None:
                    continue
                g = np.zeros((n, nb+1))
                g[:, -1] = 1
                h = _Jet(np.full(n, 2*r18), 2*g)
                a, b = x/(y-h*x), z/(y-h*x)
                if derived and analysis.settings.oxide_formula == "tripoli_java_00dc941":
                    b = z/(y-h*z)
                out[f.key] = {(233, 235): a, (238, 235): b, (238, 233): b/a}[(f.numerator_mass, f.denominator_mass)]
    return out, beams


def compute_expected_sigma(analysis, noise_inputs=None):
    """Build a model for one raw-reprocessed run, never for cached workbooks.

    Calibration uncertainties are exposed separately and excluded from cycle
    rejection. Missing Faraday inputs disable dependent functions only.
    """
    from pathlib import Path

    from rawtims.expected_ece import ECEUnavailable, calibration, variance_multiplier
    from rawtims.readers import UnsupportedFile
    from rawtims.readers.ionvantage_raw import decode_raw, raw_folder
    from rawtims.reduction_params import ReductionParameters
    result = ExpectedSigma()
    run = getattr(analysis, "run", None)
    if run is None or not hasattr(run, "reduction_parameters"):
        result.reason = "no decoded .raw acquisition model for this run type (including Phoenix/DS74)"
        return result
    p = run.reduction_parameters
    if not isinstance(p, ReductionParameters) or p.route != "raw" or run.provenance.get("reduction_route") != "raw":
        result.reason = "a decoded .raw reduction is required; cached cycle values have no acquisition noise model"
        return result
    if run.provenance.get("reduction_parameters_sha256") != p.sha256:
        result.reason = "reduction parameters differ from the decoded acquisition provenance"
        return result
    # These geometries have verified reduction algebra, but their full noise
    # Jacobians (including vendor Alpha/FC) have not yet been validated.
    from rawtims.readers.ionvantage_raw import U_DALY_METHODS, is_pb202_method
    if run.metadata.method in U_DALY_METHODS or is_pb202_method(run.metadata.method):
        result.reason = "expected sigma unavailable: acquisition-noise Jacobians for this Daly method are not validated"
        return result
    noise = noise_inputs if noise_inputs is not None else run.provenance.get("expected_sigma_inputs", {})
    noise = noise if isinstance(noise, NoiseInputs) else NoiseInputs(**noise)
    d = run.decoded_acquisition
    if d is None or d.noise_trace is None:
        folder = raw_folder(Path(run.raw.path))
        if folder is None:
            result.reason = "no .raw acquisition folder"
            return result
        try:
            d = decode_raw(folder, p, capture_noise=True)
        except (OSError, UnsupportedFile, ValueError) as error:
            result.reason = str(error)
            return result
    if d.hashes != run.provenance.get("raw_inputs") or not np.array_equal(d.block, run.block):
        result.reason = "decoded source hashes or row identities differ from the reduced run"
        return result
    trace = d.noise_trace
    raw, corrected, groups = trace["raw"], trace["corrected"], trace["averages"]
    n, ns, nc = d.intensities.shape
    na = len(groups)
    operator = _Operator(trace["operators"], ns)
    average_var = np.zeros((na, nc))
    average_systematic = np.zeros((na, nc, nc+1))
    unavailable = {}
    for c, collector in enumerate(d.collectors):
        for baseline_ids in trace["baseline_groups"]:
            # All groups in this block end before the next block's baseline.
            first = baseline_ids[0]
            next_first = min((b[0] for b in trace["baseline_groups"] if b[0] > first), default=na)
            scans = [corrected[groups[a]["start"]:groups[a]["stop"], c] for a in baseline_ids]
            blank = np.concatenate(scans)
            # Use pre-ECE scatter so clipping cannot silently shrink the noise floor.
            blank_var = float(sum(np.sum((v-v.mean())**2) for v in scans)/sum(len(v)-1 for v in scans))
            blank_mean = float(np.mean(blank))
            for a in range(first, next_first):
                group = groups[a]
                sl = slice(group["start"], group["stop"])
                keep = group["keep"][:, c]
                weights = keep / keep.sum()
                if collector == "Multiplier":
                    m = raw[sl, c]
                    if np.any(m < 0):
                        unavailable[c] = "negative Daly acquisition counts"
                        continue
                    if np.any(m < 20) and a not in baseline_ids:
                        unavailable[c] = "low Daly counts (<20 per integration); Gaussian objective filtering requires a count-model calibration"
                    v = daly_variance(m, trace["integration_s"], p.daly_dead_time_ns,
                                      p.multiplier_gain, corrected=p.correct_dead_time)
                    if a in baseline_ids:
                        v = np.maximum(v, blank_var)
                    f = 1-m*p.daly_dead_time_ns*1e-9
                    if p.correct_dead_time:
                        average_systematic[a, c, -1] = weights @ (p.multiplier_gain*m*m/f**2)*noise.daly_dead_time_se_ns*1e-9
                    gain_se = noise.multiplier_gain_relative_se
                else:
                    if noise.temperature_k is None or collector not in p.faraday_resistors_ohm:
                        unavailable[c] = f"{collector}: measured temperature and resistor are required for Faraday noise"
                        continue
                    gain = p.faraday_gains[collector] if p.apply_faraday_gains else 1.0
                    conversion = p.faraday_resistors_ohm[collector]*p.electron_charge_c if d.element == "Pb" else 1.0
                    pre_gain = corrected[sl, c]*conversion/gain
                    blank_v = blank_mean*conversion/gain
                    v = faraday_variance(pre_gain-blank_v, trace["integration_s"], p.faraday_resistors_ohm[collector],
                                         noise.temperature_k, blank_variance_v2=blank_var*(conversion/gain)**2,
                                         gain=gain, charge_c=p.electron_charge_c)/conversion**2
                    if a in baseline_ids:
                        # Baseline-estimator noise uses blank scatter or Johnson,
                        # without adding shot noise from an electronic zero offset.
                        v = np.full(len(weights), faraday_variance(0, trace["integration_s"], p.faraday_resistors_ohm[collector],
                            noise.temperature_k, blank_variance_v2=blank_var*(conversion/gain)**2,
                            gain=gain, charge_c=p.electron_charge_c)/conversion**2)
                    gain_se = noise.faraday_gain_relative_se.get(collector, 0.0) if p.apply_faraday_gains else 0.0
                correction = 1.0
                try:
                    correction = variance_multiplier(len(keep), int(keep.sum()),
                        p.integration_rejection.sigma, p.integration_rejection.max_percent)
                except ECEUnavailable as error:
                    if np.any((operator.indices == a) & (operator.weights != 0)):
                        unavailable[c] = str(error)
                average_var[a, c] = (weights**2 @ v)*correction
                average_systematic[a, c, c] = weights @ corrected[sl, c] * gain_se
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        functions, beams = _functions(analysis, d)
    roots = np.sqrt(average_var)
    systematic_beams = operator.apply(average_systematic)
    for (s, collector) in beams:
        c = d.collectors.index(collector)
        if c not in unavailable:
            gradient = beams[s, collector].g[:, :-1].reshape(n, ns, nc)
            result.beam_factors[s, collector] = _Factors(gradient, operator, roots)
            result.systematic_beam_factors[s, collector] = systematic_beams[:, s, c, :]
    for f in analysis.functions:
        jet = functions.get(f.key)
        if jet is None:
            result.reasons[f.key] = "function algebra is not decoded"
            continue
        gradient = jet.g[:, :-1].reshape(n, ns, nc)
        valid = np.isfinite(jet.g).all(axis=1) & np.isfinite(jet.v)
        missing = [reason for c, reason in unavailable.items() if np.any(gradient[valid, :, c] != 0)]
        if missing:
            result.reasons[f.key] = "; ".join(missing)
            continue
        if not valid.any() or not np.allclose(jet.v[valid], analysis.column(f.key)[valid], rtol=1e-10, atol=1e-14):
            result.reasons[f.key] = "function values do not match verified raw algebra"
            continue
        if np.any(~valid & ~analysis.invalid[:, f.index]):
            result.reasons[f.key] = "nonfinite Jacobian for a valid function value"
            continue
        result.valid_rows[f.key] = valid
        gradient = np.where(valid[:, None, None], gradient, 0)
        factors = _Factors(gradient, operator, roots)
        systematic = np.einsum("nsc,nsck->nk", gradient, systematic_beams)
        systematic = np.column_stack([systematic, np.where(valid, jet.g[:, -1], 0)*noise.r18_se])
        systematic[~valid] = 0
        systematic.setflags(write=False)
        result.factors[f.key], result.systematic_factors[f.key] = factors, systematic
    record = {"model_id": MODEL_ID, "daly": "nonparalysable-renewal-long-window",
              "bandwidth": "ideal-boxcar:1/(2t)", "blank_floor": "max(Johnson,pre-ECE-total-scatter)",
              "ece_selection_calibration": calibration(),
              "unavailable_detectors": {d.collectors[c]: reason for c, reason in unavailable.items()},
              "source_hashes": d.hashes, "parameters": p.to_dict(), "noise_inputs": noise.to_dict(),
              "workbook_hash": run.raw.sha256, "method": d.method, "element": d.element,
              "collectors": list(d.collectors), "cycle_hash": array_hash(run.cycle),
              "block_hash": array_hash(run.block), "time_hash": array_hash(run.time),
              "integration_s": trace["integration_s"], "operators": trace["operators"],
              "retained": [{"start": g["start"], "stop": g["stop"], "keep": g["keep"].tolist()} for g in groups],
              "average_variance": average_var.tolist(), "raw_values_hash": array_hash(raw),
              "values_hash": array_hash(analysis.values), "oxide": analysis.oxide.provenance(),
              "functions": [{"key": f.key, "metadata": f.metadata} for f in analysis.functions]}
    result.input_json = canonical_json(record)
    result.input_hash = hashlib.sha256(result.input_json.encode()).hexdigest()
    if not result.available:
        result.reason = "; ".join(sorted(set(result.reasons.values()))) or "no verified functions"
    return result
