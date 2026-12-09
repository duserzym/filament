# Shared cycle selection

filament enforces one shared cycle selection across the linked Pb ratios (`filament-strict/1`). This is a deliberate upgrade over Tripoli, which lets each ratio keep its own cycles. Enforcement lives in the engine (`rawtims.selection`), not as a dismissible warning: editable state cannot split the strict group.

## Policy membership and spike recognition

- **Strict Pb group:** `206Pb/204Pb`, `204Pb/205Pb`, `206Pb/207Pb`, `207Pb/205Pb`, and `206Pb/205Pb` share one revisioned effective cycle selection per Pb acquisition. Inverse views (`204/206`, `207/206`, `205/204`) and detector duplicate views inherit membership independently of mapping.
- **`202Pb/205Pb` on 2535 runs:** `202Pb/205Pb` joins the strict group on 2535-spike runs (making six ratios). filament checks the fraction's contract **Spike Type** first, then spike/tracer metadata in the run. If the spike type is unknown and `202Pb/205Pb` is present, filament conservatively treats `202Pb/205Pb` as strict. An explicit `535` spike type leaves `202Pb/205Pb` loose. Select the fraction, open **Export**, scroll to **Fraction**, and choose `535` in **Spike Type**.
- **Loose ratios:** `208Pb/205Pb`, `202Pb/205Pb` on explicit `535` runs, and diagnostic/unmapped ratios not explicitly mapped to strict members stay independently selectable. When a loose ratio's mask differs from another ratio's mask, measured `rho` is computed on the overlapping cycles kept by both ratios, marked `*` in the matrix, and flagged in the hand-off. Combining overlap `rho` with separate marginal errors is an approximation for mean covariance and is not guaranteed to be jointly PSD.
- **Unchanged systems:** U runs (oxide-corrected `238/235`, `233/235`, `238/233` and their oxide inputs) and DS74 common-Pb runs keep their existing shared selection unchanged. Pb and U remain separate acquisitions.

## Scientific rationale (synthetic numbers)

Cycle by cycle, `206/204 × 204/205 = 206/205` and `206/207 × 207/205 = 206/205` because these ratios are formed from the same Daly beams. ID-TIMS reads `206/205` directly and uses the errors of `204/205` and `207/205` to infer how `206/205` covaries with `204/206` and `207/206`. If these ratios keep different cycles, the inferred covariances—and therefore date uncertainties—are wrong.

In a synthetic test of 3,000 simulated runs of 228 cycles:

- Measured `rho` is about −0.97 between `206/204` and `204/205`, and about −0.57 between `206/207` and `207/205`.
- When `206/204` dropped cycles that `204/205` kept, the propagated product (`206/205`) 2SE computed from exported `rho` was 37.6 % smaller (23 random cycles dropped) and about 49 % smaller (the cycles a per-ratio Tripoli 2σ filter drops) than an overlap-weighted covariance diagnostic, at the median. This diagnostic is not a calibrated post-selection error.
- Enforcing the two pairs separately is not enough: selection-induced pair-minus-`206/205` gap changes have 5th–95th percentile ranges of −173.5 to +112.2 ppm and −148.2 to +145.2 ppm, respectively, so all five share one selection.

Shared selection preserves cycle pairing. It does not remove temporal, interpolation, or systematic uncertainty, nor does it force nonlinear products of arithmetic means to equal `206/205` identically.

## Filters, cost, and UI feedback

- **Per-ratio detection, group-wide application:** Tripoli 2σ, Chauvenet (legacy and Java), kσ, and expected-noise rules keep their per-ratio detection predicates unchanged, evaluated from one pre-edit snapshot. Any flag in a strict-group ratio rejects that cycle across the entire strict group once, subject to the minimum-`n` guard. The old **Per-ratio masks (legacy)** option is removed. Loose ratios remain independently editable, and block toggles still apply to the whole acquisition.
- **False-rejection cost and 4σ default:** On clean synthetic runs with known illustrative noise (228 cycles, 3,000 runs; not an instrument calibration), Tripoli 2σ across the five strict ratios discards about 15.7 % of good cycles, whereas expected-noise 4σ discards about 0.08 cycle per run (≈0.03 %). Expected-noise 4σ is therefore the default whenever verified raw inputs allow it; **Legacy 2σ (one pass)** and **Legacy Chauvenet (repeated)** stay available in **Rules** with a before/after preview of cycles lost.
- **Live evidence and refusal:** A live **Measured rho** matrix sits beside the ratio summary (`●` strict group, `○` loose, `*` mismatch: overlap `rho`) and updates on every edit; modelled covariance, if shown, is labelled separately and never replaces empirical `rho`. **Distributions** lists the focused ratio's correlations with marginal `n` and overlap `n`. Any attempt to split the strict group is refused with an explanation (`docs/help/selection-blocked.md`), and the filtering page keeps the `"Why can't I pick cycles separately?"` helper (`docs/help/shared-selection.md`) available.

## Legacy projects, frozen state, and hand-off

- **Opening old sessions and Tripoli `.trip` files:** If the strict group already shares one selection, the project opens as normal editable work with any loose mismatches preserved and flagged. Otherwise, it opens **FROZEN**: stored numbers and selections stay unchanged, no filter re-runs, and nothing is silently merged. Ordinary hand-off, clipboard, cycle, and current-revision database exports refuse frozen reductions; export is limited to an explicitly labelled `per_ratio` archive (`Selection Archive`, `--archive-per-ratio`).
- **Unify selection:** **Unify selection…** previews before/after values (newly rejected cycles, `n`, means, `2SE`, and `rho`) and creates a new reduction version applying the strict-group rejection union while keeping loose masks intact and preserving the link to the frozen parent. Undo returns to the frozen parent; Redo restores the child.
- **Hand-off (contract clarification 12):** `Pb Cycle Selection` retains its original meaning (`shared` only when every exported Pb effective mask matches, `per_ratio` otherwise; missing = unknown). New optional columns are `Pb Selection Policy` (`filament-strict/1`), `Pb Strict Group Consistent`, `Pb Loose Selection Mismatch`, `Pb Selection Provenance` (JSON with groups, orientations, retained-row SHA-256 hashes, per-group `n`, pair overlap `n`, statistics/1SE basis, revision, and version/parent), and `Selection Archive`. All flags and hashes are derived by the engine at export. ID-TIMS validates new-policy rows, refuses inconsistent strict groups or archives, and propagates measured `202Pb/205Pb` covariance into the common-Pb fraction (`FPb`) on 2535 runs.
