"""Invented Pb composition inputs; workbooks are generated only in tmp_path."""
from __future__ import annotations

from pathlib import Path

import numpy as np
from openpyxl import Workbook

from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS

# Frozen synthetic forward-model masses; independent of the ID-TIMS inversion engine.
P = np.log(np.array([205.97444, 206.975872, 207.976627])/203.97302)

SPIKE_VALUES = (.0300, .9000, .0500, .6000, 18.000, .0333333333)
SPIKE_ERRORS = (.002, .0003, .002, .0006, .002, .002)


def spike_dict():
    names = ("206Pb/204Pb", "207Pb/204Pb", "208Pb/204Pb", "206Pb/208Pb", "207Pb/208Pb", "206Pb/207Pb")
    return {"spike": {"id": "TEST-DS74", "spike_type": "74", "versions": [{"version": "test-1", "ratios": {
        name: {"value": value, "uncertainty": error, "uncertainty_type": "1sd_rel_pct"}
        for name, value, error in zip(names, SPIKE_VALUES, SPIKE_ERRORS)}}]}}


def spike_toml(path):
    lines = ['[spike]', 'id = "TEST-DS74"', 'spike_type = "74"', '[[spike.versions]]',
             'version = "test-1"', '[spike.versions.ratios]']
    for name, entry in spike_dict()["spike"]["versions"][0]["ratios"].items():
        lines.append(f'"{name}" = {{ value = {entry["value"]}, uncertainty = {entry["uncertainty"]}, uncertainty_type = "1sd_rel_pct" }}')
    Path(path).write_text("\n".join(lines)+"\n")
    return path


def six(primary):
    a, b, c = primary
    return np.array([a, b, c, a/c, b/c, a/b])


def forward(*, lam=.6, alpha=-.2, beta=-.15, N=None):
    N = np.array([17.5, 15.5, 37.5]) if N is None else np.asarray(N)
    T = np.array(SPIKE_VALUES[:3])
    U = N*np.exp(alpha*P)
    M = (lam*T+(1-lam)*N)*np.exp(beta*P)
    return T, M, six(U), N


def intensities(primary, *, n=40, noise=2e-5, seed=74, low=(0, 1), outliers=(2, 3), gains=(1., 1.2, .9)):
    rng = np.random.default_rng(seed)
    a, b, c = primary
    level = np.linspace(.9, 1.1, n)
    level[list(low)] = .001
    spectrum = np.array([c, b, a, 1.])
    columns = []
    for sequence, selected in enumerate(([0, 1, 2, 3], [0, 1, 2], [0, 1, 2])):
        for isotope in selected:
            columns.append(level*gains[sequence]*spectrum[isotope]*(1+noise*rng.normal(size=n)))
    result = {name: array for name, array in zip(INTENSITY_COLUMNS, columns)}
    # A 204 intensity error moves both rejection ratios without contaminating R86bar.
    result["Pb204+Hg204 S1 int"][list(outliers)] *= .2
    return result


def workbook(path, primary=(17.5, 15.5, 37.5), *, arrays=None, missing=(), **options):
    arrays = intensities(primary, **options) if arrays is None else arrays
    book = Workbook()
    book.remove(book.active)
    for name in ("HEADER", "SAMPLELIST", "COLLECTORS", "USERTABLES", "BASELINES", "CYCLES", "BLOCKS", "SUMMARY", "FUNCTIONS"):
        sheet = book.create_sheet(name)
        sheet.append([name])
    book["HEADER"].append(["Filename", "S1.TIMSDP"])
    for row in (("Filename", "S1.TIMSDP"), ("AnalysisMethod", "208Pb Dyn H1-L2"), ("SampleSerialNo", "S1")):
        book["SAMPLELIST"].append(row)
    columns = [name for name in INTENSITY_COLUMNS if name not in missing]
    sheet = book["CYCLES"]
    sheet.append(["Cycle", "Time", *columns, "207Pb/206Pb S1", "206Pb/204Pb dyn"])
    for cycle in range(len(next(iter(arrays.values())))):
        sheet.append([cycle+1, cycle*10., *(float(arrays[name][cycle]) for name in columns), 999., -999.])
    sheet.append(["END"])
    sheet.append([999, 0, *([999.]*len(columns))])
    book.save(path)
    book.close()
    return path
