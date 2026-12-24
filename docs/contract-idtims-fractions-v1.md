# Contract `idtims-fractions/1`: measured ratios from raw-data review to reduction

Status: **agreed** on 2026-11-14 between the raw-data app (filament, writer) and the ID-TIMS
reduction app (IDTIMS_UPbRPy, reader). Clarifications 1 to 8 were agreed the same day. They add
optional columns (`U Oxide Formula`, `Pb Mean Statistic`, `U Mean Statistic`, `Pb Cycle Selection`,
`U Cycle Selection`) and change no existing
column or meaning, so the version stays /1. The same text is kept in both repositories as
`docs/contract-idtims-fractions-v1.md`. This CSV text is the contract. Any class either side ships
to read or write it is an implementation.

Clarification 9 (2026-11-18): optional reduction-parameter provenance columns
below preserve `/1`. Existing columns, units and sigma levels are unchanged.

Clarification 10 (2026-11-20): optional database-link and chemistry-summary columns
below preserve `/1`. Existing columns, units and sigma levels are unchanged.

Clarification 11 (2026-12-08): optional expected-noise filtering and distribution
provenance columns below preserve `/1`. Accepted means, empirical 1σ %SE, measured
correlations, existing columns and units retain their meanings.

## Purpose

Each row is one measured fraction, or one block of it (see "Rows and merging"). It holds the
fraction's measured isotope ratios with 1σ % errors, plus its identity and provenance. These are
the ratios before fractionation correction. The file goes from raw-data review to reduction.

This is also the format a person types or pastes from Tripoli, so manual entry and CSV import use
it too.

## File

- CSV, UTF-8 (a BOM is tolerated on read), comma separator, one header row, `.` decimal point, no
  comment lines.
- Suggested file name: `<anything>.fractions.csv`. Readers must not depend on the name.
- Numbers are written as the shortest text that reads back to the same float (Python `repr`), never
  rounded for display. Readers parse them as IEEE doubles.
- The writer ends lines with `\n`; readers accept both `\n` and `\r\n`.
- An empty cell means missing.
- Unknown extra columns are allowed. Readers ignore them and keep them on re-export.
- Column order is free. Column names are exact; case and spacing matter.

## Versioning

- Column `Contract` appears on every row with the value `idtims-fractions/1`.
- Adding an optional column does not change the version. Renaming or removing a column, or changing
  its meaning, unit or sigma level, makes `idtims-fractions/2`.
- Readers reject a major version they do not know, with a clear message.
- Files without a `Contract` column are read as legacy CSVs (see "Legacy").

## Rows and merging

- `Fraction ID` is unique within one file.
- A row may carry only the Pb block, only the U block, or both. Pb and U are separate acquisitions,
  and the writer pairs them by the user-set `Fraction ID`.
- The reader merges rows that share a `Fraction ID` across several files. If two files give
  different non-empty values for the same column, that is an error naming the fraction, the column
  and both files.
- A fraction can be reduced only once both blocks are present.

## Columns

### Identity

The writer fills what it knows; the reduction app lets the user complete the rest.

| Column | Req | Meaning |
|---|---|---|
| `Contract` | yes | `idtims-fractions/1` |
| `Fraction ID` | yes | Fraction label, e.g. `z1` |
| `Sample` | no | Sample name, e.g. `SYN-1` |
| `Beaker` | no | Dissolution beaker or capsule (BSU sheet "Barrel number"), e.g. `K1`, `B1677` |
| `Source Mount` | no | LA-ICP-MS mount name |
| `Source Grain` | no | LA-ICP-MS grain the fraction was plucked from (grainatlas / UPbDB label) |
| `Source Spot` | no | LA-ICP-MS spot on that grain |
| `Aliquot` | no | Free label for grouping fractions |

Database identifiers and the chemistry summary are optional columns (clarification 10, below).

### Analysis setup

These columns are optional for the writer; the reduction app asks for whatever is missing.

| Column | Meaning |
|---|---|
| `Sample Weight (mg)` | mg |
| `Spike Weight (g)` | g |
| `Spike Type` | `535` or `2535` |
| `Spike` | Tracer name as in the reduction app's tracer table, e.g. `ET535`, `ET2535`, `BSU1B` |
| `Collector` | `F` (Faraday) or `D` (Daly/ion counter): the detector the Pb fractionation factor applies to |
| `Pb Collector Detail` | Free text for mixed methods, e.g. `204 Daly; 205-208 Faraday` |
| `Pb Method`, `U Method` | Instrument method names |

### Measured ratios

Each ratio has a mean column `<ratio> Mean` and an error column `<ratio> % Standard Error`. The
error is the 1σ standard error of the mean of the accepted cycles, in percent of the mean. This is
Tripoli's "% Standard Error" and the `load_grains` default.

Which mean and standard error a block uses is named in `Pb Mean Statistic` and `U Mean Statistic`
(optional, one per block):

| Value | Mean | % Standard Error |
|---|---|---|
| `arithmetic` | mean of the accepted cycle ratios | 100·SD/√n/mean (legacy C# Tripoli) |
| `geometric` | exp of the mean of ln r | (1 − e^(−SD_ln/√n))·100 (Java Tripoli) |

A missing value is read as `arithmetic`, which matches legacy files and existing BSU sheets.

| Block | Ratios |
|---|---|
| Pb | `206Pb/204Pb`, `206Pb/207Pb`, `206Pb/205Pb`, `207Pb/205Pb`, `204Pb/205Pb`, `208Pb/205Pb`; `202Pb/205Pb` when `Spike Type` is `2535` |
| U | `238U/235U`, `233U/235U`, `238U/233U` |

Every ratio in a block is required when that block is present.

`202Pb/205Pb` and the spike type:
- `202Pb/205Pb` is required when `Spike Type` = `2535`.
- If `Spike Type` is empty and `202Pb/205Pb` is present, the reader infers 2535 and asks the user to
  confirm.

What the ratios mean:
- They are baseline corrected, detector corrected (dead time, Daly gain) and cycle-filtered.
- They are **not** corrected for Pb or U mass fractionation and **not** spike-stripped. The
  reduction app does that.
- The U ratios are metal-equivalent ratios, corrected for UO2 oxide (18O/16O). Either the writer
  applies the correction, or the instrument software already did (e.g. IonVantage user functions
  named "238/235 oxide R18 0.00206").
  - The writer records the 18O/16O in `U Oxide 18O/16O` and the formula in `U Oxide Formula`.
  - If `U Oxide 18O/16O` is empty in a U block, the reduction app does not reduce U until the user
    supplies the value or confirms that no oxide correction applies.

#### `U Oxide Formula`

Required whenever `U Oxide 18O/16O` is filled. Each value is defined only by its formula, with r18 the
18O/16O, r270/267 and r265/267 the measured oxide-mass ratios, and r238/233 = r238/235 / r233/235 in
every case.

| Value | Meaning |
|---|---|
| `isobar_233_18O` | Removes the 233U16O18O isobar from mass 267, which is 2·r18 times the 233U16O2 beam at mass 265: r238/235 = r270/267 / (1 − 2·r18·r265/267); r233/235 = r265/267 / (1 − 2·r18·r265/267). This is the form used by ET_Redux, legacy Tripoli and Triton. **Default.** |
| `tripoli_java_00dc941` | The form in CIRDLES Tripoli (Java) at commit 00dc941: r238/235 = r270/267 / (1 − 2·r18·r270/267); r233/235 = r265/267 / (1 − 2·r18·r265/267). Its 238/235 correction grows with the sample-to-spike ratio. Kept only as a labelled comparison option; the reduction app shows a note on fractions imported with it. |
| `instrument` | The ratios arrived already oxide-corrected from the instrument software, and the writer did not recompute them. The formula is unknown. `U Oxide 18O/16O` holds the value parsed from the instrument function name. |

The reader shows the formula in its issues list. It refuses to merge files whose U rows for one
fraction use different formulas.
- `206Pb/204Pb` and `206Pb/207Pb` are Tripoli's orientations. Readers derive 204/206 and 207/206
  from them, with the same relative error to first order. A writer may add `204Pb/206Pb` and
  `207Pb/206Pb` as well.

### Optional measured correlations

- Column name: `rho <ratio A>|<ratio B>`, with ratio names exactly as above, e.g.
  `rho 206Pb/205Pb|207Pb/205Pb`.
- Value: the correlation coefficient of the two cycle-mean ratios, over the cycles accepted for
  both. It is only given for pairs measured in the same cycles.
- A missing value means unknown. The reduction app then keeps its documented assumption.

### Provenance

Optional, and strongly encouraged from the raw-data app.

| Column | Meaning |
|---|---|
| `Pb Raw File`, `U Raw File` | Raw file names |
| `Pb Raw SHA256`, `U Raw SHA256` | Hex SHA-256 of each raw file as read |
| `Pb Run Start`, `U Run Start` | ISO 8601 with offset, when the offset is known. Otherwise leave the column empty and put the instrument's local time text in `Notes`. |
| `Instrument` | e.g. `IsotopX IsoprobeT (BSU)` |
| `Pb Cycles Used`, `Pb Cycles Total`, `U Cycles Used`, `U Cycles Total` | Integers. Cycles Used counts the cycles accepted for every one of that element's exported ratios (the intersection). With synchronised rejection, this equals each ratio's n. |
| `Filter Rule` | Short text, e.g. `2-sigma iterative, Tripoli-equivalent`. When both runs are present: `Pb: <text> \| U: <text>` |
| `Pb Filter Rule JSON`, `U Filter Rule JSON` | Optional canonical JSON, schema `filament-filter/1`. Contains the applied operation history (including manual re-inclusion and resets), exact row targets and changed cells, rule name/version, one-pass threshold (k or Chauvenet probability), whole-run scope, fitted centres, evaluated keys/counts, expected model id and input hash, data/mask hashes, and supplied noise calibration inputs. Row targets are zero-based acquisition cycle-row positions. Reopening replays recorded targets; it never evaluates a rule again. Missing means no structured provenance supplied. |
| `Pb Spread vs Expected JSON`, `U Spread vs Expected JSON` | Optional canonical JSON, schema `filament-spread/1`. Model id/input hash and current mask hash; per source-function key, whole-run and block retained n, degrees of freedom, spread = √MSWD using expected-noise GLS covariance, its 95% chi-square acceptance interval, and review flags (`spread`, `drift`, `two_clusters`). Missing expectations have an explicit reason and no estimated width. These are diagnostics of the current retained population, not unfiltered normality evidence or replacement errors on exported means. |
| `U Oxide 18O/16O` | The 18O/16O used for the oxide correction (see `U Oxide Formula`) |
| `U Oxide Formula` | `isobar_233_18O`, `tripoli_java_00dc941` or `instrument` (see above) |
| `Pb Mean Statistic`, `U Mean Statistic` | `arithmetic` or `geometric` (see Measured ratios); missing means `arithmetic` |
| `Pb Cycle Selection`, `U Cycle Selection` | `shared`: one accepted-cycle mask for every exported ratio of that run, enforced by the writer. `per_ratio`: each ratio has its own mask (legacy Tripoli behaviour). Missing means unknown (legacy files). Ratios sharing 205Pb or the 267 beam are correlated, so per-ratio masks can make the exported errors and correlations inconsistent; the reader shows a note on `per_ratio` and unmarked blocks. |
| `Pb Reduction Parameters`, `U Reduction Parameters` | Canonical JSON of the immutable numerical inputs. Schema `rawtims reduction parameters`, version 1; UTF-8, sorted keys, no insignificant whitespace, finite shortest-roundtrip floats. Includes dead time (ns), collector gains/resistors, baseline mode/offsets (Pb cps, U V), beam interpolation/history, acquisition rejection, oxide r18, conversion constants and route. Missing settings remain null, never guessed. |
| `Pb Reduction Parameters SHA256`, `U Reduction Parameters SHA256` | Lowercase hexadecimal SHA-256 of the exact UTF-8 canonical JSON in the corresponding parameter column. The route participates in the hash. |
| `Pb Reduction Route`, `U Reduction Route` | `raw`: correct individual acquisitions, reject/average, interpolate beams, subtract baselines, rebuild functions. `workbook`: cached cycle values; unchanged acquired inputs pass through bit-identically, while a dead-time change is a cycle-level approximation (identified in Notes). Unknown raw methods may explicitly fall back to workbook, recording the reason and actual route. |
| `Raw App` | Writer name and version, e.g. `filament 0.1.0` |
| `Raw App Session`, `Raw App Session SHA256` | The writer's own session file (rejected block/cycle lists, dead time, Daly gain, baseline and interference settings); readers keep it as provenance |
| `Exported At` | ISO 8601 with offset |
| `Notes` | Free text |

The canonical JSON convention is UTF-8, sorted object keys, no insignificant
whitespace, finite shortest-roundtrip floats. Embedded schema versions are
independent of the CSV major version. Expected-noise rules use only a decoded
raw acquisition with sufficient physical inputs; they never substitute observed
ratio scatter. A whole run is one acquisition of one element, never pooled Pb/U
or separate fractions. Blocks receive flags only. The default rule is a single
strict 4 × expected σ pass; named alternatives are 3 × expected σ and Chauvenet
with expected σ (`n * erfc(abs(z)/sqrt(2)) < 0.5`). Legacy rule meanings stay
unchanged. Standardized residual variance accounts for the fitted GLS centre.
A 95% spread interval is a null acceptance interval, not a confidence interval
on an estimated intrinsic spread. Multiple-ratio rejection unions are disclosed
in the JSON; these thresholds do not control a family-wide false-positive rate.

### Database link (optional, clarification 10)

Filled only after a person confirms, in the raw-data app, that a run's fraction is a given
UPbDB `tims` fraction. Names alone (sample, fraction label) never imply identity, so a writer
never fills these columns from a name match it has not had confirmed. Values are copied
from the database when the link is confirmed or refreshed; the UIDs keep the database
authoritative.

| Column | Meaning |
|---|---|
| `Fraction UID` | UUID of the UPbDB `tims` fraction |
| `Database Server` | Base URL of the UPbDB the UIDs belong to (scheme + host + optional port and path, no trailing slash, no credentials) |
| `Database Read At` | ISO 8601 with offset: when the copied values were read from that server (for an offline link, when the cached copy was fetched) |
| `Source Grain UID` | UUID(s) of the registered grain(s) the fraction came from |
| `Source Spot UID` | UUID(s) of the LA-ICP-MS spot(s) on those grains |
| `Source Fragment Note` | The database fragment note for each source that is a fragment; empty entry otherwise |
| `Capsule Set` | Capsule / hex-beaker set name, e.g. `Krogh`. `Beaker` holds the capsule label, e.g. `K1` |
| `Chemistry Batch UID` | UUID of the UPbDB chemistry batch |

`Source Mount`, `Source Grain`, `Source Spot`, `Source Grain UID`, `Source Spot UID` and
`Source Fragment Note` are per-source lists when a fraction has several sources: one entry
per active source, in the order the database lists them, joined with `; ` (semicolon,
space). Every filled list column of a row has the same number of entries; an entry is
empty where the source has no value (a grain without an LA spot). A single-source fraction
holds plain values. Entries never contain `;`.

When files are merged, differing `Database Read At` values are not a conflict: the reader
keeps the latest. Every other column keeps the existing rule (differing non-empty values
are an error). A file whose rows name more than one `Database Server` is refused.

### Chemistry summary (optional, clarification 10)

A copy of the chemistry recorded in the database for this fraction (batch steps merged
with the fraction's own overrides; skipped steps left out), read at `Database Read At`.

| Column | Meaning |
|---|---|
| `Annealing` | Text per annealing step, e.g. `900 °C, 60 h` |
| `Annealing Temperature (°C)`, `Annealing Duration (h)` | Numbers, only when exactly one annealing step applies |
| `Chemical Abrasion` | Text per chemical-abrasion step, e.g. `190 °C, 12 h, 29 M HF`, plus the recorded outcome when there is one, e.g. `190 °C, 12 h, 29 M HF (dissolved_in_ca)` |
| `Chemical Abrasion Temperature (°C)`, `Chemical Abrasion Duration (h)` | Numbers, only when exactly one chemical-abrasion step applies |
| `Chemistry Steps` | Every applied step in order, `; `-joined, each `<method code> <parameters>` in short text, e.g. `SP-TIMS-ANNEAL 900 °C 60 h; SP-TIMS-CA 190 °C 12 h 29 M HF; …` |
| `Spike Solution` | Spike registry version key `<spike id>/<subfraction>/<version>`, e.g. `ET535/master/v3`, of the spike recorded for this fraction in the database |
| `Spike Version UID` | UUID of that UPbDB spike version |

Several steps of one kind are `; `-joined in step order in the text column, and the two
numeric columns are then empty. A writer also fills empty `Spike Weight (g)`, `Spike` (the
spike's registry id) and `Beaker` from the database; it never overwrites a value the user
typed and instead reports the difference.

`Spike Solution` is a proposal for the reduction app, not a selection: the reader
preselects that exact registry version (spike, subfraction and version) and asks the user
to confirm it before reduction. If its local registry does not contain that key, or `Spike`
names a different spike, the reader reports it and does not reduce that fraction until the
user chooses.

Why copied and not only looked up: the CSV is the contract, so it must stay readable and
reducible offline, in notebooks and years later without a server; publication tables need
the conditions as numbers; the reduction app never holds database credentials. The UIDs and
`Database Read At` make each copy traceable and checkable against the database, which stays
authoritative. A reader with database access may compare and report differences, but must
not rewrite the copied values silently.

## Clarification 12 — enforced strict Pb selection and covariance evidence

`Pb Cycle Selection` keeps its original meaning: `shared` only when **all exported
Pb effective masks are identical**, `per_ratio` otherwise, and missing means
unknown. Equal counts alone do not establish equal cycle identities.

| Column | Type | Meaning |
|---|---|---|
| `Pb Selection Policy` | text | Versioned policy identifier, currently `filament-strict/1`. |
| `Pb Strict Group Consistent` | text | `true` or `false`; missing = unknown. Engine-derived, never a user declaration. |
| `Pb Loose Selection Mismatch` | text | `true` or `false`; missing = unknown. Engine-derived equality check of effective selections involving loose exported ratios. |
| `Pb Selection Provenance` | text (JSON) | Groups, strict member keys, isotope orientations, retained-row SHA-256 per member/group, per-group n, pair overlap n, statistics/1SE basis, selection revision and reduction version/parent. |
| `Selection Archive` | text | Explicit frozen `per_ratio` archive label; never a certified editable reduction. |

For `filament-strict/1`, one Pb acquisition has the strict group 206/204 (A),
204/205 (E), 206/207 (B), 207/205 (D), and **direct** 206/205 (C). Exact Pb
isotope inverse and duplicate views inherit membership, independently of mapping.
202/205 (G) joins for 2535 tracers; with unknown tracer type and G present, G is
conservatively strict. Contract `Spike Type` takes precedence, then recognized
spike/tracer metadata (2535 or 535); an unrecognized type remains unknown.
208/205 (F), non-2535 G, contaminant/raw diagnostic functions and other unmapped
ratios remain loose unless explicitly mapped to a strict member. Separate Pb/U
acquisitions never share masks. U oxide input/output and DS74 IC/DS protection
and the DS74 wire schema are unchanged.

An editable strict group has one revisioned selection, shared block decisions
and shared validity. Every manual/rule/API edit applies to that group. Detectors
retain their per-ratio predicates and use one pre-edit snapshot; any strict
member flag rejects the row group-wide. The expected 4σ rule remains the default
when verified expected-noise inputs exist. Invalid values cannot be reinstated.
A strict-inconsistent legacy project is frozen without rerunning filters or
altering stored measurements. Only an explicit before/after Unify selection
migration creates a child reduction with the strict rejection union; undo returns
to its frozen parent. Loose selections survive migration unchanged.

The provenance JSON includes `groups`, `strict_members`, `members` (each with
`orientation`, `n`, `retained_rows_sha256`), `pair_overlap_n`, `statistics`, `se`,
`rho`, `revision`, `reduction_version`, and `parent`. Hashes cover the raw source
SHA-256 and the ordered retained 0-based row positions, so repeated instrument
cycle labels cannot alias. Member n/hash entries are the per-group evidence for
all members in that group. Hashes establish identity, not measurement quality.
The engine derives flags and provenance from its effective masks at export.

Existing rho columns remain **empirical overlap Pearson correlations**, arithmetic
or log according to the declared statistics basis. Marginal errors remain
empirical 1SE. A loose mismatch requires disclosure of both marginal n and pair
overlap n; using overlap rho with separate marginal SEs is an approximation for
mean covariance and is not guaranteed to be jointly PSD. Undefined rho stays
missing, never zero. Temporal/interpolation and systematic model covariance is
separate and must be labelled modelled; no absolute model covariance is silently
inserted into an empirical rho column.

ID-TIMS reads the optional evidence, blocks an inconsistent new-policy strict
group in both engine and UI, checks retained hashes/counts/orientations and
statistics basis where supplied, and discloses loose mismatch or unknown evidence.
Existing linked-error feasibility and full PSD checks remain. New-policy measured Pb
input covariance (including FPb derived from measured 202/205) is never repaired by
clipping, zeroing or jitter. Other covariance pairs, including U, follow the requested
strict or diagnostic mode. Measured Pb/U linked-error feasibility checks remain strict
for new-policy rows. Old-format rows
without these columns retain their existing behavior and unknown selection status.
For 2535 rows measured 202/205 covariance with supported Pb primitives is carried
through FPb = (1 − R25t/R25m)/3 using dFPb/dR25m = R25t/(3 R25m²).
Tracer cross terms use dFPb/dR25t = −1/(3 R25m); its existing measured/tracer
variance terms are counted once. Redundant D/E ratios are not added as independent
observations. Missing cross terms remain explicit assumptions, not invented zero
measurements. Consumers must negotiate this policy before certifying `per_ratio`
rows as strict-consistent hand-offs.

## Legacy (reader side only)

A CSV without a `Contract` column is read in today's IDTIMS_UPbRPy/Tripoli layout
(`examples/synthetic_zircon_CA-ID-TIMS.csv`):
- `Grain ID` is taken as the fraction label (`Fraction ID`).
- All other column names are the same as in this contract.

Notebook users see no change. `load_grains` keeps its defaults (`id='Grain ID'`), and the
reduction app passes `id='Fraction ID'`.
