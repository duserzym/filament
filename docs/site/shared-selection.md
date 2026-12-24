# Shared cycle selection

!!! abstract "In short"
    filament enforces one shared cycle selection across the five linked Pb ratios—and `202Pb/205Pb` on 2535-spike runs. This is a deliberate upgrade over Tripoli, which lets each ratio keep its own cycles and can break the covariances ID-TIMS needs for accurate date uncertainties.

## A deliberate upgrade over Tripoli

Tripoli lets you reject cycles independently in each ratio. That feels convenient, but it breaks the mathematical link between Pb ratios measured from the same Daly beams.

filament replaces per-ratio editing on linked Pb ratios with one shared selection enforced by the engine. It is not a warning you can click past: the engine makes splitting the strict group impossible. You can still edit loose ratios on their own.

## Which ratios share a selection

### The strict Pb group

Within each Pb acquisition, these five ratios always share one cycle selection:

- `206Pb/204Pb`
- `204Pb/205Pb`
- `206Pb/207Pb`
- `207Pb/205Pb`
- `206Pb/205Pb`

Inverse views (`204/206`, `207/206`, `205/204`) and duplicate detector views count as the same ratios and follow the same selection.

### `202Pb/205Pb` on 2535 runs

On 2535-spike runs, `202Pb/205Pb` joins the strict group, making six shared ratios.

filament checks for a 2535 spike in this order:

1. The fraction's **Spike Type** setting (`2535` or `535`).
2. Spike or tracer fields in run metadata/provenance containing a `2535` or `535` token (conflicting metadata favors `2535`).
3. If the spike type is unknown and `202Pb/205Pb` is present, filament conservatively treats `202Pb/205Pb` as strict.

To edit `202Pb/205Pb` independently on a 535 run, select the fraction, open **Export**, scroll to **Fraction**, and choose `535` in **Spike Type**.

### Loose ratios and the mismatch flag

These ratios stay **loose** and can keep their own cycle selections:

- `208Pb/205Pb`
- `202Pb/205Pb` on explicit `535` runs
- Diagnostic ratios (unless explicitly mapped to a strict member)

When a loose ratio keeps different cycles from another ratio, filament computes their measured correlation (`rho`) from the overlapping cycles kept by both ratios. That cell gets a `*` marker in the live matrix to show that the selections differ and that mean covariance is approximate. The hand-off table also records a loose-mismatch flag.

### U and DS74 runs

U runs (oxide-corrected `238/235`, `233/235`, `238/233`) and DS74 common-Pb runs keep their existing shared selection, unchanged. Pb and U remain separate acquisitions.

## Why shared selection matters

Cycle by cycle, the linked Pb ratios obey two exact identities because they come from the same Daly beams:

\[
\frac{206\text{Pb}}{204\text{Pb}} \times \frac{204\text{Pb}}{205\text{Pb}} = \frac{206\text{Pb}}{205\text{Pb}},
\qquad
\frac{206\text{Pb}}{207\text{Pb}} \times \frac{207\text{Pb}}{205\text{Pb}} = \frac{206\text{Pb}}{205\text{Pb}}.
\]

ID-TIMS reads `206/205` directly and uses the errors of `204/205` and `207/205` to infer how `206/205` covaries with `204/206` and `207/206`. If those ratios keep different cycles, the inferred covariances—and therefore your date uncertainties—are wrong.

A synthetic test of **3,000 simulated runs** of **228 cycles** compares propagated product `2SE` from exported overlap `rho` with an overlap-weighted covariance diagnostic. The diagnostic is not a calibrated post-selection error:

- Measured `rho` between `206/204` and `204/205` is about **−0.97**; between `206/207` and `207/205` it is about **−0.57**.
- When `206/204` dropped **23** random cycles that `204/205` kept, the propagated product (`206/205`) `2SE` calculated from the exported `rho` was, at the median, **37.6 % smaller** than that diagnostic.
- When `206/204` dropped the cycles a per-ratio Tripoli **2σ** filter rejects while `204/205` kept them, the product `2SE` was about **49 % smaller** than that diagnostic (median).

Locking the two pairs separately is still not enough. Without tying both pairs to `206/205`, selection-induced pair-minus-`206/205` gap changes had 5th–95th percentile ranges of **−173.5 to +112.2 ppm** and **−148.2 to +145.2 ppm**, respectively. Putting all five ratios (or six on 2535 runs) on one selection keeps the cycle population consistent; products of arithmetic means need not equal the mean of cyclewise products.

## How outlier filters behave now

Tripoli **2σ**, **Chauvenet** (legacy and Java), **kσ**, and the **expected-noise** rules still **detect** outliers ratio by ratio, unchanged. The difference is how rejections are applied:

- Any flag in a strict-group ratio removes that cycle from the entire strict group, applied once, subject to the minimum-`n` guard.
- The old **Per-ratio masks (legacy)** option is gone.
- Loose ratios keep their own independent rejections.

Sharing rejections across five ratios changes the false-rejection cost of aggressive filters. On clean synthetic runs with known illustrative noise (**228 cycles**, **3,000 runs**; not an instrument calibration):

| Filter applied across the five strict ratios | Clean cycles discarded |
|---|---:|
| Tripoli 2σ | about 15.7 % |
| Expected-noise 4σ (default) | about 0.08 cycle per run (≈0.03 %) |

Because Tripoli 2σ throws away about **15.7 %** of good cycles under shared selection, the **expected-noise 4σ** filter remains the default whenever the raw data support it. **Legacy 2σ (one pass)** and **Legacy Chauvenet (repeated)** stay available in **Rules**, and **Preview** shows exactly how many cycles you will lose before you click **Apply**.

## Reading the live rho matrix and helper

A live **Measured rho** matrix sits beside the ratio summary and updates on every edit:

- `●` marks strict-group ratios.
- `○` marks loose ratios.
- `*` marks a pair with unequal selections, where `rho` uses only the overlapping cycles and mean covariance is approximate.

Modelled covariance, when shown, is labelled separately and never replaces measured `rho`. In the **Distributions** view, filament lists the focused ratio's correlations alongside both marginal `n` and overlap `n`.

![Live ratio summary and measured rho matrix showing strict group markers and a loose mismatch](images/shared-selection-matrix.png)

If an action would split the strict group, filament refuses it with a clear message. Click **ⓘ** (tooltip: **"Why can't I pick cycles separately?"**) on the filtering page at any time to open a short summary of the rule.

![In-app helper explaining why strict Pb ratios share one cycle selection](images/shared-selection-helper.png)

## Opening old projects and Tripoli `.trip` files

Tripoli imports check the exact source workbook's cycle values. The per-cycle `Alpha` diagnostic alone may be negative in the workbook and zero in the project: Tripoli cannot preserve negative diagnostic values because it uses their sign for rejection. The workbook's Alpha is retained, zero does not reject a cycle, and the import history notes the unavailable rejection sign. All other values and row correspondence remain checked as before, including isotope and oxide-corrected ratios.

When you open an older filament session or a Tripoli `.trip` file:

- **Strict group already matches:** the project opens as normal editable work. Any loose mismatches stay as saved and are flagged.
- **Strict group has different selections:** the project opens **FROZEN**. Existing numbers stay unchanged, no filter re-runs, and nothing is silently merged. You can export a frozen run only as a labelled archive.

To bring a frozen project into editable work, click **Unify selection…**:

1. Review the before/after preview: newly rejected cycles, `n`, means, `2SE`, and `rho`.
2. Confirm to create a new reduction version linked to the frozen original.
3. Press **Undo** (undoing any later edits first) to return to the frozen original.

## Age-engine hand-off columns

Contract `idtims-fractions/1` (clarification 12) keeps `Pb Cycle Selection` with its original meaning (`shared` only when every exported Pb mask matches, `per_ratio` otherwise) and adds optional columns for policy `filament-strict/1`:

| Column | Meaning |
|---|---|
| `Pb Selection Policy` | Versioned policy identifier (`filament-strict/1`). |
| `Pb Strict Group Consistent` | Engine-derived `true` or `false` (missing means unknown). |
| `Pb Loose Selection Mismatch` | Engine-derived `true` or `false` when a loose ratio's selection differs (missing means unknown). |
| `Pb Selection Provenance` | JSON recording groups, orientations, retained-row SHA-256 hashes, per-group `n`, pair overlap `n`, statistics/1SE basis, revision, and reduction version/parent. |
| `Selection Archive` | Explicit label for frozen `per_ratio` archive exports. |

ID-TIMS checks these columns on import. It refuses new-policy rows whose strict group is inconsistent, and on 2535 runs it carries measured `202Pb/205Pb` covariance into the common-Pb fraction (`FPb`).

**In filament:** `rawtims.selection`, `rawtims.analysis`, `rawtims.fractions`, `rawtims.contract`. **In IDTIMS_UPbRPy:** `selection_policy`, `fractions`, `uncertainty`.
