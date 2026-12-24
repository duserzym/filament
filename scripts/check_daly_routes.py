#!/usr/bin/env python3
"""Read-only comparison of Daly workbook and acquisition reduction routes.

Usage: PYTHONPATH=src python scripts/check_daly_routes.py FOLDER... --dead-time 40
Only synthetic acquisitions are used in the automated checks.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
import sys

# The checker does not create import caches alongside acquisition files or code.
sys.dont_write_bytecode = True

import numpy as np

from rawtims.readers import UnsupportedFile, open_run
from rawtims.reduction_params import as_acquired
from rawtims.reprocess import reprocess


def check(paths, dead_time_ns=None):
    workbooks = set()
    failed = False
    for path in paths:
        path = Path(path)
        if not path.exists():
            print(f"{path}: REFUSED: folder does not exist")
            failed = True
        elif path.is_file():
            workbooks.add(path)
        else:
            workbooks.update(path.rglob("*.xls"))
    for path in sorted(workbooks):
        try:
            run = open_run(path)
        except (OSError, ValueError, UnsupportedFile) as error:
            print(f"{path}: REFUSED: {' '.join(str(error).split())}")
            failed = True
            continue
        if "daly" not in (run.metadata.method or "").lower() and not any(f.collector == "D" for f in run.functions):
            continue
        acquired = as_acquired(run)
        tau = acquired.daly_dead_time_ns if dead_time_ns is None else dead_time_ns
        updated_routes = {}
        for route in ("workbook", "raw"):
            prefix = f"{path} route={route}"
            try:
                baseline = reprocess(run, replace(acquired, route=route))
                updated = baseline if tau == acquired.daly_dead_time_ns else reprocess(run, replace(acquired, route=route, daly_dead_time_ns=tau))
                updated_routes[route] = updated
                stats = baseline.provenance.get("workbook_comparison", {"max_relative_difference": 0., "median_relative_difference": 0.})
                keys = ([k for k in ("206/205 D", "206/207 D", "208/205 D") if k in run.keys] if run.element == "Pb" else
                        [f.key for f in run.functions if f.is_ratio and f.numerator_mass in (233, 238) and f.denominator_mass in (233, 235)])
                changes = []
                for key in keys:
                    old, new = baseline.column(key), updated.column(key)
                    valid = np.isfinite(old) & np.isfinite(new) & (old != 0)
                    delta = f"{np.median(100*(new[valid]/old[valid]-1)):+.9g}%" if valid.any() else "missing"
                    changes.append(f"{key}={delta}")
                warnings = list(dict.fromkeys((*baseline.warnings, *updated.warnings)))
                warning_text = " | ".join(" ".join(w.split()) for w in warnings) or "none"
                print(f"{prefix} rows={baseline.n_cycles} invalid_rows={int(np.any(updated.invalid, axis=1).sum())} acquired_ns={acquired.daly_dead_time_ns} "
                      f"max_rel={stats['max_relative_difference']:.9g} median_rel={stats['median_relative_difference']:.9g} "
                      f"at_ns={tau} median_change=[{'; '.join(changes)}] warnings={warning_text}")
            except (OSError, ValueError, UnsupportedFile) as error:
                print(f"{prefix} REFUSED: {' '.join(str(error).split())}")
                failed = True
        if tau != acquired.daly_dead_time_ns and len(updated_routes) == 2:
            workbook, raw = (updated_routes[r].values for r in ("workbook", "raw"))
            valid = np.isfinite(workbook) & np.isfinite(raw)
            absolute = np.abs(raw[valid]-workbook[valid])
            relative = absolute/np.maximum(np.abs(workbook[valid]), 1e-300)
            max_abs = f"{absolute.max():.9g}" if absolute.size else "missing"
            max_rel = f"{relative.max():.9g}" if relative.size else "missing"
            print(f"{path} at_ns={tau} workbook_vs_raw max_abs={max_abs} max_rel={max_rel}")
    return int(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", metavar="FOLDER", nargs="+", type=Path)
    parser.add_argument("--dead-time", metavar="NS", type=float)
    args = parser.parse_args()
    if args.dead_time is not None and (not np.isfinite(args.dead_time) or args.dead_time < 0):
        parser.error("--dead-time must be finite and nonnegative")
    return check(args.folders, args.dead_time)


if __name__ == "__main__":
    raise SystemExit(main())
