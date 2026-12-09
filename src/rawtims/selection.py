"""Versioned Pb selection policy. Only historical replay may hold split strict masks.

Public mask arrays are immutable snapshots. Editable strict columns are projections
of one private group mask; historical columns are retained only in frozen parents.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid

import numpy as np

from rawtims.branding import SELECTION_POLICY_FORMAT

POLICY = SELECTION_POLICY_FORMAT
STRICT_PAIRS = {frozenset(p) for p in ((206, 204), (204, 205), (206, 207), (207, 205), (206, 205))}


def readonly(array):
    """Bytes-backed: callers cannot re-enable writes via setflags or .base."""
    return np.frombuffer(array.tobytes(), dtype=array.dtype).reshape(array.shape)


class SelectionPolicy:
    def _init_selection(self):
        self.selection_revision = 0
        self._spike_type = None
        self._group_mask = np.ones(self.n_cycles, dtype=bool)
        self._rho_cache = None
        self.reduction_version = hashlib.sha256(('initial:'+self.run.raw.sha256).encode()).hexdigest()
        self.parent_reduction = None
        self._seal_selection()

    @property
    def values(self):
        # Historical parents expose immutable numerical snapshots as well as masks.
        return readonly(self._values) if hasattr(self, "selection_revision") and self.frozen else self._values

    @property
    def included(self):
        mask = self._included.copy()
        columns = [self.index(k) for k in self.group_keys]
        if columns and self._group_consistent_for(self.group_keys):
            mask[:, columns] = self._group_mask[:, None]
        return readonly(mask)

    @property
    def block_included(self):
        return readonly(self._block_included)

    @property
    def frozen(self):
        return not self.group_consistent()

    def _ensure_editable(self):
        if not getattr(self, '_replaying', False) and self.frozen:
            raise ValueError('Frozen legacy reduction: selection and results are unchanged. Use Unify selection to create an editable version; export only as a labelled archive.')

    def _seal_selection(self):
        if not hasattr(self, 'selection_revision'):
            return
        self.selection_revision += 1
        columns = [self.index(k) for k in self.group_keys]
        self.legacy_pending = self.frozen
        if columns and not self.frozen:
            self._group_mask = readonly(self._included[:, columns[0]])
        self._rho_cache = None

    def _copy_selection_from(self, source):
        if not np.array_equal(self.run.cycle, source.run.cycle) or self.keys != source.keys:
            raise ValueError('selection source has different row/function identities')
        self._included = source.included.copy()
        self._block_included = source.block_included.copy()
        self._seal_selection()

    def spike_evidence(self):
        if getattr(self, "_spike_type", None) is not None:
            return self._spike_type, 'contract Spike Type'
        evidence = []
        def visit(data):
            if not isinstance(data, dict):
                return
            for key, value in data.items():
                if isinstance(value, dict):
                    visit(value)
                elif any(word in str(key).lower() for word in ('spike', 'tracer')):
                    text = str(value)
                    if re.search(r'(?<!\d)2535(?!\d)', text):
                        evidence.append('2535')
                    elif re.search(r'(?<!\d)535(?!\d)', text):
                        evidence.append('535')
        visit(self.run.metadata.extra)
        visit(self.run.provenance)
        if evidence:
            return ('2535' if '2535' in evidence else '535'), 'spike/tracer metadata'
        return None, 'unknown: 202/205 conservatively strict when present'

    def set_spike_type(self, value):
        value = None if value in (None, '') else str(value)
        if value not in (None, '535', '2535'):
            raise ValueError('Spike Type must be 535 or 2535')
        if self._spike_type != value:
            self._spike_type = value
            # A newly expanded inconsistent group freezes, never unions silently.
            self._seal_selection()

    def pb_strict_keys(self):
        spike = self.spike_evidence()[0]
        # Function identities are stable until a reprocessing derivation. Cache
        # isotope parsing, while checking live tracer and mapping evidence.
        signature = (id(self.functions), spike,
                     tuple((r, m.key) for r, m in self.mapping.ratios.items()) if self.mapping else ())
        cached = getattr(self, '_strict_key_cache', None)
        if cached is not None and cached[0] == signature:
            return list(cached[1])
        pairs = set(STRICT_PAIRS)
        if spike != '535':
            pairs.add(frozenset((202, 205)))
        keys = []
        for f in self.functions:
            pair = frozenset((f.numerator_mass, f.denominator_mass))
            pure_pb = all(re.fullmatch(r'(?:Pb)?\d{3}(?:Pb)?', str(species)) for species in (f.numerator, f.denominator))
            if f.is_ratio and pure_pb and pair in pairs:
                keys.append(f.key)
        # Mapping also identifies otherwise opaque instrument function names.
        if self.mapping is not None:
            for ratio, entry in self.mapping.ratios.items():
                masses = re.findall(r'\d{3}', ratio)
                if frozenset(map(int, masses)) in pairs:
                    keys.append(entry.key)
        keys = tuple(dict.fromkeys(keys))
        self._strict_key_cache = (signature, keys)
        return list(keys)

    def apply_selection(self, cells, include, *, provenance):
        """Apply and record one atomic selection operation."""
        return self._apply_selection(cells, include, provenance=provenance, record=True)

    def _apply_selection(self, cells, include, *, provenance, record=False):
        """Single cell-selection write operation; strict targets expand atomically.

        `cells` are (stable row position, function column) pairs. Historical
        replay is private to the loader and preserves exact archival effects.
        """
        self._ensure_editable()
        cells = set((int(row), int(col)) for row, col in cells)
        self._rows(row for row, col in cells)
        if any(not 0 <= col < len(self.functions) for row, col in cells):
            raise IndexError('function column out of range')
        group = {self.index(k) for k in self.group_keys}
        if not self._replaying:
            rows = {row for row, col in cells if col in group}
            cells.update((row, col) for row in rows for col in group)
        changed = sorted((row, col) for row, col in cells if self._included[row, col] != include)
        for row, col in changed:
            self._included[row, col] = include
        self._seal_selection()
        changed = [[int(row), self.functions[col].key] for row, col in changed]
        if record:
            return self._push({'op': 'selection', 'cells': [[r, self.functions[c].key] for r,c in sorted(cells)],
                               'include': bool(include), 'provenance': provenance, 'changed': changed})
        return changed

    def selection_provenance(self):
        keys = list(dict.fromkeys([*self.group_keys, *(self.mapping.function_keys if self.mapping else self.ratio_keys)]))
        masks = {}
        for k in keys:
            values = self.column(k)
            mask = self.included_for(k) & np.isfinite(values)
            if self.settings.stat_mode == 'geometric':
                mask &= values > 0
            masks[k] = mask
        def digest(mask):
            # Include acquisition identity and row positions (cycle labels may repeat).
            rows = np.flatnonzero(mask).tolist()
            return hashlib.sha256(json.dumps([self.run.raw.sha256, rows], separators=(',', ':')).encode()).hexdigest()
        def orientation(key):
            f = self.function(key)
            if f.numerator_mass is not None and f.denominator_mass is not None:
                return [f.numerator_mass, f.denominator_mass]
            if self.mapping:
                for ratio, entry in self.mapping.ratios.items():
                    if entry.key == key:
                        masses = list(map(int, re.findall(r'\d{3}', ratio)))
                        return masses[::-1] if entry.inverted else masses
            return [None, None]
        members = {k: {'n': int(m.sum()), 'retained_rows_sha256': digest(m),
                       'orientation': orientation(k)}
                   for k, m in masks.items()}
        group = self.group_keys
        loose = [k for k in keys if k not in group]
        mismatch = any(not np.array_equal(masks[a], masks[b]) for i, a in enumerate(keys) for b in keys[i+1:] if a in loose or b in loose)
        return {'policy': POLICY, 'strict_members': group, 'strict_consistent': not self.frozen,
                'loose_mismatch': mismatch, 'spike_type': self.spike_evidence()[0], 'spike_evidence': self.spike_evidence()[1],
                'groups': {'strict': group, **{k: [k] for k in loose}}, 'members': members,
                'pair_overlap_n': {a+'|'+b: int((masks[a] & masks[b]).sum()) for i, a in enumerate(keys) for b in keys[i+1:]},
                'statistics': self.settings.stat_mode, 'se': 'empirical 1SE',
                'rho': 'empirical overlap Pearson; mixed-mask mean covariance is approximate; temporal/systematic covariance excluded',
                'revision': self.history_count, 'reduction_version': self.reduction_version, 'parent': self.parent_reduction}

    def correlation_matrix(self):
        """All empirical Pearson pairs, one centered cross-product per revision.

        Pairwise sums re-center on each overlap without a Python pair loop.
        Undefined pairs stay NaN. This is not a modelled mean covariance matrix.
        """
        signature = (self.selection_revision, self.settings.stat_mode, self.values.tobytes(), self.invalid.tobytes(), tuple(self.group_keys))
        if self._rho_cache is not None and self._rho_cache[0] == signature:
            return self._rho_cache[1]
        keys = list(dict.fromkeys([*(self.mapping.function_keys if self.mapping else []), *self.ratio_keys]))
        columns = [self.index(k) for k in keys]
        values = self.values[:, columns].copy()
        masks = self.effective[:, columns] & np.isfinite(values)
        if self.settings.stat_mode == 'geometric':
            masks &= values > 0
            with np.errstate(invalid='ignore', divide='ignore'):
                values = np.log(values)
        n = masks.sum(axis=0)
        m = masks.astype(float)
        centers = np.divide(np.where(masks, values, 0).sum(axis=0), n, out=np.zeros(len(keys)), where=n>0)
        x = np.where(masks, values-centers, 0)
        overlap = m.T @ m
        sums = x.T @ m
        squares = (x*x).T @ m
        cross = x.T @ x
        with np.errstate(divide='ignore', invalid='ignore'):
            centered = cross - sums*sums.T/overlap
            var = squares - sums*sums/overlap
            rho = centered / np.sqrt(var*var.T)
        rho[(overlap < 3) | ~np.isfinite(rho)] = np.nan
        # Bound only floating-point roundoff in Pearson's normalized dot product.
        if np.any(np.abs(rho[np.isfinite(rho)]) > 1+1e-10):
            raise ValueError('Invalid empirical Pearson correlation')
        rho = np.clip(rho, -1, 1)
        result = {'keys': tuple(keys), 'rho': readonly(rho), 'n': readonly(n), 'overlap': readonly(overlap.astype(int)),
                  'mismatch': readonly((m.T @ m != n[:, None]) | (m.T @ m != n[None, :]))}
        self._rho_cache = (signature, result)
        return result

    def unify_preview(self):
        columns = [self.index(k) for k in self.group_keys]
        union = self._included[:, columns].all(axis=1) if columns else np.ones(self.n_cycles, dtype=bool)
        before = self._included.copy()
        revision, rho_cache, group_mask = self.selection_revision, self._rho_cache, self._group_mask
        def snapshot():
            return {'ratios': {k: {'n': self.stats(k).n_used, 'mean': self.stats(k).mean if np.isfinite(self.stats(k).mean) else None,
                                   '2SE': 2*self.stats(k).se if np.isfinite(self.stats(k).se) else None} for k in self.group_keys},
                    'rho': [[float(r) if np.isfinite(r) else None for r in row] for row in self.correlation_matrix()['rho']], 'rho_keys': list(self.correlation_matrix()['keys'])}
        old = snapshot()
        try:
            self._included[:, columns] = union[:, None]
            self._seal_selection()
            new = snapshot()
        finally:
            self._included = before
            self._seal_selection()
            self.selection_revision, self._rho_cache, self._group_mask = revision, rho_cache, group_mask
        return {'before': old, 'after': new, 'newly_rejected_rows': {k: np.flatnonzero(before[:, self.index(k)] & ~union).tolist() for k in self.group_keys}}

    def unify_selection(self, *, version=None, parent=None):
        preview = self.unify_preview()
        for key, after in preview['after']['ratios'].items():
            if preview['before']['ratios'][key]['n'] >= 3 and after['n'] < 3:
                raise ValueError('Unify selection would leave fewer than three cycles; archive remains frozen')
        self.remember_legacy_masks()
        before = self._included.copy()
        columns = [self.index(k) for k in self.group_keys]
        rows = np.flatnonzero(~before[:, columns].all(axis=1)) if columns else []
        # Migration is the only allowed transition out of a frozen parent.
        was_replaying = self._replaying
        self._replaying = True
        try:
            self._apply_selection([(int(r), c) for r in rows for c in columns], False, provenance='explicit migration', record=False)
        finally:
            self._replaying = was_replaying
        parent_parent = self.parent_reduction
        self.parent_reduction = parent or self.reduction_version
        self.reduction_version = version or str(uuid.uuid4())
        return self._push({'op': 'unify_selection', 'parent': self.parent_reduction, 'parent_parent': parent_parent, 'version': self.reduction_version,
                           'before_masks': before.tolist(), 'after_masks': self._included.tolist(), 'preview': preview})
