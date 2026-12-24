"""Invented Daly acquisitions with independently calculated workbook columns."""
import importlib.util
import struct
from pathlib import Path

import numpy as np

from rawtims.reduction_params import BeamInterpolation, ReductionParameters

U_METHOD = "U oxide 270-265_Daly_250 ratios"
PB_METHOD = "Pb 202-205 Daly 160 ratios wo 208"
PB_VARIABLE_METHOD = "Pb 202-205 Daly variable ratios wo 208"
K = 0.9929836744123


def daly_fixture(root, element="U", *, method=None, blocks=1, families=(.00206, .002), drift=False, baseline=0, rates=None):
    folder = root / "SYNTHETIC.raw"
    folder.mkdir()
    u = element == "U"
    method = method or (U_METHOD if u else PB_METHOD)
    seq = (265, 267, 270) if u else (202, 204, 205, 206, 207)
    counts = (5, 5, 5) if u else (5, 10, 5, 5, 5)
    bm = (264.5, 265.5) if u else (203.5, 204.5)
    nb, nc, drop = (15, 18, 3) if u else (30, 21 if method == PB_VARIABLE_METHOD else 19, 2)
    mapping = {name: i for i, name in enumerate(("Low3", "Low2", "Axial", "High1", "High2", "High3", "High4", "High5", "High6"), 1)}
    mapping["Multiplier"] = 10
    params = ReductionParameters(daly_dead_time_ns=31.04 if u else 38,
        faraday_gains={c: 1 for c in mapping if c != "Multiplier"},
        faraday_resistors_ohm={c: 1e12 for c in mapping if c != "Multiplier"},
        beam_interpolation=BeamInterpolation(not u), oxide_r18=families[0] if len(families) == 1 else None)
    # Event files contain multiple blocks and four whole sequence repeats per
    # block, rather than listing each distinct mass only once.
    (folder / (method + ".ief")).write_text("\n".join(
        f"SET_MAGNET,{m},1000\nINTEGRATE,5000,1000,TRUE,TRUE"
        for _ in range(blocks) for m in (*bm, *(seq*4))))
    (folder / "_AcqParams.000").write_text("[CollectorMapping]\n" + "\n".join(f"{c}={i}" for c, i in mapping.items()))
    block_mass = np.r_[np.repeat(bm, nb), np.tile(np.repeat(seq, counts), nc)]
    mass = np.tile(block_mass, blocks)
    n = len(mass)
    a = np.zeros((n, 32, 2), dtype="<f4")
    a[:, :, 0] = params.adc_zero
    a[:, :, 1] = np.arange(n)[:, None]
    a[:, 10, 0] = baseline
    rates = rates if rates is not None else ((100000, 40000, 160000) if u else (10000, 20000, 80000, 240000, 90000))
    for b in range(blocks):
        pos = b*len(block_mass) + 2*nb
        for k in range(nc):
            for s, count in enumerate(counts):
                a[pos:pos+count, 10, 0] = rates[s] + baseline + (k*100+b*200 if drift else 0)
                for c in range(1, 10):
                    a[pos:pos+count, c, 0] += 100*(1+s*3+c) + (k*2+b*4 if drift else 0)
                pos += count
    a.tofile(folder / "_FUNC001.DAT")
    idx = bytearray(n*22)
    sts = bytearray(6080+n*618)
    struct.pack_into("<HHH", sts, 32, 77, 3, 38)
    sts[38:47] = b"Set Mass\0"
    for i, m in enumerate(mass):
        struct.pack_into("<II", idx, i*22, i*256, 0x18000020)
        struct.pack_into("<f", sts, 6080+i*618+38, m)
        struct.pack_into("<HH", sts, 6080+i*618+58, 1, 0)
    (folder / "_FUNC001.IDX").write_bytes(idx)
    (folder / "_FUNC001.STS").write_bytes(sts)

    def expected(tau):
        # Explicit acquisition equations; no production reducer or formula helper.
        rows, times = [], []
        for b in range(blocks):
            pos = b*len(block_mass)+2*nb
            beams, tt = [], []
            for k in range(nc):
                cy, ct = [], []
                for s, count in enumerate(counts):
                    raw = a[pos:pos+count, :, 0].astype(float)
                    v = (raw-params.adc_zero)*params.adc_volts_per_code/(1e12*params.electron_charge_c)
                    v[:, 10] = raw[:, 10]/(1-raw[:, 10]*tau*1e-9)
                    cy.append(v.mean(axis=0))
                    ct.append(a[pos:pos+count, 0, 1].mean(dtype=float))
                    pos += count
                beams.append(cy)
                tt.append(ct)
            beams, tt = np.array(beams), np.array(tt)
            for k in range(drop, nc):
                t0 = tt[k, 0] if u else (tt[k-2, 0]+tt[k, -1])/2
                v = beams[k].copy()
                if not u:
                    for s in range(len(seq)):
                        t = tt[k-2:k+1, s]-t0
                        y = beams[k-2:k+1, s]
                        # Closed-form line at t=0. A LAPACK solve rounds the last
                        # bit differently on each CPU, which breaks frozen digests.
                        tm, ym = t.sum()/3, y.sum(axis=0)/3
                        dt = t-tm
                        slope = (dt[:, None]*(y-ym)).sum(axis=0)/(dt*dt).sum()
                        v[s] = ym-slope*tm
                v[:, 10] -= baseline/(1-baseline*tau*1e-9)
                rows.append(v)
                times.append(t0)
        beams = np.array(rows)
        col = {}
        if u:
            x, y, z = (beams[:, s, 10] for s in range(3))
            for s, m in enumerate(seq):
                col[f"UOO{m} S{s+1} int"] = col[str(m)] = beams[:, s, 10]
            col.update({"265/267": x/y, "270/265": z/x, "270/267": z/y})
            for r18 in families:
                col[f"233/235 oxide R18 {r18:g}"] = x/(y-2*r18*x)
                col[f"238/235 oxide R18 {r18:g}"] = z/(y-2*r18*x)
            col["238/233 oxide"] = z/x
            alpha = .5*(K*x/(y-2*.00206*x)-1)
            col.update({"Alpha": alpha, "233/235 FC": x/(y-2*.00206*x)*(1+2*alpha),
                        "238/235 FC": z/(y-2*.00206*x)*(1+3*alpha), "238/233 FC": z/x*(1+5*alpha)})
        else:
            species = ("Hg202", "Pb204+Hg204", "Tl205", "Pb206+At206", "Pb207")
            d = {}
            for s, (m, label) in enumerate(zip(seq, species)):
                col[f"{label} S{s+1} int"] = col[f"{m} D"] = d[m] = beams[:, s, 10]
            col.update({"Tl205 S2 int": beams[:, 1, 4], "Pb206+At206 S2 int": beams[:, 1, 5],
                        "Pb208 S4 int": beams[:, 3, 5], "Pb208 S5 int": beams[:, 4, 4]})
            for m, den in ((206, 204), (206, 207), (206, 205), (207, 205), (204, 205), (202, 205)):
                col[f"{m}/{den} D"] = d[m]/d[den]
            gain = col["Pb206+At206 S2 int"]/d[206]
            col.update({"Faraday-Daly gain": gain, "208/205 D": col["Pb208 S4 int"]/(gain*d[205]),
                        "208 F H2": col["Pb208 S4 int"], "206/208 F H2": col["Pb206+At206 S2 int"]/col["Pb208 S4 int"]})
            for s, m in zip(species, seq):
                col[f"{s}/Tl205 raw"] = d[m]/d[205]
            del col["Tl205/Tl205 raw"]
            col["Pb208/Tl205 raw"] = col["Pb208 S5 int"]/d[205]
            col["Pb206+At206/Pb208 raw"] = d[206]/col["Pb208 S5 int"]
            col["Pb206+At206/Pb204+Hg204 raw"] = d[206]/d[204]
            col["Pb206+At206/Pb207 raw"] = d[206]/d[207]
        return col, np.array(times)

    columns, times = expected(params.daly_dead_time_ns)
    spec = importlib.util.spec_from_file_location("daly_biff_writer", Path(__file__).resolve().parents[1]/"scripts"/"make_synthetic_fixtures.py")
    writer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(writer)

    def write(columns=columns, times=times, method=method, method_cycles=None, acquire_bi=None):
        cycle = {(0, 0): "CYCLE Data", (12, 1): "Function:", (15, 0): "Cycle", (15, 1): "Time (s)"}
        for j, (key, values) in enumerate(columns.items(), 2):
            cycle[12, j] = key
            for row, value in enumerate(values):
                cycle[16+row, 0], cycle[16+row, 1], cycle[16+row, j] = row+1, float(times[row]), float(value)
        ctrl = {(0, 0): "Method Name:", (0, 1): method, (1, 0): "Cycles per Block:", (1, 1): method_cycles if method_cycles is not None else (15 if u else 16),
                (2, 0): "Number of Blocks:", (2, 1): blocks, (3, 0): "Beam Interpolation (BI):", (3, 1): int(not u) if acquire_bi is None else int(acquire_bi)}
        tuning = {(3, 0): "Collector:"}
        for c, name in enumerate(mapping, 1):
            tuning[3, c], tuning[6, c], tuning[8, c] = name, 1, 1e12
            if name == "Multiplier":
                tuning[9, c] = params.daly_dead_time_ns
        xls = folder/"SYNTHETIC-1.xls"
        writer.write_xls(xls, [("CYCLE", cycle), ("CTRL", ctrl), ("TUNING", tuning)])
        return xls

    return folder, write(), params, expected, write


def truncate_scans(folder, count):
    for ext, record in (("DAT", 256), ("IDX", 22), ("STS", 618)):
        path = folder/f"_FUNC001.{ext}"
        content = path.read_bytes()
        path.write_bytes(content[:-count*record])
