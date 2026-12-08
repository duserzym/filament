# Expected noise and distribution checks

Expected noise asks how much a ratio should vary from counting and detector
noise, before looking at its observed spread. This engine feature is opt-in;
opening a run applies no filter. It is available only after a supported `.raw`
acquisition has been decoded. A cached workbook, unknown method, missing
calibration or low Daly counts gives **expected unavailable**, with a reason.
Observed ratio scatter is never substituted for missing expected noise.

## Model `expected-sigma/1`

Daly counting uses the fixed-time, non-paralysable renewal model described in
the distribution research report (2026-12-08, section 2), following
[Pommé et al., sections 2.4–2.5](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=917522).
An arriving ion starts a fixed dead time. This makes recorded counts less
variable than a Poisson process with the same recorded rate. For measured
rate m, acquisition time t, dead time τ and gain g, corrected intensity is
`g m/(1−mτ)` and its counting variance is `g² m/[t(1−mτ)²]`. This is the
long-window renewal approximation, not raw-Poisson propagation through the
correction. With zero dead time it reduces to ordinary Poisson counting.
Acquisitions with fewer than 20 recorded peak counts disable dependent Gaussian
objective rules; those need a separately calibrated count-model test.

Faraday noise includes ion shot noise and Johnson noise. The bandwidth is that
of an ideal boxcar integration: `1/(2t)` Hz. Johnson voltage variance is
`4kTR/(2t)`. Supply measured amplifier temperature in kelvin with
`NoiseInputs(temperature_k=...)`; there is no guessed temperature. The larger
of measured total blank scatter and the Johnson floor supplies zero-signal
noise. They are not added together. Shot noise from the net signal is added
once. Blank-estimate uncertainty is then propagated separately. The recorded
resistors, gains, ADC conversion and vendor electron charge convert between
volts and counts/s consistently with physical intensity display.

The decoder retains each collector's actual post-ECE integration mask. Each
average uses its retained weights. Because ECE chooses weights from the noisy
data, a versioned synthetic calibration also accounts for selection uncertainty
in the average. It uses four million Gaussian acquisition groups per supported
size, with no ratio-scatter fitting. The validated setting is 2 sample SD and
5% rejection; unsupported loss patterns/settings return expected unavailable.
Beam interpolation and the shared two-scan-
group block baseline are linear operators: `C_out = A C_in Aᵀ`. Neighbouring
interpolated cycles and cycles sharing a baseline are correlated. Ratio
Jacobians include shared beams and the measured Faraday/Daly gain. For a/b,
variance is `Va/b² + a²Vb/b⁴ − 2a Cov(a,b)/b³`. Uranium uses the full
265/267/270 Jacobian, including the shared r18 parameter, verified oxide
pass-through/recomputation and the known 270/267 intensity alias. The optional
Java comparison formula has its own Jacobian.

Supplied gain, dead-time and r18 calibration standard errors create shared
systematic covariance, exposed separately with `covariance(...,
systematic=True)`. They do not inflate independent cycle noise for rejection.
Omitting a calibration SE means it was not supplied; it does not establish
perfect calibration. Independent electronics across collectors and stationary
blank noise within a block are model assumptions. Measured pre-ECE blank
scatter avoids estimating a noise floor from clipped scans. The ECE calibration conditions on how many
integrations survive; it is a high-count Gaussian approximation, not a model
for arbitrary acquisition spikes or correlated electronic noise. Detector/electronics conventions still
need instrument validation. Synthetic validation is not an instrument approval.

Every available model carries canonical JSON and a SHA-256 input hash, covering
source hashes, reduction/calibration inputs, integration time, retained weights,
interpolation operators, noise variances, function algebra and data identity.

## Distribution statistics and review flags

`Analysis.distribution(key)` returns whole-run and per-block statistics for the
current retained cycles. A whole run always means one acquisition of one
element, never several fractions or pooled Pb and U. Generalized least squares
uses the full expected statistical covariance. The result includes a weighted
mean and its expected SE, Q, MSWD with n−1 degrees of freedom, spread
`√MSWD`, and its 95% chi-square **null acceptance interval**. A spread of 2
means twice the expected noise width. This interval describes repeated clean
experiments; it is not a confidence interval on an estimated intrinsic spread.
Shared offsets can cancel from spread while increasing uncertainty on the mean.

Standardized residuals account for fitting the centre: their variance is
`Cii − Var(mean)`. Results also include normal Q–Q quantiles, skew and excess
kurtosis, and their approximate normal-iid SEs `√(6/n)` and `√(24/n)`.
Correlated samples make those shape SEs approximate. Drift is a GLS slope per
cycle with its expected SE and two-sided normal p; detrended Q uses n−2 degrees
of freedom. The exploratory two-cluster check fits a common-variance Gaussian
mixture to detrended standardized residuals. Its BIC assumes iid samples and
is evidence to investigate, not a calibrated test of correlated data.

Block flags never reject data:

- `spread`: above the upper 95% chi-square spread limit.
- `drift`: slope p < 0.001.
- `two_clusters`: at least 50 cycles, BIC improvement > 10, separation > 2
  component SD and both weights > 0.1, after removing linear drift.

For synthetic clean, twice-width, drifting and shuffled two-population data,
these checks distinguish excess scatter from drift and possible mixing.
Post-filter diagnostics describe the retained population; they cannot prove
that the original unfiltered population followed its expected distribution.

## Objective filtering and provenance

`propose_expected_sigma_k()` defaults to one strict `|z| > 4` pass, with at
least 20 retained cycles in the run. Pass `k=3` for the named 3 × expected σ
alternative. `propose_expected_chauvenet()` uses
`n erfc(|z|/√2) < 0.5`, once. The centre is fitted once; neither rule fits an
empirical width or iterates. All mapped ratios contribute their rejection
union to the existing shared selection group by default. An explicit single
ratio evaluates that ratio and shares its proposed targets. Free functions
retain the existing SYNCH option. Multiple-ratio unions increase the chance
of any rejection; these are per-ratio criteria, not family-wise error control.

Preview never changes masks. Apply rejects a stale preview after an edit.
History records rule/version, threshold, scope, centre, evaluated keys,
model/input/data/mask hashes and exact targets. Undo, redo and explicit
re-inclusion work as for the existing rules. Reopening replays targets without
running a criterion again. The separate DS74/Phoenix automatic/manual/forced
layers keep their existing meaning; that undecoded route has no new expected-
noise rule. All legacy rule algorithms and exported empirical mean errors
retain their existing meaning.

Optional contract columns `Pb/U Filter Rule JSON` and `Pb/U Spread vs Expected
JSON` carry versioned provenance within `idtims-fractions/1`. Cycle CSV and
review CSV/XLSX tables carry structured rule provenance when an objective rule
has been applied. Excel audit strings exceeding its cell limit are kept in
numbered chunks on a `Long Text` sheet, with references in the original cells.
Old sessions and files without these columns remain valid.
