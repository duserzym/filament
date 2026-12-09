# Shared mask ownership and history

`Analysis` owns its resolved `ElementMapping`. A new standalone analysis starts
with `propose_mapping`; the workspace supplies remembered mappings and user edits
through `Analysis.set_mapping`. Pb and U analyses never share flags.

`group_keys` contains the strict Pb policy members described below; for U it
contains the mapped function keys, actual oxide input keys and derived outputs. Cycle operations expand addressed group keys
before recording their targets and changed cells. Block flags already apply to
the entire run. Free functions retain their own flags. Validity is combined across
the group when computing its effective mask, without recording a user rejection.

A mapping change records the old and new mapping and each adopted flag in one
history operation. Newly mapped functions adopt the previous group's selection;
leaving functions keep their flags. Undo and redo restore both mapping and flags.
The workspace follows the analysis's mapping after undo/redo.

Replay uses recorded targets, without expansion under today's mapping. This is
necessary both for exact history reconstruction and for loading old sessions:
a saved per-ratio selection must not be changed by opening it. Saved mappings
are bound through private `_restore_mapping`, which does not adopt or record flags.
`group_consistent()` checks selection flags; inconsistent restored selections
remain legacy until the user explicitly accepts the union of rejections.

## Enforced Pb policy (`filament-strict/1`)

`selection.SelectionPolicy` owns a private revisioned strict mask. `included`,
`included_for` and block include arrays expose immutable snapshots; strict
columns are projections of the group mask. `apply_selection` validates row and
function identities, expands strict targets atomically, records provenance and
invalidates the correlation cache. Manual edits and rule application enter this
operation. Block flags remain one flag per acquisition block. Reset, mapping,
reprocessing, undo and redo seal a new revision and re-evaluate the invariant.
History restoration alone can reconstruct exact split historical effects; its
final state is frozen if strict flags differ. Frozen edits and rules are rejected.

Membership is based on exact Pb isotope species (bare masses or Pb labels), plus
resolved contract mappings for opaque names. This includes detector duplicates
and inverse views independently of mapping. Contaminant/raw diagnostic beam
ratios are not treated as duplicate Pb ratios unless explicitly mapped. Strict:
A,E,B,D,C; G joins for contract Spike Type 2535, then recognized spike/tracer
metadata. Unknown type plus G is conservatively strict; explicit 535 leaves G
loose. F and other diagnostic/unmapped functions are loose. Pb free-function
SYNCH never expands an independent loose edit. U grouping is unchanged.

Rules evaluate per-ratio flags from one pre-edit snapshot and apply the strict
union once, with final minimum-n checks. Legacy `per_ratio=True` is rejected for
strict members; the GUI legacy mode is removed. The public API has no writable
include arrays. Exact historical replay is private to restoration; it never runs
a filter again. Frozen archive masks are not silently unioned. Migration previews
both states and records a child/parent version, before/after masks and measured
statistics; undo/redo preserve exact parent/child selections.

Every ordinary fraction, clipboard, cycle and database publication boundary
checks the strict invariant. The CLI now defaults to refusal; only explicitly
labelled archive publication may carry inconsistent strict masks. The all-Pb
`shared` flag is computed independently from all exported effective masks.
Clarification 12 defines engine-derived strict/loose flags and retained-row hashes,
group n and pair overlap n. Old fields stay optional/unknown. DS74 code and wire
schema are unchanged.

Empirical correlations use one centered cross-product with pairwise overlap sums
and squares to re-center each pair. Cache identity includes selection revision,
statistics mode, data/invalid bytes and group membership; undefined pairs stay
NaN/missing. Rendering is independent of contract completeness and refreshes in
`_after_edit`. Expected/modelled noise is never substituted for measured rho.
