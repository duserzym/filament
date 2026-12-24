"""Method-specific IonVantage acquisition decoder. Files are always read-only.

This is a verified subset of the vendor format, not a generic MassLynx reader.
All allocations are linear in scan count; memmaps bound acquisition IO, and
aggregation works a sequence at a time. Unknown structures fail explicitly.
"""
from __future__ import annotations

import configparser
import hashlib
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np

from rawtims.reduction_params import ReductionParameters

PB_METHOD = "Pb 205 Daly 150 ratios wo 208"
PB202_METHOD = "Pb 202-205 Daly 160 ratios wo 208"
PB202_VARIABLE_METHOD = "Pb 202-205 Daly variable ratios wo 208"


class BlockGeometry(NamedTuple):
    cycles: int
    exported_rows: int

    @property
    def dropped_cycles(self):
        return self.cycles - self.exported_rows


DALY_BLOCK_GEOMETRY = {
    PB202_METHOD: BlockGeometry(19, 17),
    PB202_VARIABLE_METHOD: BlockGeometry(21, 19),
    "U oxide 270-265_Daly_250 ratios": BlockGeometry(18, 15),
    "U oxide 270-265_Daly_225 ratios": BlockGeometry(18, 15),
    "U oxide 270-265_Daly_150 ratios": BlockGeometry(18, 15),
    "U oxide 270-265_Daly_300 ratios": BlockGeometry(18, 15),
}
U_DALY_METHODS = tuple(m for m in DALY_BLOCK_GEOMETRY if m.startswith("U "))


def daly_block_geometry(method):
    # Preserve the previously supported numeric-count Pb family.
    if re.fullmatch(r"Pb 202-205 Daly \d+ ratios wo 208", method or ""):
        method = PB202_METHOD
    return DALY_BLOCK_GEOMETRY.get(method)


def is_pb202_method(method):
    return method == PB202_VARIABLE_METHOD or re.fullmatch(r"Pb 202-205 Daly \d+ ratios wo 208", method or "") is not None


def selected_ief(folder):
    """Resolve operator method changes only from acquisition metadata."""
    paths = sorted(folder.glob("*.ief"))
    if len(paths) == 1:
        return paths[0]
    if len(paths) != 2:
        raise _unsupported(folder.name, "missing or ambiguous .ief; acquisition metadata must name one of exactly two methods")
    stems = set()
    extern = folder / "_extern.inf"
    if extern.is_file():
        lines = extern.read_text(errors="replace").splitlines()
        if lines:
            match = re.search(r"Parameters for (.+)\.EXP", lines[0], re.I)
            if match:
                stems.add(re.split(r"[\\/]", match[1])[-1].strip('" '))
    current = folder / "MLCURTXT.TXT"
    if current.is_file():
        for line in current.read_text(errors="replace").splitlines():
            match = re.match(r"\s*MS File\s*=\s*(.+?)\s*$", line, re.I)
            if match:
                name = re.split(r"[\\/]", match[1])[-1].strip('" ')
                stems.add(re.sub(r"\.(exp|ief)$", "", name, flags=re.I))
    matches = [p for p in paths if p.stem.casefold() in {s.casefold() for s in stems}]
    if len({s.casefold() for s in stems}) == 1 and len(matches) == 1:
        return matches[0]
    raise _unsupported(folder.name, "missing or ambiguous .ief; acquisition metadata must name one method")


# Empirical bounds from KD33 z1/z2; Pb common-time rounding remains <1 ms.
# U excludes the workbook's duplicated terminal row; raw uses the actual scan.
PB_WORKBOOK_RTOL = 3e-6
U_WORKBOOK_RTOL = 1e-10
ADC_SCAN_BYTES = 256
MAX_SCANS = 10_000_000


def _unsupported(method, reason):
    from rawtims.readers import UnsupportedFile
    return UnsupportedFile(f"IonVantage method {method!r}: {reason}")


def raw_folder(path: Path) -> Path | None:
    if path.is_dir():
        return path
    base = re.sub(r"-\d+$", "", path.stem)
    candidate = path.with_name(base + ".raw")
    if candidate.is_dir():
        return candidate
    if path.parent.suffix.lower() == ".raw":
        return path.parent
    return None


def workbook_path(folder: Path) -> Path:
    paths = sorted(folder.glob("*.xls"))
    if len(paths) != 1:
        raise _unsupported(folder.name, "expected one accompanying .xls workbook for stable cycle keys")
    return paths[0]


def _ini(path):
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.optionxform = str
    config.read_string("\n".join(line for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if not line.lstrip().startswith("=")))
    return {s: dict(config[s]) for s in config.sections()}


def acquisition_config(folder):
    if folder is None:
        return {}, {}
    params = folder / "_AcqParams.000"
    ipfs = sorted(folder.glob("*.ipf"))
    return (_ini(params) if params.is_file() else {}, _ini(ipfs[0]) if len(ipfs) == 1 else {})


def input_hashes(folder):
    """Hashes of numerical source files, relative to the acquisition folder."""
    result = {}
    paths = sorted(folder.iterdir())
    # Metadata participates numerically only when it selects between two IEFs.
    # Preserve existing single-method session hashes.
    iefs = [p for p in paths if p.suffix == ".ief"]
    selectors = {"_extern.inf", "MLCURTXT.TXT"} if len(iefs) == 2 else set()
    for p in paths:
        if p.name in {"_FUNC001.DAT", "_FUNC001.IDX", "_FUNC001.STS", "_AcqParams.000"} | selectors or p.suffix.lower() in (".exp", ".ief", ".ipf"):
            digest = hashlib.sha256()
            with p.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            result[p.name] = digest.hexdigest()
    return result


def rejection_mean(values, sigma=2.0, max_percent=5.0, *, return_keep=False):
    """Reject all >sigma sample-SD outliers per pass, while prior loss <max%.

    The limit stops the next pass; it does not cap the current pass. Thus one
    rejected scan out of 15 (6.7%) is possible with a 5% limit. Keep this legacy
    behavior for every method. Five scans cannot reject at two sample SDs.
    """
    a = np.asarray(values, dtype=np.float64)
    if a.ndim == 1:
        a = a[:, None]
    keep = np.ones(a.shape, dtype=bool)
    active = np.full(a.shape[1], max_percent > 0, dtype=bool)
    while active.any():
        count = keep.sum(axis=0)
        mean = np.sum(a, axis=0, where=keep) / count
        delta = a - mean
        sd = np.sqrt(np.sum(delta * delta, axis=0, where=keep) / np.maximum(count - 1, 1))
        candidate = keep & (np.abs(delta) <= sigma * sd)
        changed = np.any(candidate != keep, axis=0) & active
        if np.any(active & ~candidate.any(axis=0)):
            raise ValueError("integration rejection would reject every acquisition in a collector")
        keep[:, changed] = candidate[:, changed]
        active = changed & ((len(a) - keep.sum(axis=0)) / len(a) < max_percent / 100)
    mean = np.sum(a, axis=0, where=keep) / keep.sum(axis=0)
    return (mean, keep) if return_keep else mean


def dead_time(values, tau_ns):
    a = np.asarray(values, dtype=np.float64)
    factor = 1 - a * tau_ns * 1e-9
    if np.any(factor <= 0):
        raise ValueError("Daly dead time saturates an acquisition (1 - cps*tau <= 0)")
    return a / factor


@dataclass
class DecodedAcquisition:
    method: str
    element: str
    # n_rows × n_sequences × n_collectors, baseline-subtracted output units.
    intensities: np.ndarray
    baselines: np.ndarray
    collectors: tuple[str, ...]
    time: np.ndarray
    block: np.ndarray
    hashes: dict[str, str]
    warnings: tuple[str, ...] = ()
    noise_trace: dict | None = None
    incomplete_terminal: bool = False
    last_baseline: np.ndarray | None = None
    missing_terminal_row: bool = False
    duplicate_terminal_row: bool = False


def _method_blocks(masses, baselines, sequences):
    """Exactly (two baselines, one or more whole sequence repeats)+."""
    pos = 0
    while pos < len(masses):
        if masses[pos:pos+2] != list(baselines):
            return False
        pos += 2
        repeats = 0
        while masses[pos:pos+len(sequences)] == list(sequences):
            pos += len(sequences)
            repeats += 1
        if not repeats:
            return False
    return pos > 0


def decode_raw(folder, params: ReductionParameters, *, capture_noise=False, allow_partial_pb=False) -> DecodedAcquisition:
    folder = Path(folder)
    ief = selected_ief(folder)
    method = ief.stem
    text = ief.read_text(errors="replace")
    if method in U_DALY_METHODS or is_pb202_method(method):
        # Do not silently omit malformed commands or parse a numeric prefix
        # (e.g. 270oops) as a supported mass in the new strict grammar.
        try:
            commands = [line.split(",") for line in text.splitlines() if line.startswith("SET_MAGNET")]
            if any(parts[0] != "SET_MAGNET" for parts in commands):
                raise ValueError("invalid magnet command")
            masses = [float(parts[1]) for parts in commands]
        except (ValueError, IndexError) as error:
            raise _unsupported(method, "malformed method/peak-hop structure") from error
    else:
        masses = [float(v) for v in re.findall(r"^SET_MAGNET,([\d.]+)", text, re.MULTILINE)]
    if method == PB_METHOD and masses[:6] == [203.5, 204.5, 204, 205, 206, 207]:
        element, baseline_masses, sequences, counts = "Pb", (203.5, 204.5), (204, 205, 206, 207), (10, 5, 5, 5)
    elif is_pb202_method(method) and _method_blocks(masses, (203.5, 204.5), (202, 204, 205, 206, 207)):
        element, baseline_masses, sequences, counts = "Pb", (203.5, 204.5), (202, 204, 205, 206, 207), (5, 10, 5, 5, 5)
    elif method in U_DALY_METHODS and _method_blocks(masses, (264.5, 265.5), (265, 267, 270)):
        element, baseline_masses, sequences, counts = "U", (264.5, 265.5), (265, 267, 270), (5, 5, 5)
    elif (method not in U_DALY_METHODS and not is_pb202_method(method) and
          masses[:3] == [269.5, 270.5, 270] and set(masses) == {269.5, 270.5, 270}):
        element, baseline_masses, sequences, counts = "U", (269.5, 270.5), (270,), (10,)
    elif masses[:4] == [203.5, 204.5, 204, 205]:
        raise _unsupported(method, "two-sequence Pb averaging/corrections are not validated to 3 ppm; use the workbook route")
    else:
        raise _unsupported(method, "unverified method/peak-hop structure; only validated Pb Daly, U Daly and static U Faraday are decoded")
    u_daly = method in U_DALY_METHODS
    geometry = daly_block_geometry(method)
    dropped_cycles = geometry.dropped_cycles if geometry else (2 if element == "Pb" else 0)
    # The validated acquisition duration is 1 second. Refuse an unverified normalization.
    durations = re.findall(r"^INTEGRATE,\d+,([\d.]+)", text, re.MULTILINE)
    if not durations or any(float(v) != 1000 for v in durations):
        raise _unsupported(method, "only 1000 ms acquisitions are validated")
    dat, idx, sts = (folder / f"_FUNC001.{ext}" for ext in ("DAT", "IDX", "STS"))
    size = dat.stat().st_size
    n = size // ADC_SCAN_BYTES
    if size % ADC_SCAN_BYTES or not 0 < n <= MAX_SCANS or idx.stat().st_size != n * 22:
        raise _unsupported(method, "invalid DAT/IDX scan sizes")
    a = np.memmap(dat, mode="r", dtype="<f4", shape=(n, 32, 2))
    index = np.memmap(idx, mode="r", dtype=np.dtype({"names": ["offset", "flags"], "formats": ["<u4", "<u4"], "offsets": [0, 4], "itemsize": 22}), shape=(n,))
    if np.any(index["offset"] != np.arange(n, dtype=np.uint64) * ADC_SCAN_BYTES) or np.any((index["flags"] & 0xffff) != 32):
        raise _unsupported(method, "unsupported indexed scan layout")
    # STS header: 32-byte prefix + 48-byte field descriptors. Read descriptors
    # rather than assuming Set Mass remains at record offset 38.
    with sts.open("rb") as stream:
        prefix = stream.read(32)
        if len(prefix) != 32:
            raise _unsupported(method, "truncated STS header")
        # Verified descriptor count is contained in the verified 32-byte prefix.
        # Find header/record sizes via the descriptor table and file length.
        header = stream.read(126 * 48)
    if len(header) != 126 * 48 or sts.stat().st_size != 6080 + n * 618:
        raise _unsupported(method, "unsupported STS record layout")
    # The format subset pins descriptor positions/types as well as sizes.
    # Descriptor offset is a uint16 at byte 4; see docs/raw-reduction.md.
    descriptors = [header[i:i+48] for i in range(0, len(header), 48)]
    mass_descriptor = next((d for d in descriptors if b"Set Mass\x00" in d), None)
    if mass_descriptor is None:
        raise _unsupported(method, "STS has no Set Mass descriptor")
    mass_offset = struct.unpack_from("<H", mass_descriptor, 4)[0]
    if mass_offset != 38:
        raise _unsupported(method, f"unsupported Set Mass offset {mass_offset}")
    status = np.memmap(sts, mode="r", offset=6080, dtype=np.dtype({"names": ["mass", "event", "acq"], "formats": ["<f4", "<u2", "<u2"], "offsets": [38, 58, 60], "itemsize": 618}), shape=(n,))
    if np.any(status["event"] != 1) or np.any(status["acq"] != 0):
        raise _unsupported(method, "unvalidated event/acquisition types")
    config, _ipf = acquisition_config(folder)
    mapping = config.get("CollectorMapping", {})
    collectors = tuple(c for c in params.faraday_gains if int(mapping.get(c, -1)) > 0)
    if element == "Pb" or u_daly:
        if int(mapping.get("Multiplier", -1)) <= 0:
            raise _unsupported(method, "missing Multiplier collector mapping")
        collectors += ("Multiplier",)
    required = ("High1", "High2", "Axial", "Multiplier") if element == "Pb" else (("Multiplier",) if u_daly else ("Low3", "Low2", "Axial"))
    if not set(required) <= set(collectors):
        raise _unsupported(method, "missing collector mapping/gains")
    channels = [int(mapping[c]) for c in collectors]
    if any(c < 0 or c >= 18 for c in channels) or len(set(channels)) != len(channels):
        raise _unsupported(method, "invalid acquisition collector channels")
    values = a[:, channels, 0].astype(np.float64)
    raw_values = values.copy() if capture_noise else None
    if not np.isfinite(values).all():
        raise _unsupported(method, "nonfinite acquisition intensity")
    for j, c in enumerate(collectors):
        if c == "Multiplier":
            if params.daly_dead_time_ns is None:
                raise ValueError("raw Daly requires daly_dead_time_ns")
            values[:, j] = (dead_time(values[:, j], params.daly_dead_time_ns) if params.correct_dead_time else values[:, j]) * params.multiplier_gain
        else:
            gain = params.faraday_gains[c] if params.apply_faraday_gains else 1.0
            values[:, j] = (values[:, j] - params.adc_zero) * params.adc_volts_per_code * gain
            if element == "Pb":
                if c not in params.faraday_resistors_ohm:
                    raise ValueError(f"raw Pb requires faraday_resistors_ohm.{c}")
                values[:, j] /= params.faraday_resistors_ohm[c] * params.electron_charge_c
    mass = status["mass"].astype(float)
    # Tuning adds a small mass offset, up to 0.034 in the validated runs.
    b1 = np.abs(mass - baseline_masses[0]) < 0.2
    starts = np.flatnonzero(b1 & ~np.r_[False, b1[:-1]])
    if not len(starts) or starts[0] != 0:
        raise _unsupported(method, "missing leading block baselines")
    stops = np.r_[starts[1:], n]
    output, baselines, times, blocks = [], [], [], []
    warnings = []
    incomplete_terminal = False
    last_baseline = None
    rejection = params.integration_rejection
    averages, operators, baseline_groups = [], [], []
    def avg(x, start):
        if not capture_noise:
            return rejection_mean(x, rejection.sigma, rejection.max_percent)
        mean, keep = rejection_mean(x, rejection.sigma, rejection.max_percent, return_keep=True)
        averages.append({"start": int(start), "stop": int(start + len(x)), "keep": keep})
        return mean
    for block_no, (start, stop) in enumerate(zip(starts, stops), 1):
        pos = int(start)
        mass_offset = mass[pos] - baseline_masses[0]
        baseline_only = stop == n and stop-start <= 60 and np.all(np.minimum(
            np.abs(mass[start:stop] - baseline_masses[0] - mass_offset),
            np.abs(mass[start:stop] - baseline_masses[1] - mass_offset)) < 0.05)
        complete_daly_baselines = (u_daly or element == "Pb") and stop-start == (30 if u_daly else 60)
        if baseline_only and not complete_daly_baselines:
            warnings.append("incomplete terminal baseline-only block ignored; it has no exported cycle rows")
            incomplete_terminal = u_daly or element == "Pb"
            break
        baseline_values = []
        baseline_ids = []
        for expected in baseline_masses:
            end = pos
            while end < stop and abs(mass[end] - expected - mass_offset) < 0.05:
                end += 1
            baseline_count = 15 if u_daly else 30
            if end - pos != baseline_count:
                raise _unsupported(method, f"expected two {baseline_count}-scan baselines per block")
            baseline_ids.append(len(averages))
            baseline_values.append(avg(values[pos:end], pos))
            pos = end
        baseline = np.mean(baseline_values, axis=0) if params.apply_baselines else np.zeros(len(collectors))
        last_baseline = baseline
        baseline_groups.append(baseline_ids)
        yy, tt, ids = [], [], []
        while pos + sum(counts) <= stop:
            cy, ct, ci = [], [], []
            for expected, count in zip(sequences, counts):
                if not np.all(np.abs(mass[pos:pos+count] - expected - mass_offset) < 0.05):
                    raise _unsupported(method, "unexpected peak-hop sequence")
                ci.append(len(averages))
                cy.append(avg(values[pos:pos+count], pos))
                ct.append(a[pos:pos+count, 0, 1].astype(float).mean())
                pos += count
            yy.append(cy)
            tt.append(ct)
            ids.append(ci)
        if element == "U" and not u_daly and stop == n and pos < stop and np.all(np.abs(mass[pos:stop] - sequences[0] - mass_offset) < 0.05):
            warnings.append(f"partial terminal U integration: {stop-pos}/10 acquisitions; reduced the acquired scans")
            ids.append([len(averages)])
            yy.append([avg(values[pos:stop], pos)])
            tt.append([a[pos:stop, 0, 1].astype(float).mean()])
            pos = stop
        if pos != stop:
            expected_tail = np.repeat(sequences, counts)[:stop-pos]
            valid_tail = stop == n and len(expected_tail) == stop-pos and np.all(np.abs(mass[pos:stop] - expected_tail - mass_offset) < 0.05)
            if not valid_tail or not (u_daly or (element == "Pb" and allow_partial_pb)):
                raise _unsupported(method, "incomplete terminal integration; row correspondence unverified")
            incomplete_terminal = True
            if u_daly:
                warnings.append("partial terminal U Daly cycle lacks a complete acquisition")
                yy.append(np.full((len(sequences), len(collectors)), np.nan))
                tt.append([a[pos:min(pos+counts[0], stop), 0, 1].astype(float).mean()] * len(sequences))
                ids.append([None] * len(sequences))
            else:
                warnings.append("partial terminal Pb cycle ignored after acquired-setting workbook verification")
        if (u_daly or element == "Pb") and stop == n and len(yy) <= dropped_cycles:
            incomplete_terminal = True
            warnings.append(f"stopped within {'U Daly' if u_daly else 'Pb'} baselines/precycles; this block has no exported cycle rows")
        if geometry:
            limit = geometry.cycles
            if len(yy) > limit or (stop != n and len(yy) != limit):
                raise _unsupported(method, f"expected at most {limit} cycles per block")
        yy, tt = np.asarray(yy), np.asarray(tt)
        # Pb always drops the first two precycles to preserve saved row keys,
        # including when BI is disabled or its history is shortened.
        for k in range(dropped_cycles, len(yy)):
            t0 = (tt[k-2, 0] + tt[k, -1]) / 2 if element == "Pb" else tt[k, 0]
            y = yy[k]
            op = [[(ids[k][s], 1.0)] if ids[k][s] is not None else [] for s in range(len(sequences))]
            if params.beam_interpolation.enabled:
                h = params.beam_interpolation.history_cycles
                if element != "Pb":
                    raise _unsupported(method, "BI is not supported for static U")
                t, v = tt[k-h+1:k+1], yy[k-h+1:k+1]
                tm, vm = t.mean(axis=0), v.mean(axis=0)
                slope = ((t-tm)[:, :, None] * (v-vm)).sum(axis=0) / (((t-tm)**2).sum(axis=0)[:, None])
                y = vm + slope * (t0-tm)[:, None]
                weights = 1 / h + (t-tm) * (t0-tm) / ((t-tm)**2).sum(axis=0)
                op = [[(ids[k-h+1+j][s], float(weights[j, s])) for j in range(h)] for s in range(len(sequences))]
            if params.apply_baselines:
                op = [entries + [(i, -0.5) for i in baseline_ids] for entries in op]
            operators.append(op)
            y = y - baseline
            if params.baseline.mode == "offset":
                y -= np.array([params.baseline.offsets.get(c, 0) for c in collectors])
            output.append(y)
            baselines.append(baseline)
            times.append(t0)
            blocks.append(block_no)
    trace = None if not capture_noise else {"raw": raw_values, "corrected": values,
            "integration_s": 1.0, "averages": averages, "operators": operators,
            "baseline_groups": baseline_groups}
    return DecodedAcquisition(method, element, np.asarray(output).reshape(-1, len(sequences), len(collectors)),
                              np.asarray(baselines).reshape(-1, len(collectors)), collectors,
                              np.asarray(times), np.asarray(blocks), input_hashes(folder), tuple(warnings), trace,
                              incomplete_terminal, last_baseline)
