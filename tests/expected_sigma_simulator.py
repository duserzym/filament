"""Seeded synthetic detector -> .raw -> ECE -> BI -> baseline -> ratio helper.

Exact renewal arrivals drive Daly counts; Faraday shot counts are Poisson and
Johnson/electronic voltages Gaussian. No expected-model variance is used to
generate data. All files, rates, calibrations and metadata are invented.
"""
from dataclasses import replace

import numpy as np

from rawtims.analysis import Analysis
from rawtims.expected_sigma import BOLTZMANN, NoiseInputs
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.readers.common import invalid_mask
from rawtims.readers.functions import build_functions
from rawtims.readers.ionvantage_raw import decode_raw
from rawtims.reduction_params import BeamInterpolation, IntegrationRejection
from rawtims.reprocess import PB_INTENSITIES, U_INTENSITIES, _functions
from scripts.make_raw_fixture import synthetic_raw


def renewal_counts(rng, rate, duration, tau):
    if tau == 0:
        return rng.poisson(rate*duration)
    size = int(rate*duration + 14*np.sqrt(rate*duration) + 100)
    intervals = rng.exponential(1/rate, size)
    intervals[1:] += tau
    times = np.cumsum(intervals)
    assert times[-1] > duration
    return np.searchsorted(times, duration, side="right")


def simulate(tmp_path, kind="Pb", *, seed=1742, n=228, interpolate=False,
             tau_ns=36.3, ece=False, electronics_v=1e-5, blocks=1, outlier_cycle=None,
             zero_u_denominator_cycle=None, terminal_integrations=10):
    rng = np.random.default_rng(seed)
    if n % blocks:
        raise ValueError("synthetic cycles must divide into blocks")
    per_block = n//blocks
    folder, p = synthetic_raw(tmp_path, kind, cycles=per_block+2)
    p = replace(p, daly_dead_time_ns=tau_ns, beam_interpolation=BeamInterpolation(interpolate),
                integration_rejection=IntegrationRejection(2, 5 if ece else 0))
    if kind == "U":
        # Expand the static fixture's peak section, keeping its verified layout.
        for suffix, header, size in (("DAT", 0, 256), ("IDX", 0, 22), ("STS", 6080, 618)):
            file = folder/f"_FUNC001.{suffix}"
            content = file.read_bytes()
            file.write_bytes(content[:header+60*size] + content[header+60*size:header+70*size]*per_block)
        import struct
        idx = bytearray((60+per_block*10)*22)
        for i in range(60+per_block*10):
            struct.pack_into("<II", idx, i*22, i*256, 0x18000020)
        (folder/"_FUNC001.IDX").write_bytes(idx)
    if blocks > 1:
        import struct
        for suffix, header in (("DAT", 0), ("IDX", 0), ("STS", 6080)):
            file = folder/f"_FUNC001.{suffix}"
            content = file.read_bytes()
            file.write_bytes(content[:header]+content[header:]*blocks)
        size = (folder/"_FUNC001.DAT").stat().st_size//256
        idx = bytearray(size*22)
        for i in range(size):
            struct.pack_into("<II", idx, i*22, i*256, 0x18000020)
        (folder/"_FUNC001.IDX").write_bytes(idx)
    a = np.fromfile(folder/"_FUNC001.DAT", dtype="<f4").reshape(-1, 32, 2)
    a[:, :, 1] = np.arange(len(a))[:, None]
    channels = {"Low3": 1, "Low2": 2, "Axial": 3, "High1": 4, "High2": 5}
    for c, channel in channels.items():
        voltage = {"Low3": .08, "Low2": .12, "Axial": .4, "High1": .15, "High2": .2}[c]
        rate = voltage/(p.electron_charge_c*p.faraday_resistors_ohm[c])
        peak = rng.poisson(rate, len(a))*p.electron_charge_c*p.faraday_resistors_ohm[c]
        baseline = np.arange(len(a)) % (len(a)//blocks) < 60
        peak[baseline] = 0
        sd = np.sqrt(2*BOLTZMANN*300*p.faraday_resistors_ohm[c] + electronics_v**2)
        v = peak + rng.normal(0, sd, len(a))
        a[:, channel, 0] = p.adc_zero + v/p.adc_volts_per_code
    if kind == "Pb":
        rates = np.tile(np.r_[np.full(60, 80.), np.tile(np.repeat([2000., 8000., 16000., 10000.], [10, 5, 5, 5]), per_block+2)], blocks)
        a[:, 10, 0] = [renewal_counts(rng, rate, 1., tau_ns*1e-9) for rate in rates]
        if outlier_cycle is not None:
            offset = 60+(outlier_cycle+2)*25+15  # 206 Daly, after precycles
            a[offset:offset+5, 10, 0] *= 1.4
    elif zero_u_denominator_cycle is not None:
        a[:60, 2, 0] = p.adc_zero
        offset = 60+zero_u_denominator_cycle*10
        a[offset:offset+10, 2, 0] = p.adc_zero
    a.tofile(folder/"_FUNC001.DAT")
    if kind == "U" and terminal_integrations != 10:
        if not 1 <= terminal_integrations < 10:
            raise ValueError("synthetic partial integration must have 1..9 scans")
        for suffix, size in (("DAT", 256), ("IDX", 22), ("STS", 618)):
            file = folder/f"_FUNC001.{suffix}"
            content = file.read_bytes()
            file.write_bytes(content[:len(content)-(10-terminal_integrations)*size])
    d = decode_raw(folder, p, capture_noise=True)
    names = list(PB_INTENSITIES) + ["Faraday-Daly Gain", "206/204 D", "206/207 D", "206/205 D", "207/205 D", "204/205 D", "208/205 D", "206/208 F H1", "206/208 F H2", "206/208 F average", "208 F (H1)"] if kind == "Pb" else list(U_INTENSITIES) + ["265/267", "270/265", "270/267", "233/235 oxide R18 0.002", "238/235 oxide R18 0.002", "238/233 oxide"]
    functions = build_functions(names)
    values = np.ones((len(d.time), len(names)))
    mapping = PB_INTENSITIES if kind == "Pb" else U_INTENSITIES
    for key, (s, c) in mapping.items():
        values[:, names.index(key)] = d.intensities[:, s, d.collectors.index(c)]
    noise = NoiseInputs(temperature_k=300)
    run = Run("synthetic", RawFile(str(folder/"SYNTHETIC.xls"), "SYNTHETIC.xls", 0, "ab"*32, "ionvantage_xls"), kind,
              RunMetadata(extra={"270/267_intensity_alias": kind == "U"}), functions,
              np.arange(1, len(d.time)+1), d.block, d.time, values, np.zeros(values.shape, bool), p,
              provenance={"reduction_route": "raw", "raw_inputs": d.hashes, "reduction_parameters_sha256": p.sha256,
                          "oxide_recomputed": kind == "U", "expected_sigma_inputs": noise.to_dict()}, decoded_acquisition=d)
    _functions(run, values, p)
    run.invalid = invalid_mask(values, functions)
    return Analysis(run)
