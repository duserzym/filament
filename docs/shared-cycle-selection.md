# Why one cycle selection?

Within each Pb run, 206/204, 204/205, 206/207, 207/205 and 206/205 share one
accepted-cycle selection. Inverse and duplicate views share it too. Measured
202/205 joins this strict group for a 2535 spike. If spike type is unknown and
202/205 is present, it is included conservatively. Set Spike Type to 535 when
that is the known tracer: its 202/205 is then loose.

These ratios reuse isotope signals, so their measurement errors move together.
The shared selection preserves cycle pairing. It does not remove temporal,
interpolation or systematic uncertainty, or guarantee exact agreement between
nonlinear products of arithmetic means.

208/205, non-2535 202/205 and other diagnostic ratios may keep independent
selections. The measured correlation uses the cycles kept in both ratios.
A loose mismatch is marked with an asterisk in the matrix and recorded in the
hand-off. Hover over the matrix for marginal n and pair overlap n; Distributions
also lists these beside the focused ratio's correlations. Combining overlap rho
with separate marginal errors approximates mean covariance.

Clicking, box selection or applying a rule to a strict member changes the whole
strict group. Rejecting a block changes the whole acquisition. Rule detection
still works per ratio: any strict member's flag rejects that cycle throughout
the group, from one snapshot. Preview shows cycles lost and the minimum-n guard
prevents an unusably small result. Expected 4σ is the default when its inputs
are available. Undo restores the previous selection. Loose ratios can be edited
independently. U oxide inputs and outputs retain their shared-mask protection;
Pb and U are separate acquisitions.

Old projects with a shared strict selection remain editable, including any
flagged loose mismatches. Projects with split strict selections open **FROZEN**:
measurements and recorded selections are preserved, and ordinary export is
blocked. **Unify selection…** shows before/after n, means, 2SE, rho and newly
rejected rows. Accepting creates a new reduction version referencing the frozen
parent; undo returns to it. An explicit labelled `per_ratio` archive can preserve
the original state, but it cannot be made current or reduced as a new-policy
ID-TIMS hand-off.
