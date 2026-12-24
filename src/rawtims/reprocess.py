"""Re-derive intensity/functions, retaining workbook row and function identities.

The raw route corrects individual acquisitions. The workbook route is an
explicit cycle-level approximation for dead-time changes; unchanged numerical
inputs take an exact pass-through. No age calculation belongs in this engine.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np

from rawtims.model import Run
from rawtims.readers.common import invalid_mask
from rawtims.readers.ionvantage_raw import (U_DALY_METHODS, daly_block_geometry, decode_raw,
                                          is_pb202_method, raw_folder, selected_ief, workbook_path)
from rawtims.reduction_params import COLLECTORS, ReductionParameters, as_acquired

PB_INTENSITIES = {
    "Pb204+Hg204 S1 int": (0, "Multiplier"), "204 D": (0, "Multiplier"),
    "Tl205 S2 int": (1, "Multiplier"), "205 D": (1, "Multiplier"),
    "Pb206+At206 S3 int": (2, "Multiplier"), "206 D": (2, "Multiplier"),
    "Pb207 S4 int": (3, "Multiplier"), "207 D": (3, "Multiplier"),
    "Pb206+At206 S2 int": (1, "High1"), "Pb206+At206 S1 int": (0, "High2"),
    "Pb208 S4 int": (3, "High1"), "Pb208 S3 int": (2, "High2"),
}
U_INTENSITIES = {f"UOO{m} S1 int": (0, c) for m, c in ((265, "Low3"), (267, "Low2"), (270, "Axial"))}
U_INTENSITIES.update({str(m): (0, c) for m, c in ((265, "Low3"), (267, "Low2"), (270, "Axial"))})
U_DALY_INTENSITIES = {f"UOO{m} S{s+1} int": (s, "Multiplier") for s, m in enumerate((265, 267, 270))}
U_DALY_INTENSITIES.update({str(m): (s, "Multiplier") for s, m in enumerate((265, 267, 270))})
PB202_INTENSITIES = {
    "Hg202 S1 int": (0, "Multiplier"), "202 D": (0, "Multiplier"),
    "Pb204+Hg204 S2 int": (1, "Multiplier"), "204 D": (1, "Multiplier"),
    "Tl205 S3 int": (2, "Multiplier"), "205 D": (2, "Multiplier"),
    "Pb206+At206 S4 int": (3, "Multiplier"), "206 D": (3, "Multiplier"),
    "Pb207 S5 int": (4, "Multiplier"), "207 D": (4, "Multiplier"),
    # Magnet mass + (channel - Axial channel 3); the printed S label is not
    # an instruction to read that integration. Both S2 Faradays use magnet 204.
    "Tl205 S2 int": (1, "High1"), "Pb206+At206 S2 int": (1, "High2"),
    "Pb208 S4 int": (3, "High2"), "Pb208 S5 int": (4, "High1"),
}
PB202_RAW_RATIOS = {
    "Pb206+At206/Tl205 raw": ("206 D", "205 D"),
    "Pb207/Tl205 raw": ("207 D", "205 D"),
    "Pb204+Hg204/Tl205 raw": ("204 D", "205 D"),
    "Pb208/Tl205 raw": ("Pb208 S5 int", "205 D"),
    "Hg202/Tl205 raw": ("202 D", "205 D"),
    "Pb206+At206/Pb208 raw": ("206 D", "Pb208 S5 int"),
    "Pb206+At206/Pb204+Hg204 raw": ("206 D", "204 D"),
    "Pb206+At206/Pb207 raw": ("206 D", "207 D"),
}


def intensity_mapping(run):
    """Identify Daly by method AND function geometry, never by recorded tau."""
    from rawtims.readers import UnsupportedFile
    method = run.metadata.method or ""
    if method in U_DALY_METHODS:
        if run.element != "U" or not set(U_DALY_INTENSITIES) <= set(run.keys):
            raise UnsupportedFile(f"{method!r}: U Daly requires verified S1/S2/S3 intensity functions")
        return U_DALY_INTENSITIES
    if run.element == "U" and ("daly" in method.lower() or {"UOO267 S2 int", "UOO270 S3 int"} & set(run.keys)):
        raise UnsupportedFile(f"{method!r}: unverified U Daly method/sequence structure")
    if is_pb202_method(method):
        if run.element != "Pb" or not set(PB202_INTENSITIES) <= set(run.keys):
            raise UnsupportedFile(f"{method!r}: Pb 202-205 Daly requires verified five-sequence functions")
        return PB202_INTENSITIES
    return PB_INTENSITIES if run.element == "Pb" else U_INTENSITIES


def _pb202_geometry(run, decoded):
    """Resolve printed Faraday labels from mass geometry and acquired evidence.

    A Faraday at physical position p reads set_mass + p - 3 (Axial=3).
    Labels alone cannot choose between different sequences reading that mass.
    Require a unique compatible beam with median relative error within 1e-4.
    Every row is checked separately after resolving geometry.
    """
    from rawtims.readers import UnsupportedFile
    mapping, evidence = dict(PB202_INTENSITIES), {}
    terminal = _pb_half_step_terminal(run, decoded)
    for key, (_, collector) in PB202_INTENSITIES.items():
        if collector == "Multiplier":
            continue
        target = run.column(key)
        matches = []
        for s, set_mass in enumerate((202, 204, 205, 206, 207)):
            for position, name in enumerate(COLLECTORS, 1):
                if name not in decoded.collectors or set_mass + position - 3 != run.function(key).mass:
                    continue
                beam = decoded.intensities[:, s, decoded.collectors.index(name)]
                valid = np.isfinite(target) & np.isfinite(beam)
                missing = np.isfinite(target) & ~np.isfinite(beam)
                if terminal:
                    valid[-1] = missing[-1] = False
                if decoded.missing_terminal_row:
                    missing[-1] = False
                if valid.any() and not missing.any():
                    relative = np.abs(beam[valid]-target[valid])/np.maximum(np.abs(target[valid]), 1e-300)
                    error = float(np.median(relative))
                    if error <= 1e-4:
                        matches.append((s, name, error, float(relative.max())))
        if len(matches) != 1:
            reason = "disagrees with workbook by more than 0.0001" if not matches else "has ambiguous mass-compatible Faraday geometry"
            raise UnsupportedFile(f"{run.metadata.method!r}: acquired-setting {key} {reason}")
        s, name, error, maximum = matches[0]
        mapping[key] = (s, name)
        evidence[key] = {"sequence": s+1, "set_mass": (202, 204, 205, 206, 207)[s],
                         "collector": name, "max_relative_difference": maximum,
                         "median_relative_difference": error}
    return mapping, evidence


def _oxide_r18(run, params, function):
    families = {f.metadata["oxide_r18"] for f in run.functions if "oxide_r18" in f.metadata}
    changed = params.oxide_r18 != as_acquired(run).oxide_r18
    if changed and len(families) > 1:
        raise ValueError("oxide_r18 change is ambiguous with multiple stored r18 families; retain acquired settings")
    r18 = params.oxide_r18 if changed else function.metadata.get("oxide_r18", params.oxide_r18)
    if r18 is None:
        raise ValueError("U recalculation requires oxide_r18 for each stored family")
    return r18


def _alpha_constant(run):
    from rawtims.readers import UnsupportedFile
    key = "233/235 oxide R18 0.00206"
    if key not in run.keys or "Alpha" not in run.keys:
        raise UnsupportedFile("U Daly Alpha requires cached Alpha and 233/235 oxide R18 0.00206")
    with np.errstate(divide="ignore", invalid="ignore"):
        k = (2 * run.column("Alpha") + 1) / run.column(key)
    k = k[np.isfinite(k)]
    if not len(k) or np.ptp(k) > 1e-9:
        raise UnsupportedFile("U Daly Alpha vendor constant is not constant to 1e-9 across cached cycles")
    return float(np.median(k))


def _new_functions(run, values, params, mapping):
    """Only the two explicitly validated method families enter this algebra."""
    from rawtims.readers import UnsupportedFile
    pb = mapping is PB202_INTENSITIES
    supported = set(mapping)
    if pb:
        pairs = ((206, 204), (206, 207), (206, 205), (207, 205), (204, 205), (202, 205))
        supported |= {f"{m}/{n} D" for m, n in pairs} | set(PB202_RAW_RATIOS)
        supported |= {"Faraday-Daly gain", "208/205 D", "208 F H2", "206/208 F H2"}
    else:
        supported |= {"265/267", "270/265", "270/267", "Alpha", "233/235 FC", "238/235 FC", "238/233 FC"}
        for f in run.functions:
            if f.metadata.get("oxide_corrected") and (f.numerator_mass, f.denominator_mass) in ((238, 235), (233, 235), (238, 233)):
                supported.add(f.key)
    if set(run.keys) - supported:
        raise UnsupportedFile(f"{run.metadata.method!r}: unverified function formulas {sorted(set(run.keys)-supported)}")
    out = {key: values[:, i] for i, key in enumerate(run.keys)}
    def put(key, value):
        if key in out:
            out[key][:] = value
    if pb:
        gain = out["Pb206+At206 S2 int"] / out["206 D"]
        put("Faraday-Daly gain", gain)
        for m, n in pairs:
            put(f"{m}/{n} D", out[f"{m} D"] / out[f"{n} D"])
        put("208/205 D", out["Pb208 S4 int"] / (gain * out["205 D"]))
        put("208 F H2", out["Pb208 S4 int"])
        put("206/208 F H2", out["Pb206+At206 S2 int"] / out["Pb208 S4 int"])
        for key, (num, den) in PB202_RAW_RATIOS.items():
            put(key, out[num] / out[den])
    else:
        x, y, z = (out[str(m)] for m in (265, 267, 270))
        put("265/267", x/y)
        put("270/265", z/x)
        put("270/267", z/y)
        for f in run.functions:
            if f.metadata.get("oxide_corrected"):
                pair = (f.numerator_mass, f.denominator_mass)
                if pair == (238, 233):
                    put(f.key, z/x)
                else:
                    den = y - 2 * _oxide_r18(run, params, f) * x
                    put(f.key, (z if pair == (238, 235) else x) / den)
        if {"Alpha", "233/235 FC", "238/235 FC", "238/233 FC"} & set(out):
            k = _alpha_constant(run)
            # FC uses the acquired 0.00206 family, or its explicitly changed r18.
            f = run.function("233/235 oxide R18 0.00206")
            r = x / (y - 2 * _oxide_r18(run, params, f) * x)
            alpha = 0.5 * (k*r - 1)
            put("Alpha", alpha)
            put("233/235 FC", r*(1+2*alpha))
            put("238/235 FC", z/(y-2*_oxide_r18(run, params, f)*x)*(1+3*alpha))
            put("238/233 FC", z/x*(1+5*alpha))


def change_dead_time(corrected, delta_ns):
    """Algebraic cycle approximation N1=N0/(1-N0*(tau1-tau0))."""
    a = np.asarray(corrected, dtype=float)
    factor = 1 - a * delta_ns * 1e-9
    if np.any(factor <= 0):
        raise ValueError("Daly dead-time change saturates a cycle (1 - cps*delta_tau <= 0)")
    return a / factor


def _functions(run, values, params):
    """Verified method algebra; no evaluation of workbook/vendor formula text."""
    mapping = intensity_mapping(run)
    if mapping is U_DALY_INTENSITIES or mapping is PB202_INTENSITIES:
        return _new_functions(run, values, params, mapping)
    supported = (set(PB_INTENSITIES) | {"Faraday-Daly Gain", "206/204 D", "206/207 D", "206/205 D", "207/205 D", "204/205 D", "208/205 D", "206/208 F H1", "206/208 F H2", "206/208 F average", "208 F (H1)"}
                 if run.element == "Pb" else set(U_INTENSITIES) | {"265/267", "270/265", "270/267"} | {f.key for f in run.functions if f.metadata.get("oxide_corrected")})
    if set(run.keys) - supported:
        from rawtims.readers import UnsupportedFile
        raise UnsupportedFile(f"{run.metadata.method!r}: unverified function formulas {sorted(set(run.keys) - supported)}")
    out = {key: values[:, i] for i, key in enumerate(run.keys)}
    def put(k, v):
        if k in out:
            out[k][:] = v
    if run.element == "Pb":
        required = set(PB_INTENSITIES)
        if not required <= set(out):
            raise ValueError(f"Pb recalculation needs verified four-sequence functions; missing {sorted(required-set(out))}")
        d = {m: out[f"{m} D"] for m in (204, 205, 206, 207)}
        gain = out["Pb206+At206 S2 int"] / d[206]
        put("Faraday-Daly Gain", gain)
        for m, n in ((206, 204), (206, 207), (206, 205), (207, 205), (204, 205)):
            put(f"{m}/{n} D", d[m] / d[n])
        put("208/205 D", out["Pb208 S4 int"] / (gain*d[205]))
        h1 = out["Pb206+At206 S2 int"] / out["Pb208 S4 int"]
        h2 = out["Pb206+At206 S1 int"] / out["Pb208 S3 int"]
        put("206/208 F H1", h1)
        put("206/208 F H2", h2)
        put("206/208 F average", np.sqrt(h1*h2))
        put("208 F (H1)", out["Pb208 S4 int"])
    elif run.element == "U":
        if not {"265", "267", "270"} <= set(out):
            raise ValueError("U recalculation requires the 265, 267 and 270 intensity columns")
        x, y, z = (out[str(m)] for m in (265, 267, 270))
        put("265/267", x / y)
        put("270/265", z / x)
        put("270/267", z if run.metadata.extra.get("270/267_intensity_alias") else z / y)
        if params.oxide_r18 is None:
            raise ValueError("U recalculation requires oxide_r18")
        denom = y - 2 * params.oxide_r18 * x
        for f in run.functions:
            if f.metadata.get("oxide_corrected"):
                pair = (f.numerator_mass, f.denominator_mass)
                put(f.key, {(238, 235): z / denom, (233, 235): x / denom, (238, 233): z / x}[pair])


def _install_intensities(run, values, decoded, mapping):
    for key, (seq, collector) in mapping.items():
        if key in run.keys:
            values[:, run.function(key).index] = decoded.intensities[:, seq, decoded.collectors.index(collector)]


def _u_terminal_copy(run):
    if run.metadata.method not in U_DALY_METHODS or run.n_cycles < 2 or run.time[-1] != run.time[-2]:
        return False
    # A copied workbook row may have been recomputed using another baseline.
    return all(np.isfinite(run.column(str(m))[-2:]).all() and
               np.isclose(*run.column(str(m))[-2:], rtol=1e-4 if m == 270 else 1e-6, atol=1e-6)
               for m in (265, 267, 270))


def _pb_half_step_terminal(run, decoded):
    """Recognize one cached half-step row when raw ends on a full Pb cycle."""
    from rawtims.readers.ionvantage_raw import PB_METHOD
    if ((run.metadata.method != PB_METHOD and not is_pb202_method(run.metadata.method)) or
            run.n_cycles < 3 or len(decoded.time) != run.n_cycles or
            decoded.incomplete_terminal or decoded.missing_terminal_row or
            not np.array_equal(decoded.block, run.block) or
            not np.all(run.block[-3:] == run.block[-1])):
        return False
    step = run.time[-2] - run.time[-3]
    # Subtracting long elapsed times can put an exact 5 ms rounding edge a
    # fraction of a nanosecond beyond the boundary (35.47 / 17.73 seconds).
    tolerance = .005 + 1e-9
    return (step > .01 and
            abs(run.time[-1] - run.time[-2] - step/2) <= tolerance and
            abs(decoded.time[-1] - decoded.time[-2] - step) <= tolerance and
            np.allclose(decoded.time[:-1], run.time[:-1], rtol=0, atol=.005))


def _align_raw(run, decoded):
    """Preserve workbook keys for exactly one evidenced stopped-run tail."""
    from rawtims.readers import UnsupportedFile
    geometry = daly_block_geometry(run.metadata.method)
    if geometry:
        if decoded.method != run.metadata.method:
            raise UnsupportedFile("acquisition method and workbook method disagree")
        if (run.metadata.cycles_per_block != geometry.exported_rows or
                not np.array_equal(run.block, (run.cycle-1)//geometry.exported_rows+1)):
            raise UnsupportedFile(f"{decoded.method!r}: raw/workbook block correspondence differs; saved masks cannot safely apply")
    n = len(decoded.time)
    if n == run.n_cycles - 1 and decoded.incomplete_terminal:
        if not np.array_equal(decoded.block, run.block[:-1]) or decoded.last_baseline is None:
            raise UnsupportedFile(f"{decoded.method!r}: raw/workbook cycle correspondence differs; saved masks cannot safely apply")
        trace = decoded.noise_trace
        if trace is not None:
            trace = {**trace, "operators": [*trace["operators"], [[] for _ in range(decoded.intensities.shape[1])]]}
        decoded = replace(decoded,
            intensities=np.concatenate((decoded.intensities, np.full((1, *decoded.intensities.shape[1:]), np.nan))),
            baselines=np.vstack((decoded.baselines, decoded.last_baseline)),
            block=run.block.copy(), time=np.r_[decoded.time, run.time[-1]], noise_trace=trace,
            missing_terminal_row=True)
    elif n != run.n_cycles or not np.array_equal(decoded.block, run.block):
        raise UnsupportedFile(f"{decoded.method!r}: raw/workbook cycle correspondence differs; saved masks cannot safely apply")
    elif n and decoded.incomplete_terminal and np.isnan(decoded.intensities[-1]).all():
        decoded = replace(decoded, time=np.r_[decoded.time[:-1], run.time[-1]], missing_terminal_row=True)
    if not decoded.missing_terminal_row and _u_terminal_copy(run):
        decoded = replace(decoded, duplicate_terminal_row=True)
    if decoded.missing_terminal_row or decoded.duplicate_terminal_row:
        # Allow five milliseconds for Pb common-time rounding. Checking
        # the prefix times also catches a missing middle row with constant beams.
        if not np.allclose(decoded.time[:-1], run.time[:-1], rtol=0, atol=5e-3):
            raise UnsupportedFile(f"{decoded.method!r}: raw/workbook cycle correspondence differs before the terminal row")
    return decoded


# Largest vendor-versus-decoded 15-scan baseline difference seen is 0.36 counts/s.
U_BASELINE_OFFSET_CPS = .4


def _u_baseline_warning(run, candidate, finite):
    """Describe observed small constant beam offsets without changing rejection."""
    affected = np.zeros(run.n_cycles, dtype=bool)
    largest = 0.
    for block in np.unique(run.block):
        for mass in (265, 267, 270):
            col = run.function(str(mass)).index
            rows = (run.block == block) & finite[:, col]
            offsets = candidate[rows, col] - run.values[rows, col]
            if not len(offsets):
                continue
            offset = float(np.median(offsets))
            if 1e-8 < abs(offset) < U_BASELINE_OFFSET_CPS and np.allclose(offsets, offset, rtol=0, atol=1e-6):
                affected |= rows
                largest = max(largest, float(np.max(np.abs(offsets))))
    if affected.any():
        return (f"U Daly: {int(affected.sum())} cycles have small block-constant baseline offsets; "
                f"largest offset {largest:.6g} counts/s. A 15-scan baseline can reject one scan "
                "(6.7%) before the 5% limit stops further rejection; vendor baseline selection may differ. Retained raw values")
    return None


def _pb_baseline_se(decoded, block, collector):
    """SE of the mean of two baseline means, using all decoded scans in cps."""
    trace = decoded.noise_trace
    if (not trace or not {"baseline_groups", "averages", "corrected"} <= trace.keys() or
            not 1 <= block <= len(trace["baseline_groups"])):
        return None
    groups = trace["baseline_groups"][int(block)-1]
    if len(groups) != 2:
        return None
    variance = 0.
    for index in groups:
        group = trace["averages"][index]
        scans = trace["corrected"][group["start"]:group["stop"], decoded.collectors.index(collector)]
        if len(scans) != 30 or not np.isfinite(scans).all():
            return None
        variance += float(np.var(scans, ddof=1)/len(scans))
    return .5*np.sqrt(variance)


def _verify_pb202_beams(run, decoded, acquired, mapping, candidate, finite, relative):
    """Judge beams first; larger ratio differences must follow those beams."""
    from rawtims.readers import UnsupportedFile
    warnings = []
    offsets_by_collector = {}
    beam_columns = set()
    for key, (_, collector) in mapping.items():
        col = run.function(key).index
        beam_columns.add(col)
        delta = candidate[:, col] - run.values[:, col]
        failed = finite[:, col] & (relative[:, col] > 1e-4)
        if collector == "Multiplier":
            failed &= np.abs(delta) > .4
        else:
            columns = [run.function(name).index for name, (_, c) in mapping.items() if c == collector]
            for block in np.unique(run.block[failed]):
                rows = (run.block == block) & finite[:, col]
                # One baseline belongs to the collector, so its offset must
                # agree across all mapped sequences as well as across cycles.
                block_rows = run.block == block
                block_finite = finite[block_rows][:, columns]
                offsets = (candidate[block_rows][:, columns]-run.values[block_rows][:, columns])[block_finite]
                se = _pb_baseline_se(decoded, block, collector) if acquired.apply_baselines else None
                largest = float(np.max(np.abs(offsets)))
                if se is not None and np.ptp(offsets) <= 1. and largest <= 3*se:
                    failed[rows] = False
                    affected, previous = offsets_by_collector.get(collector, (np.zeros(run.n_cycles, bool), 0.))
                    offsets_by_collector[collector] = (affected | rows, max(previous, largest))
        if failed.any():
            raise UnsupportedFile(f"{decoded.method!r}: acquired-setting {key} disagrees with workbook; "
                                  "exceeds beam tolerance or block baseline offset limit")
    # Retain the old direct comparison where it passes. For larger differences,
    # independently rebuild the cached ratios from the cached beams so an
    # unrelated workbook formula discrepancy cannot hide behind an allowed beam.
    rebuilt = run.values.copy()
    _functions(run, rebuilt, acquired)
    for col in range(run.values.shape[1]):
        if col in beam_columns:
            continue
        failed = finite[:, col] & (relative[:, col] > 1e-4)
        consistent = (np.isfinite(rebuilt[:, col]) &
                      (np.abs(rebuilt[:, col]-run.values[:, col]) <= 1e-4*np.maximum(np.abs(run.values[:, col]), 1e-300)))
        if np.any(failed & ~consistent):
            raise UnsupportedFile(f"{decoded.method!r}: acquired-setting functions disagree with workbook by more than 0.0001")
    for collector, (rows, largest) in offsets_by_collector.items():
        warnings.append(f"Pb 202-205: {int(rows.sum())} cycles have block-constant {collector} baseline offsets "
                        f"within 3 SE of their block's measured baseline; largest offset {largest:.6g} counts/s. Retained raw values")
    return warnings


def _verify_raw(run, decoded, acquired, mapping):
    """Compare at acquisition settings, before applying any requested edits."""
    from rawtims.readers import UnsupportedFile
    if len(decoded.time) != run.n_cycles or not np.array_equal(decoded.block, run.block):
        raise UnsupportedFile(f"{decoded.method!r}: raw/workbook cycle correspondence differs; saved masks cannot safely apply")
    candidate = run.values.copy()
    _install_intensities(run, candidate, decoded, mapping)
    _functions(run, candidate, acquired)
    finite = np.isfinite(run.values) & np.isfinite(candidate)
    missing = np.isfinite(run.values) & ~np.isfinite(candidate)
    relative = np.abs(candidate-run.values) / np.maximum(np.abs(run.values), 1e-300)
    pb202 = is_pb202_method(run.metadata.method)
    if decoded.missing_terminal_row:
        missing[-1] = False
    half_step = _pb_half_step_terminal(run, decoded)
    if half_step and not pb202:
        # Pb205 recognition affects reporting only. A second odd row cancels
        # recognition without changing this method's existing acceptance.
        half_step = finite[:-1].any() and not missing[:-1].any() and not np.any(relative[:-1][finite[:-1]] > 1e-5)
    if (pb202 and not decoded.missing_terminal_row and
            not np.allclose(decoded.time, run.time, rtol=0, atol=.005) and not half_step):
        raise UnsupportedFile(f"{decoded.method!r}: raw/workbook cycle time correspondence differs")
    if decoded.duplicate_terminal_row or half_step:
        finite[-1] = False
    if half_step and pb202:
        missing[-1] = False
    if missing.any():
        raise UnsupportedFile(f"{decoded.method!r}: nonfinite raw result for a cached workbook value")
    differences = relative[finite]
    if not len(differences):
        raise UnsupportedFile(f"{decoded.method!r}: no finite workbook values to verify")
    stats = {"max_relative_difference": float(differences.max()),
             "median_relative_difference": float(np.median(differences)),
             "compared_values": int(len(differences))}
    warnings = [f"raw acquired-setting workbook comparison: max relative difference {stats['max_relative_difference']:.6g}, median {stats['median_relative_difference']:.6g}"]
    if decoded.missing_terminal_row or decoded.duplicate_terminal_row:
        # A stopped tail is accepted only after the other rows agree. Allow
        # the small U baseline offsets, and Pb's verified geometry tolerance.
        tolerance = 1e-4 if run.metadata.method in U_DALY_METHODS or is_pb202_method(run.metadata.method) else 1e-5
        failed = finite & (relative > tolerance)
        if mapping is U_DALY_INTENSITIES:
            # A baseline offset of a fraction of a count/s is a large relative
            # difference once the beam has died, so judge the beams (every
            # function follows from them) by relative OR absolute agreement.
            columns = [run.function(key).index for key in mapping if key in run.keys]
            failed = failed[:, columns] & (np.abs(candidate-run.values)[:, columns] > U_BASELINE_OFFSET_CPS)
        if not pb202 and np.any(failed):
            raise UnsupportedFile(f"{decoded.method!r}: terminal row; complete cycles fail workbook verification at {tolerance:g}")
        if decoded.missing_terminal_row:
            warnings.append("stopped acquisition: the last workbook row has no complete raw cycle; retained one invalid/missing terminal raw row with workbook block and time")
        else:
            warnings.append("known duplicate terminal U Daly workbook row; retained the real final raw cycle and excluded the workbook copy from comparison")
    if half_step:
        warnings.append("the last Pb workbook row is at a half-step time; retained the real final raw cycle one full step later "
                        "and excluded the workbook row from comparison" + (" and Faraday geometry matching" if pb202 else ""))
    if pb202:
        warnings.extend(_verify_pb202_beams(run, decoded, acquired, mapping, candidate, finite, relative))
    elif mapping is U_DALY_INTENSITIES:
        offset_warning = _u_baseline_warning(run, candidate, finite)
        if offset_warning:
            warnings.append(offset_warning)
        count = int(np.any(finite & (relative > 1e-5), axis=1).sum())
        if count:
            warnings.append(f"U Daly: {count} cycles differ from workbook by more than 1e-5; retained raw values. Five-scan two-sample-SD rejection cannot remove an outlier; 15-scan baseline selection may differ")
    elif decoded.incomplete_terminal and np.any(differences > 1e-5):
        raise UnsupportedFile(f"{decoded.method!r}: incomplete terminal integration; complete cycles fail workbook verification at 1e-5")
    return stats, warnings


def reprocess(source, params: ReductionParameters, *, noise_inputs=None) -> Run:
    """Reprocess a workbook/Run/.raw folder, never modifying the source Run.

    A Run argument supplies identity only: recomputation starts from the original
    workbook rather than compounding earlier parameter changes.
    Unsupported raw methods raise UnsupportedFile. Call reprocess_with_fallback
    for an explicit, warning-bearing fallback to the workbook approximation.
    """
    from rawtims.readers import open_run
    if not isinstance(params, ReductionParameters):
        raise TypeError("params must be ReductionParameters")
    path = Path(source.raw.path) if isinstance(source, Run) else Path(source)
    run = open_run(workbook_path(path) if path.is_dir() else path)
    if isinstance(source, Run):
        if run.raw.sha256 != source.raw.sha256:
            raise ValueError("source workbook changed (SHA-256); reopen it as a new run")
        run.run_id = source.run_id
    acquired = as_acquired(run)
    values = run.values.copy()
    provenance = {"reduction_parameters_sha256": params.sha256, "reduction_route": params.route,
                  "acquired_daly_dead_time_ns": acquired.daly_dead_time_ns,
                  "daly_dead_time_ns": params.daly_dead_time_ns}
    if noise_inputs is None and isinstance(source, Run):
        noise_inputs = source.provenance.get("expected_sigma_inputs")
    if noise_inputs is not None:
        from rawtims.expected_sigma import NoiseInputs
        noise_inputs = noise_inputs if isinstance(noise_inputs, NoiseInputs) else NoiseInputs(**noise_inputs)
        provenance["expected_sigma_inputs"] = noise_inputs.to_dict()
    decoded = None
    warnings = list(run.warnings)
    folder = raw_folder(path)
    if params.route == "raw":
        from rawtims.readers import UnsupportedFile
        if folder is None:
            raise UnsupportedFile(f"{run.metadata.method!r}: no accompanying .raw acquisition folder")
        if not run.n_cycles:
            raise UnsupportedFile("the workbook has no cycle rows")
        if len(list(folder.glob("*.ief"))) == 2 and selected_ief(folder).stem != run.metadata.method:
            raise UnsupportedFile("acquisition method and workbook method disagree")
        decoded = _align_raw(run, decode_raw(folder, params, capture_noise=True, allow_partial_pb=True))
        intensities = intensity_mapping(run)
        if (intensities is U_DALY_INTENSITIES) != (decoded.method in U_DALY_METHODS) or (intensities is PB202_INTENSITIES) != is_pb202_method(decoded.method):
            from rawtims.readers import UnsupportedFile
            raise UnsupportedFile("acquisition method and workbook sequence family disagree")
        check = decoded if replace(params, route="workbook") == acquired else _align_raw(run, decode_raw(folder, replace(acquired, route="raw"), capture_noise=is_pb202_method(run.metadata.method), allow_partial_pb=True))
        if intensities is PB202_INTENSITIES:
            intensities, geometry = _pb202_geometry(run, check)
            provenance["faraday_geometry"] = geometry
        stats, checks = _verify_raw(run, check, acquired, intensities)
        provenance["workbook_comparison"] = stats
        warnings.extend(checks)
        _install_intensities(run, values, decoded, intensities)
        warnings.extend(decoded.warnings)
        run.time = decoded.time
        provenance["raw_inputs"] = decoded.hashes
        provenance["raw_method"] = decoded.method
        provenance["raw_folder"] = str(folder.resolve())
        if run.element == "U" and intensities is U_INTENSITIES and run.warnings:
            warnings.append("raw U terminal acquisition differs from cached workbook row; no row was added or removed")
        _functions(run, values, params)
        if decoded.missing_terminal_row:
            values[-1] = np.nan
    elif (replace(params, route="workbook") == acquired or
          (run.element == "U" and intensity_mapping(run) is U_INTENSITIES and
           replace(params, route="workbook", daly_dead_time_ns=acquired.daly_dead_time_ns) == acquired)):
        # Do not even divide/multiply by one: repr and every numeric bit survive.
        provenance["identity"] = "as-acquired workbook values; no recomputation"
    else:
        # Only operations recoverable from cached cycle intensities are allowed.
        for name in ("beam_interpolation", "integration_rejection", "apply_baselines", "apply_faraday_gains", "correct_dead_time",
                     "adc_zero", "adc_volts_per_code", "electron_charge_c", "faraday_resistors_ohm", "multiplier_gain"):
            if getattr(params, name) != getattr(acquired, name):
                raise ValueError(f"changing {name} requires route raw")
        if params.baseline.mode == "measured":
            raise ValueError("measured baselines require route raw")
        if set(params.faraday_gains) != set(acquired.faraday_gains):
            raise ValueError("faraday_gains must retain the acquired collector keys")
        intensities = intensity_mapping(run)
        if (intensities is PB202_INTENSITIES and
                ((params.apply_faraday_gains and params.faraday_gains != acquired.faraday_gains) or
                 set(params.baseline.offsets) & set(COLLECTORS))):
            if folder is None:
                raise ValueError("five-sequence Pb Faraday edits require raw data to verify collector geometry")
            check = _align_raw(run, decode_raw(folder, replace(acquired, route="raw"), allow_partial_pb=True))
            intensities, geometry = _pb202_geometry(run, check)
            provenance.update(faraday_geometry=geometry, raw_inputs=check.hashes, raw_folder=str(folder.resolve()))
        baseline = None
        if params.daly_dead_time_ns != acquired.daly_dead_time_ns and any(c == "Multiplier" for _, c in intensities.values()):
            if params.daly_dead_time_ns is None or acquired.daly_dead_time_ns is None:
                raise ValueError("workbook dead-time change requires acquired and requested dead times")
            if (run.metadata.method in U_DALY_METHODS or is_pb202_method(run.metadata.method)) and (acquired.multiplier_gain != 1 or not acquired.correct_dead_time):
                raise ValueError("workbook Daly dead-time changes require unit acquired multiplier gain and acquired dead-time correction; use route raw")
            warnings.append("cycle-level dead-time approximation; individual acquisitions are unavailable in this route")
            provenance["approximation"] = "cycle-level dead-time approximation"
            if folder is not None:
                from rawtims.readers import UnsupportedFile
                try:
                    decoded = _align_raw(run, decode_raw(folder, replace(acquired, route="raw"), allow_partial_pb=True))
                except (UnsupportedFile, OSError) as error:
                    warnings.append(f"measured baseline unavailable: {error}")
                else:
                    baseline = decoded.baselines[:, decoded.collectors.index("Multiplier")]
                    provenance.update(raw_inputs=decoded.hashes, raw_folder=str(folder.resolve()))
            if baseline is None:
                warnings.append("full baseline history unavailable; dead-time approximation uses zero baseline")
        for key, (_seq, collector) in intensities.items():
            if key not in run.keys:
                continue
            col = run.function(key).index
            if collector == "Multiplier":
                if params.daly_dead_time_ns != acquired.daly_dead_time_ns:
                    b = 0 if baseline is None else baseline
                    values[:, col] = change_dead_time(values[:, col] + b, params.daly_dead_time_ns - acquired.daly_dead_time_ns) - b
            elif params.apply_faraday_gains and params.faraday_gains != acquired.faraday_gains:
                if collector not in params.faraday_gains:
                    raise ValueError(f"gain rescaling requires an acquired and requested gain for {collector}")
                values[:, col] *= params.faraday_gains[collector] / acquired.faraday_gains[collector]
            values[:, col] -= params.baseline.offsets.get(collector, 0)
        _functions(run, values, params)
    if run.element == "U" and "identity" not in provenance:
        provenance["oxide_recomputed"] = True
    # Names/keys stay stable for masks; metadata records the *actual* oxide r18.
    functions = tuple(replace(f, metadata={**f.metadata, "oxide_r18":
                      _oxide_r18(run, params, f) if run.metadata.method in U_DALY_METHODS else params.oxide_r18})
                      if f.metadata.get("oxide_corrected") and
                      ("oxide_r18" in f.metadata if run.metadata.method in U_DALY_METHODS else params.oxide_r18 is not None)
                      else f for f in run.functions)
    return replace(run, functions=functions, values=values, invalid=invalid_mask(values, functions),
                   reduction_parameters=params, warnings=tuple(warnings), provenance=provenance,
                   decoded_acquisition=decoded)


def reprocess_with_fallback(source, params):
    """Explicit unknown-method fallback, preserving the actual route and warning."""
    from rawtims.readers import UnsupportedFile
    try:
        return reprocess(source, params)
    except UnsupportedFile as error:
        if params.route != "raw":
            raise
        run = reprocess(source, replace(params, route="workbook"))
        run.warnings += (f"raw route unavailable: {error}; used workbook route",)
        return run
