# Versioned acquisition reduction

`ReductionParameters.as_acquired(path_or_run)` captures TUNING/CTRL and accompanying
`_AcqParams.000`/`.ipf` inputs. `dataclasses.replace(params, route="raw",
daly_dead_time_ns=40)` creates a new immutable record. `reprocess(source, params)`
returns a new Run with the workbook's cycle keys, function keys and row count.
`Analysis.set_reduction_parameters(params)` applies this as an undoable/replayable
operation. Sessions keep schema-1 initial/current records plus source hashes, using
the existing session format 1; older sessions keep their cached workbook numbers.

Canonical parameter JSON uses sorted keys, compact separators, UTF-8 and Python's
shortest roundtrip finite floats; SHA-256 identifies the exact record, including route.
Missing calibration values remain null/absent. Source TUNING/acquisition disagreements
are errors. The conversion constants are explicit, recovered vendor conventions:
ADC zero 8388608, V/code 1.192092896e-6, electron charge 1.6021892e-19 C.

## Validated format subset

The raw route supports `Pb 205 Daly 150 ratios wo 208`, five-sequence
`Pb 202-205 Daly <count> ratios wo 208` (including 160),
`Pb 202-205 Daly variable ratios wo 208`, and U peak hopping
`U oxide 270-265_Daly_150 ratios`, `U oxide 270-265_Daly_225 ratios`,
`U oxide 270-265_Daly_250 ratios`, and `U oxide 270-265_Daly_300 ratios`.
Static Faraday U with 269.5/270.5 baselines and a 270 peak remains supported.
For the new methods, event masses must be one or more blocks, each containing
the two baseline masses followed by one or more whole peak-sequence repeats.
Method names and scan structure must agree; only 1000 ms integrations are
validated. Unknown structures, functions, malformed DAT/IDX/STS and unsupported
status types refuse with a clear reason. Two-sequence Pb remains unavailable.
The accompanying workbook establishes stable column and row keys for saved masks.
When two `.ief` files exist (including an unrelated method), `_extern.inf` or
`MLCURTXT.TXT` must name exactly one, and the workbook method must agree.
Conflicting or missing method metadata refuses ambiguous acquisitions; the
selected method must still be supported. Single-`.ief` source hashes are unchanged.
A workbook with no cycle rows opens, but its raw route refuses with a plain reason.

At acquired settings the workbook route retains every numeric bit. Raw reductions
record maximum and median relative differences from the workbook in provenance
and warnings. Five-sequence Pb Daly beams must agree within 1e-4 relative or
0.4 counts/s absolute. Faraday beams must agree within 1e-4, or have offsets
constant within 1 count/s in each block and no larger than three standard errors
of that block's measured baseline. The SE combines the two 30-scan baseline
means using their decoded scan scatter; unavailable scans refuse the exception.
Faraday mass geometry must match uniquely by median relative difference over
rows, then every beam row is checked. Larger ratio differences are accepted only
when they follow from verified beams and the cached ratios agree with formulas
rebuilt from the cached beams within 1e-4. Offset warnings name the collector,
affected cycle count and largest offset. This check uses acquired settings even
when a different dead time is requested. Isolated U Daly differences above 1e-5
produce a warning with the affected cycle count; raw values are retained. Small
block-constant beam offsets are reported with their cycle count and largest
offset in counts/s. Five scans cannot reject at two sample SDs. In a 15-scan
baseline, however, one rejected scan is 6.7%: the legacy 5% limit stops the next
pass, not the current pass. This edge may explain different baseline means;
vendor baseline selection remains unverified. No cached values replace raw results.

A stopped U Daly or supported Pb run keeps exactly one unmatched terminal workbook
row missing/invalid, with its workbook block and time, after the other rows agree.
This includes U stops within precycles and Pb stops eight scans into a new block's
baselines. Prefix row times must agree within 5 ms to allow common-time rounding.
If U ends on a complete cycle and its workbook ends with a near-identical copy of the preceding row at
the same time, raw retains the real cycle and reports the known workbook duplicate.
For a complete Pb run with equal raw/workbook row counts, exactly one terminal
workbook row at half the preceding time step (within 5 ms), while raw takes the
full step and all earlier times agree, is excluded from comparison and Faraday
geometry matching. Earlier five-sequence Pb values must still pass verification.
Raw retains the real final cycle and warns in plain words. For the four-sequence
Pb 205 method this recognition changes comparison statistics and warnings only.
Static U still reduces an acquired partial integration. The existing four-sequence
Pb method may ignore a partial terminal cycle only when its complete cycles match
all workbook columns within 1e-5. Other row-count differences still refuse.
Workbook dead-time edits use decoded baselines for matching rows and the last
baseline for the terminal row; unknown correspondence warns and uses zero baseline.
Unfinished baseline-only tails produce a warning. `reprocess_with_fallback` records
an explicit workbook fallback; it never claims raw reduction succeeded.

DAT has 32 float32 (value,time) pairs per scan (256 bytes). IDX has 22-byte records,
with DAT offsets at byte 0, point-count/flags at 4 and time in minutes at 12. The
verified STS header has a 32-byte prefix and 126 × 48-byte descriptors; each descriptor
starts with uint16 ID, type and record offset, then its name. Records are 618 bytes;
Set Mass is float32 at 38, Event Type and Acquisition Type are uint16 at 58/60.
This subset verifies the Set Mass descriptor, dimensions and event/acquisition types.
Collector channels come from `_AcqParams.000`, not hardcoded ADC identities.

Pb corrects individual Daly scans non-paralysably, converts Faradays to cps, rejects
all >sigma sample-SD points per pass while prior loss is below max_percent, averages,
OLS-interpolates every beam over three histories to a common midpoint, subtracts the
mean of the two 30-scan half-mass baselines, then rebuilds all functions. A rejection
pass can exceed the configured percent. Pb always consumes the first two histories
before emitting rows, including when BI is disabled or shortened to two histories,
so row IDs/masks remain stable. Static U converts Faradays to V and uses ten scans
per cycle with no BI. Acquisition count is inferred from masses, not scan-group IDs.

Baseline `as_acquired` follows the file's apply-baselines flag; `measured` explicitly
requests the same measured half-mass baseline procedure; `offset` additionally
subtracts specified collector offsets in output units (Daly/Pb cps, static U V).
The raw route requires the measured baseline acquisitions for every mode. Tau Time/Gain and HT
Scaling response models have not been decoded; this implementation does not expose
unverified controls for them.

The unchanged workbook route returns cached values bit-identically. Changes in
baseline measurement, BI, integration rejection or conversion require raw data.
Workbook gain changes rescale intensity columns and rebuild functions. Dead-time
changes use `(I+B)/(1-(I+B)*delta_tau)-B`, with measured block baselines when available;
without raw data the route records that the full baseline history is unavailable
and uses B=0. This is explicitly a cycle-level approximation, not raw reduction.

## Anomalies and limits

Some static U workbooks label mass-270 intensity as `270/267`. Readers flag the alias;
the physical oxide path uses intensities or `270/265 × 265/267`. Reprocessing a changed
r18 rebuilds corrected columns from intensities, updates their metadata and retains
their original keys for masks. The run's parameter record is authoritative if the
legacy display name contains an older r18. Unchanged cached oxide values still pass
through exactly. Duplicated terminal timestamps are warnings. Raw U emits the actual
last acquisition while preserving row count; it intentionally differs from the cached
terminal duplicate.

U Daly uses two 15-scan baselines at 264.5/265.5 and 18 cycles of
265/267/270 (five scans each). It drops the first three cycles of each block,
subtracts the mean corrected baseline and does no beam interpolation. Row time
is the mean 265 scan time. U Daly intensities use the Multiplier; static U keeps
its Faraday mapping, even when its file records a Daly dead time.

Five-sequence Pb uses two 30-scan baselines and cycles of 202/204/205/206/207
(5/10/5/5/5 scans). The numeric-count methods have 19 cycles (630 scans) per block;
the variable method has 21 cycles (690 scans). Both drop two histories, leaving
17 and 19 exported rows respectively. A single method geometry table supplies
the reader, decoder and reprocessing checks.
The existing common-time interpolation applies. With adjacent Faradays one mass
apart, Low3/Low2/Axial/High1–High6 occupy positions 1–9. A Faraday reads set mass
plus position minus 3. Printed sequence labels can be misleading: the raw route
compares every mass-compatible sequence/collector pair with each cached Faraday
column at acquired settings and requires one unique match within 1e-4. Missing
or ambiguous matches refuse. Provenance records the resolved assignments. A
workbook-only dead-time edit leaves the Faradays fixed; changing their gains
requires raw data to establish the collector assignment.

U oxide columns retain each stored r18 family when only dead time changes. An
explicit r18 change with multiple families refuses as ambiguous. Alpha's vendor
constant is recovered from cached Alpha and the 0.00206 family and must be
constant across finite cycles to 1e-9. Alpha and all FC ratios are then rebuilt.
The new methods retain acquisition noise traces; expected sigma returns a clear
unavailable result until their full noise Jacobians are validated.

The instrument applies the Daly correction to exported values and records its
setting. Raw Multiplier counts remain uncorrected. The true dead time cannot be
found from sample runs: use a standard of known ratio measured over a range of
intensities. A small beam change is roughly count rate × change in tau in seconds,
as a relative fraction: 100,000 cps × 1 ns is about 0.01%.

Run `PYTHONPATH=src python scripts/check_daly_routes.py FOLDER... --dead-time 40`
for a read-only per-workbook comparison. Each route prints rows, invalid rows,
maximum/median acquired-setting residuals, median percent changes of main ratios
and warnings. A changed dead time also prints the largest absolute and relative
difference between the workbook and raw routes across finite values.

## Two-sequence Pb investigation (desktop G1)

The method `Pb Fara-Daly_2 sequence_200 ratios` is still unavailable for raw
reduction. A read-only probe of `B1607_F18_KG5 z1 Pb-56242.xls` (250 cycles,
10 × 25; 5600 scans) and `B1608_F12_KG5 z7 Pb_2-56314.xls` (150 cycles,
6 × 25; 3360 scans) recovered the two 30-scan half-mass baselines at 203.5
and 204.5, followed by ten 1-second integrations at each of masses 204 and
205. STS uses the same 618-byte records. Unlike the four-sequence method,
the output row counts match without discarding two interpolation histories.
Both workbooks have beam interpolation disabled.

The observed collector assignment is S1: 204 Multiplier, 205 High1,
206 High2, 207 High3, 208 High4; S2: 205 Multiplier, 206 High1,
207 High2, 208 High3. The workbook intensities are in V (including the Daly),
with 10^12-ohm resistors. Applying the validated four-sequence acquisition
rejection/dead-time/baseline recipe and converting its cps to V recovered
row counts but left maximum per-cycle intensity residuals of approximately
0.637% and 2.347% respectively. This fails the 3 ppm acceptance criterion;
the two-sequence averaging/correction history has not been recovered. The
exploratory recipe is deliberately not enabled in the production decoder.
Direct Faraday ratio reconstruction also fails: for example, maximum per-cycle
206/207 S2 errors are 2833 ppm (z1) and 451 ppm (z7); 206/208 S2 errors are
1116 ppm and 114 ppm. Thus the discrepancy is not merely a common intensity
scale that cancels in the exported ratios.
The desktop displays the method, this validation limit and the workbook route.

## Desktop reduction controls

Corrections contains Mapping, Reduction and Run info pages. Reduction stages
edits until Apply; a thread-pool worker computes a new Run, then validates the
source, row/function identities and unchanged analysis before installing it.
Cancel or an intervening edit discards the result. Undo/redo caches both Runs,
checks source hashes, and restores the parameter/ratio diff. Sessions preserve
the diff with the operation. Reset stages the acquisition record.

The panel exposes Daly dead time and acquisition multiplier, per-collector
Faraday gains (apply/unity), baseline mode/offsets, interpolation, acquisition
rejection, U r18 and route. Raw availability is checked off-thread. The verified
Faraday/Daly cross-calibration is measured per cycle from the 206 beams; alternate
Tau Time/Gain/HT response modes remain unavailable, rather than unverified
numerical controls. Fractionation and spike calibration remain in the age app.
