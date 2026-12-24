# Use filament

!!! abstract "In short"
    Open acquisitions, inspect cycles, preview mask changes, check corrections and
    export the accepted ratios. Save a session to keep review decisions reproducible.

## Import

Use **Open** or drag acquisitions onto the window. The app groups Pb and U runs
into fractions; check the pairing before export. The centre card header selects the
current fraction and run. The main workspace has ratio, intensity and table views.

Screenshots show only the bundled synthetic ET2535 Pb acquisition. A Pb-only
example is intentionally incomplete for a full Pb–U hand-off.

## Review

Inspect time series and block statistics together. Click cycles to change masks;
use undo/redo to revisit decisions. The inspector shows statistics, rules,
corrections and exports. **Focus** gives the plots more room.

The three cards start at the same top edge. Collapse the workflow rail from its
bottom button and unfold it with the narrow handle. The inspector header keeps
version/update and your name or **Sign in** at the top right. These controls stay
available in collapsed panels, Focus, maximised plots and Pb composition. Offline
and expired sign-ins are shown explicitly; clicking the account opens the
existing Database connection window. Cancelling it preserves the connection, settings and displayed account
state. The Database menu and Export Connect… routes remain available.

![Synthetic ratio plots and block statistics](images/review-1440x900-light.webp)

Switch to **Table** to inspect individual cycle values. Statistics use the current
accepted cycles; keep the error convention and mask strategy visible when comparing
with an earlier reduction.

![Cycle table](images/table-1440x900-light.webp)

## Preview rules

Choose a sigma or repeated Chauvenet rule, then **Preview**. Inspect flagged cycles
and before/after statistics before **Apply**. Per-ratio rejection and the union of
rejections answer different questions; decide deliberately before exporting
correlations. See [outlier rejection](outliers.md) and [means and errors](means-errors.md).

![Rule preview controls](images/rules-1440x900-light.webp)

## Correct and export

Review mapping and reduction parameters in the correction pages. Baselines, Daly
dead time, gain and U oxide correction depend on the acquisition route; the
[walkthrough](walkthrough.md) explains the assumptions. Save the session before
exporting so masks and parameters can be reviewed later.

**Export** offers review tables, cycle data, clipboard output and the
`idtims-fractions/1` hand-off. Confirm fraction setup and missing fields before
sending accepted ratios to ID-TIMS Reduction. The downstream app applies tracer,
blank, initial Pb and age corrections.

![Export inspector](images/export-1440x900-light.webp)

## Pb composition in 0.7.1

**Mode → Pb composition** reviews paired unspiked (IC) and 207Pb–204Pb
double-spiked (DS) Phoenix runs. Confirm IC and DS roles, check intensity and
2 SD outlier filters, exclude accepted cycles or re-include rejected cycles,
and inspect run-level QC statistics (six measured ratios, 1σ %SE, counts
`N1`–`N3`, and mean 208Pb intensity). filament does not select spikes, run unmixing, or combine
compositions. Export a `filament-pb-ratios/1` file for offline hand-off, or
publish both originals, masks, and run means to upbdb as a versioned **Pb ratio
revision** with explicit preview and saved retries. Open those ratio revisions
(or the offline export) in
[ID-TIMS Reduction](https://duserzym.github.io/IDTIMS_UPbRPy/guide.html#pb-composition)
to confirm the DS74 spike version, calculate and optionally combine
compositions, and publish the composition revision. Follow the
[full composition workflow](pb-composition.md) for equations, limits, and units.
