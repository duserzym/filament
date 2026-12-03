#!/usr/bin/env python3
"""Reduce synthetic or private Phoenix IC/DS pairs without the GUI."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
from rawtims.pbcomp import load_spike, reduce_pair
from rawtims.pbcomp.uncertainty import SCHEMES


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spike", required=True, type=Path)
    parser.add_argument("--pair", required=True, nargs=2, action="append", metavar=("IC", "DS"))
    parser.add_argument("--scheme", choices=SCHEMES, default=SCHEMES[0])
    parser.add_argument("--legacy-epsilon-mass", action="store_true")
    parser.add_argument("--json", required=True, type=Path)
    args = parser.parse_args(argv)
    temporary = None
    try:
        spike = load_spike(args.spike)
        results = []
        for ic, ds in args.pair:
            try:
                results.append(reduce_pair(ic, ds, spike, scheme=args.scheme,
                                           legacy_epsilon_mass=args.legacy_epsilon_mass).to_dict())
            except (ValueError, OSError, KeyError) as error:
                raise ValueError(f"pair {Path(ic).name} / {Path(ds).name}: {error}") from error
        payload = json.dumps(results, indent=2, allow_nan=False)+"\n"
        # Complete every pair before replacing an existing output.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.json.parent,
                                         prefix=f".{args.json.name}.", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        os.replace(temporary, args.json)
    except (ValueError, OSError, KeyError) as error:
        print(f"pbcomp_reduce: {error}", file=sys.stderr)
        return 1
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
