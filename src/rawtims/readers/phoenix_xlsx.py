"""Phoenix ATONA XLSX intensity reader for the 208Pb Dyn H1-L2 layout.

This explicit composition reader does not change the legacy run dispatcher.
Instrument-computed ratio columns are deliberately ignored.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
from numbers import Real
from pathlib import Path
from types import MappingProxyType

import numpy as np
from openpyxl import load_workbook

INTENSITY_COLUMNS = (
    "Pb208 S1 int", "Pb207 S1 int", "Pb206+At206 S1 int", "Pb204+Hg204 S1 int",
    "Pb208 S2 int", "Pb207 S2 int", "Pb206+At206 S2 int",
    "Pb208 S3 int", "Pb207 S3 int", "Pb206+At206 S3 int",
)


@dataclass(frozen=True)
class PhoenixPbRun:
    file_name: str
    sha256: str
    method_name: str
    serial_number: str
    analysis_filename: str
    cycle_numbers: np.ndarray
    intensities: Mapping[str, np.ndarray]


def read_phoenix_xlsx(path: str | Path) -> PhoenixPbRun:
    """Read bytes once so the SHA256 identifies precisely the parsed workbook."""
    path = Path(path)
    data = path.read_bytes()
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError(f"{path.name}: expected a Phoenix ZIP/XLSX workbook")
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as error:
        raise ValueError(f"{path.name}: cannot read Phoenix XLSX workbook: {error}") from error
    try:
        if "CYCLES" not in book.sheetnames:
            raise ValueError(f"{path.name}: Phoenix workbook is missing CYCLES sheet")
        rows = book["CYCLES"].iter_rows(values_only=True)
        next(rows, None)
        headers = next(rows, ())
        missing = [name for name in INTENSITY_COLUMNS if name not in headers]
        if missing:
            raise ValueError(f"{path.name}: requires 208Pb Dyn H1-L2 layout; missing columns: {', '.join(missing)}")
        if not headers or headers[0] != "Cycle":
            raise ValueError(f"{path.name}: CYCLES column A must be Cycle")
        indices = [headers.index(name) for name in INTENSITY_COLUMNS]
        if any(headers.count(name) != 1 for name in INTENSITY_COLUMNS):
            raise ValueError(f"{path.name}: duplicate intensity columns")
        cycles, values = [], []
        for row in rows:
            number = row[0] if row else None
            if isinstance(number, bool) or not isinstance(number, Real):
                break
            if not np.isfinite(number) or number != int(number):
                raise ValueError(f"{path.name}: cycle number must be a finite integer")
            try:
                value = [float(row[index]) for index in indices]
            except (ValueError, TypeError, IndexError) as error:
                raise ValueError(f"{path.name}: cycle {number}: invalid intensity") from error
            if not np.all(np.isfinite(value)):
                raise ValueError(f"{path.name}: cycle {number}: nonfinite intensity")
            cycles.append(int(number))
            values.append(value)
        if not cycles:
            raise ValueError(f"{path.name}: CYCLES table has no numeric cycles")

        def metadata(sheet):
            if sheet not in book.sheetnames:
                return {}
            return {str(row[0]): str(row[1]) for row in book[sheet].iter_rows(min_row=2, values_only=True)
                    if len(row) > 1 and row[0] is not None and row[1] is not None}

        header, sample = metadata("HEADER"), metadata("SAMPLELIST")
        matrix = np.asarray(values, dtype=np.float64)
        arrays = {name: matrix[:, i].copy() for i, name in enumerate(INTENSITY_COLUMNS)}
        cycle_array = np.asarray(cycles, dtype=np.int64)
        for array in [cycle_array, *arrays.values()]:
            array.setflags(write=False)
        return PhoenixPbRun(path.name, hashlib.sha256(data).hexdigest(), sample.get("AnalysisMethod", ""),
                            sample.get("SampleSerialNo", ""), sample.get("Filename", header.get("Filename", "")),
                            cycle_array, MappingProxyType(arrays))
    finally:
        book.close()


def read_phoenix_timsdp(path: str | Path) -> PhoenixPbRun:
    """Read only explicit dynamic intensity functions from an IsoLinx CYCLES table."""
    from .timsdp import read_timsdp

    run = read_timsdp(path)
    if any(run.names.count(name) != 1 for name in INTENSITY_COLUMNS):
        raise ValueError(f'{Path(path).name}: requires unique 208Pb Dyn H1-L2 intensity columns')
    arrays = {name: run.column(name).copy() for name in INTENSITY_COLUMNS}
    cycles = run.cycle.copy()
    if len(cycles) < 2 or any(not np.all(np.isfinite(v)) for v in arrays.values()):
        raise ValueError(f'{Path(path).name}: requires at least two finite aligned intensity cycles')
    for array in [cycles, *arrays.values()]:
        array.setflags(write=False)
    metadata = run.metadata
    sample = metadata.extra.get('samplelist', {})
    header = metadata.extra.get('header', {})
    return PhoenixPbRun(Path(path).name, run.raw.sha256, metadata.method or '', metadata.serial or '',
                        sample.get('Filename', header.get('Filename', '')), cycles, MappingProxyType(arrays))
