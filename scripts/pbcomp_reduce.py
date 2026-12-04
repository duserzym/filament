"""Measure Phoenix IC/DS pairs and export inputs for ID-TIMS Reduction."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rawtims.pbcomp.export import export_composition
from rawtims.pbcomp.session import CompositionSession, Pair, name_key
from rawtims.upbdb_transfer import file_digest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pair', required=True, nargs=2, action='append', metavar=('IC', 'DS'))
    parser.add_argument('--min-relative-intensity', type=float, default=.2)
    parser.add_argument('--outlier-sd', type=float, default=2.)
    parser.add_argument('--json', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        session = CompositionSession()
        explicit = []
        used = set()
        for ic, ds in args.pair:
            errors = session.add_paths([ic, ds])
            if errors:
                raise ValueError('; '.join(f'{Path(path).name}: {detail}' for path, detail in errors))
            runs = [session.runs[file_digest(Path(path))[0]] for path in (ic, ds)]
            if any(r.id in used for r in runs) or runs[0].id == runs[1].id:
                raise ValueError('Each IC / DS pair needs two distinct, unused original runs')
            for role, run in zip(('IC', 'DS'), runs, strict=True):
                run.role = role
                used.add(run.id)
            explicit.append(Pair(name_key(runs[0].data.file_name), runs[0].id, runs[1].id, True))
        session.pairs = explicit
        session.settings.update(min_relative_intensity=args.min_relative_intensity, outlier_sd=args.outlier_sd)
        export_composition(session, args.json)
    except (ValueError, OSError, KeyError) as error:
        print(f'pbcomp_reduce: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
