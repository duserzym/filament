"""Portable composition review state, token pairing and publication tables.

This module has no Qt or network dependencies. Original arrays and their byte
hash travel with sessions; publication separately verifies the original files.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import MappingProxyType

import numpy as np

from rawtims.branding import APP_NAME
from rawtims.readers import read_phoenix_pb_composition
from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS, PhoenixPbRun

from ._common import INPUT_RATIOS, readonly
from .dynamic import automatic_masks, reduce_dynamic
from .measurement import measure_pair
from .spike import load_spike

RUN_HEADERS = ['Run', 'N1', 'N2', 'N3', 'Mean 208Pb (V)'] + [
    label for ratio in INPUT_RATIOS for label in (ratio, '%SE (1σ)')]
FOOTNOTES = [
    'Run %SE is relative 1σ standard error in percent.',
    'N1 = all cycles; N2 = intensity retained; N3 = final retained, including forced cycles.',
    'Mean 208Pb (V) uses intensity-retained cycles before outlier and manual exclusions.',
    f'{APP_NAME} measures; ID-TIMS Reduction calculates the composition.',
]


def composition_text(value, uncertainty):
    """Fixed decimals tied to FOUR significant uncertainty figures for TIMS."""
    if uncertainty <= 0 or not np.isfinite(uncertainty):
        return f'{value:.10g}', f'{uncertainty:.4g}'
    decimals = max(0, 3 - int(np.floor(np.log10(uncertainty))))
    return f'{value:.{decimals}f}', f'{uncertainty:.{decimals}f}'


def _name_identity(name):
    text = Path(name).stem.casefold()
    leading = re.match(r'^\s*(\d+)[\s_.-]+', text)
    order = int(leading[1]) if leading else None
    if leading:
        text = text[leading.end():]
    tokens = re.findall(r'[a-z]+\d*|\d+', text)
    marker = r'(?:ic|ds(?:74)?|dyn\d*)'
    if len(tokens) > 1 and tokens[-1].isdigit() and re.fullmatch(marker, tokens[-2]):
        tokens.pop()  # Instrument serial, only after a run marker.
    tokens = [t for t in tokens if not re.fullmatch(marker, t)]
    # Phoenix positions precede the specimen. Strip the two position slots,
    # retaining sample tokens such as XY9 (and single-letter samples like A1).
    if (len(tokens) >= 4 and all(re.fullmatch(r'[a-km-z]\d+', t) for t in tokens[:2])
            and any(re.fullmatch(r'l\d+', t) for t in tokens[3:])):
        tokens = tokens[2:]
    return ' '.join(tokens), order


def name_key(name):
    return _name_identity(name)[0]


def _matching_runs(left, right):
    # An informative file name takes precedence over generic instrument metadata.
    for attribute in ('file_name', 'analysis_filename', 'serial_number'):
        a, ao = _name_identity(getattr(left.data, attribute))
        b, bo = _name_identity(getattr(right.data, attribute))
        if a and b:
            return a == b and (ao is None or bo is None or ao == bo)
    return False


@dataclass
class CompositionRun:
    id: str
    path: str
    data: PhoenixPbRun
    role: str
    mask: dict = field(default_factory=dict)
    history: list = field(default_factory=list)
    redo: list = field(default_factory=list)
    forced: dict = field(default_factory=dict)

    def toggle(self, cycle, accepted, *, automatic=True):
        key = str(int(cycle))
        before = self.mask.get(key)
        after = not bool(accepted)
        op = {'op': 'cycle_mask', 'cycle': int(cycle), 'before': before, 'after': after}
        if not automatic or key in self.forced:
            op.update(before_forced=self.forced.get(key, False), after_forced=after)
            if after:
                self.forced[key] = True
            else:
                self.forced.pop(key, None)
        self.mask[key] = after
        self.history.append(op)
        self.redo.clear()

    def undo_edit(self, redo=False, *, automatic=None):
        source, target = (self.redo, self.history) if redo else (self.history, self.redo)
        if not source:
            return
        op = source.pop()
        value = op['after' if redo else 'before']
        if value is None:
            self.mask.pop(str(op['cycle']), None)
        else:
            self.mask[str(op['cycle'])] = value
        if 'before_forced' in op:
            forced = op['after_forced' if redo else 'before_forced']
            if automatic is not None and automatic.get(op['cycle'], False):
                forced = False
            if forced:
                self.forced[str(op['cycle'])] = True
            else:
                self.forced.pop(str(op['cycle']), None)
        target.append(op)

    def to_dict(self):
        return {'id': self.id, 'path': self.path, 'role': self.role, 'mask': self.mask,
                'history': self.history, 'redo': self.redo, 'forced': self.forced,
                'data': {**{k: getattr(self.data, k) for k in (
                    'file_name', 'sha256', 'method_name', 'serial_number', 'analysis_filename')},
                    'cycle_numbers': self.data.cycle_numbers.tolist(),
                    'intensities': {k: v.tolist() for k, v in self.data.intensities.items()}}}


@dataclass
class Pair:
    sample: str
    ic: str
    ds: str | None = None
    confirmed: bool = False


class CompositionSession:
    def __init__(self):
        self.runs = {}
        self.pairs = []
        self.settings = {'min_relative_intensity': .2, 'outlier_sd': 2.}
        self.spikes = []
        self.spike_index = -1
        self.targets = {}
        self.export_identities = {}
        self.migration_note = ''

    @property
    def spike(self):
        return load_spike(self.spikes[self.spike_index]['data']) if self.spike_index >= 0 else None

    def add_paths(self, paths):
        errors = []
        for path in paths:
            try:
                run = read_phoenix_pb_composition(path)
                if len(set(map(int, run.cycle_numbers))) != len(run.cycle_numbers):
                    raise ValueError('Cycle numbers must be unique for editable masks')
                # Start from the engine mean at default filters. An unreadable
                # reduction still stays reviewable using the finite S1 mean.
                with np.errstate(divide='ignore', invalid='ignore'):
                    ratios = run.intensities['Pb206+At206 S1 int'] / run.intensities['Pb204+Hg204 S1 int']
                finite = ratios[np.isfinite(ratios)]
                try:
                    mean64 = reduce_dynamic(run).means[0]
                except ValueError:
                    mean64 = np.mean(finite) if len(finite) else np.inf
                role = 'DS' if mean64 < 5 else 'IC'
                key = run.sha256
                if key not in self.runs:
                    self.runs[key] = CompositionRun(key, str(Path(path).resolve()), run, role)
                else:
                    self.runs[key].path = str(Path(path).resolve())
                    self.runs[key].data = run
            except (ValueError, OSError) as error:
                errors.append((str(path), str(error)))
        self.propose_pairs()
        return errors

    def propose_pairs(self):
        old = {p.ic: p for p in self.pairs if p.ic in self.runs and self.runs[p.ic].role == 'IC'}
        used = set()
        pairs = []
        for run in self.runs.values():
            if run.role != 'IC':
                continue
            pair = old.get(run.id, Pair(name_key(run.data.file_name), run.id))
            if not pair.confirmed or pair.ds not in self.runs or (pair.ds and self.runs[pair.ds].role != 'DS'):
                pair.ds, pair.confirmed = None, False
            if pair.ds in used:
                pair.ds, pair.confirmed = None, False
            if pair.ds is None:
                matches = [r for r in self.runs.values() if r.role == 'DS' and _matching_runs(run, r)]
                if len(matches) == 1 and matches[0].id not in used:
                    same_ic = [r for r in self.runs.values() if r.role == 'IC' and _matching_runs(r, matches[0])]
                    if len(same_ic) == 1:
                        pair.ds = matches[0].id
            if pair.ds:
                used.add(pair.ds)
            pairs.append(pair)
        self.pairs = pairs

    def assign(self, index, ds):
        if ds and (ds not in self.runs or self.runs[ds].role != 'DS'):
            raise ValueError('Choose a DS run')
        if ds and any(p.ds == ds for i, p in enumerate(self.pairs) if i != index):
            raise ValueError('This DS run is already assigned; unpair it first')
        self.pairs[index].ds = ds
        self.pairs[index].confirmed = False

    def set_filters(self, *, min_relative_intensity, outlier_sd):
        """Drop redundant force state when new filters accept a reviewed cycle."""
        options = {'min_relative_intensity': min_relative_intensity, 'outlier_sd': outlier_sd}
        for run in self.runs.values():
            if not any(run.forced.values()):
                continue
            try:
                _, automatic = automatic_masks(run.data, **options)
            except ValueError:
                # An invalid/insufficient run remains reviewable for correction.
                continue
            for cycle, accepted in zip(run.data.cycle_numbers, automatic, strict=True):
                if accepted:
                    run.forced.pop(str(int(cycle)), None)
        self.settings.update(options)

    def undo_mask(self, run, redo=False):
        try:
            _, automatic = automatic_masks(run.data, **{k: self.settings[k] for k in
                                           ('min_relative_intensity', 'outlier_sd')})
            included = dict(zip(map(int, run.data.cycle_numbers), map(bool, automatic), strict=True))
        except ValueError:
            included = {}
        # History records the original choice. Under wider filters an include
        # remains a manual allow instead of resurrecting a redundant force.
        run.undo_edit(redo, automatic=included)

    def summary(self, run):
        return reduce_dynamic(run.data, **{k: self.settings[k] for k in ('min_relative_intensity', 'outlier_sd')},
                              mask=run.mask, forced=run.forced)

    def result(self, pair):
        if not pair.ds:
            raise ValueError('Choose a DS run and confirm this pair')
        ic, ds = self.runs[pair.ic], self.runs[pair.ds]
        options = {k: self.settings[k] for k in ('min_relative_intensity', 'outlier_sd')}
        return measure_pair(ic.data, ds.data, **options, ic_mask=ic.mask, ds_mask=ds.mask,
                            ic_forced=ic.forced, ds_forced=ds.forced)

    def results(self):
        rows = []
        for pair in self.pairs:
            try:
                rows.append((pair, self.result(pair), None))
            except (ValueError, np.linalg.LinAlgError) as error:
                rows.append((pair, None, str(error)))
        return rows

    def to_dict(self):
        return {'version': 3, 'runs': [r.to_dict() for r in self.runs.values()],
                'pairs': [asdict(p) for p in self.pairs], 'settings': self.settings,
                'spikes': self.spikes, 'spike_index': self.spike_index, 'targets': self.targets,
                'export_identities': self.export_identities}

    @classmethod
    def from_dict(cls, data):
        session = cls()
        if not data:
            return session
        if data.get('version') not in (1, 2, 3):
            raise ValueError('Unsupported Pb composition session version')
        for record in data['runs']:
            raw = record['data']
            if record['id'] in session.runs or record['role'] not in ('IC', 'DS'):
                raise ValueError('Invalid or duplicate Pb composition run')
            if set(raw['intensities']) != set(INTENSITY_COLUMNS):
                raise ValueError('Invalid Pb composition intensity columns')
            run = PhoenixPbRun(**{k: raw[k] for k in ('file_name', 'sha256', 'method_name', 'serial_number', 'analysis_filename')},
                               cycle_numbers=readonly(raw['cycle_numbers'], np.int64),
                               intensities=MappingProxyType({k: readonly(v) for k, v in raw['intensities'].items()}))
            session.runs[record['id']] = CompositionRun(record['id'], record['path'], run, record['role'],
                                                      dict(record['mask']), [dict(op) for op in record['history']],
                                                      [dict(op) for op in record.get('redo', [])],
                                                      dict(record.get('forced', {})) if data.get('version') == 3 else {})
        session.pairs = [Pair(**p) for p in data['pairs']]
        session.settings.update(data['settings'])
        session.spikes, session.spike_index = data.get('spikes', []), data.get('spike_index', -1)
        session.targets = data.get('targets', {})
        session.export_identities = data.get('export_identities', {})
        if data.get('version') == 1 or data.get('results'):
            session.migration_note = 'Stored compositions ignored. ID-TIMS Reduction calculates composition.'
        for name, positive in (('outlier_sd', True), ('min_relative_intensity', False)):
            value = session.settings[name]
            if not isinstance(value, (int, float)) or not np.isfinite(value) or value < 0 or (positive and value == 0):
                raise ValueError('Invalid Pb composition filter threshold')
        if not -1 <= session.spike_index < len(session.spikes):
            raise ValueError('Invalid Pb composition spike selection')
        for spike in session.spikes:
            load_spike(spike['data'])
        for run in session.runs.values():
            cycles = run.data.cycle_numbers
            if (len(cycles) < 2 or len(set(map(int, cycles))) != len(cycles)
                    or any(v.shape != cycles.shape or not np.all(np.isfinite(v)) for v in run.data.intensities.values())):
                raise ValueError('Invalid Pb composition cycles')
            for cycle, include in run.mask.items():
                if not isinstance(include, bool) or int(cycle) not in cycles:
                    raise ValueError('Invalid Pb composition manual mask')
            if data.get('version') == 1 and (any(run.mask.values()) or run.history or run.redo):
                try:
                    _, automatic = automatic_masks(run.data, **{k: session.settings[k] for k in
                                                   ('min_relative_intensity', 'outlier_sd')})
                    rejected = {str(int(c)) for c, keep in zip(cycles, automatic, strict=True) if not keep}
                except ValueError:
                    # Retain legacy override intent until corrected filters can
                    # resolve which includes still need an explicit override.
                    rejected = set(map(str, map(int, cycles)))
                run.forced = {key: True for key, include in run.mask.items() if include and key in rejected}
                for op in (*run.history, *run.redo):
                    if str(op['cycle']) in rejected:
                        op.update(before_forced=op['before'] is True, after_forced=op['after'] is True)
                if run.forced:
                    session.migration_note += ' Saved cycle includes restored as forced includes.'
            for cycle, include in run.forced.items():
                if not isinstance(include, bool) or int(cycle) not in cycles:
                    raise ValueError('Invalid Pb composition forced include')
            if any(include and not run.mask.get(cycle, True) for cycle, include in run.forced.items()):
                raise ValueError('Forced includes require manually allowed cycles')
            if any(run.forced.values()):
                try:
                    _, automatic = automatic_masks(run.data, **{k: session.settings[k] for k in
                                                   ('min_relative_intensity', 'outlier_sd')})
                except ValueError:
                    # Failed runs must reopen for filter correction. Publication
                    # remains blocked by the reducer until its masks are valid.
                    continue
                allowed = dict(zip(map(int, cycles), map(bool, automatic), strict=True))
                if any(include and allowed[int(cycle)] for cycle, include in run.forced.items()):
                    raise ValueError('Forced includes require automatically rejected cycles')
        used_ic, used_ds = set(), set()
        for pair in session.pairs:
            if (pair.ic not in session.runs or session.runs[pair.ic].role != 'IC' or pair.ic in used_ic
                    or (pair.ds and (pair.ds not in session.runs or session.runs[pair.ds].role != 'DS' or pair.ds in used_ds))
                    or (pair.confirmed and not pair.ds)):
                raise ValueError('Invalid Pb composition pair assignment')
            used_ic.add(pair.ic)
            if pair.ds:
                used_ds.add(pair.ds)
        return session


def run_row(name, summary):
    return [name, summary.N1, summary.N2, summary.N3, summary.mean_I208S1,
            *[float(v) for pair in zip(summary.means, summary.se_pct) for v in pair]]
