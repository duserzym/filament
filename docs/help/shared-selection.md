# Why can't I pick cycles separately?

In filament, five linked Pb ratios share one enforced cycle selection: 206/204, 204/205, 206/207, 207/205, and 206/205, plus inverse views. On 2535 runs—or when spike type is unknown and 202/205 is present—202/205 joins this strict group, making six ratios. Select the fraction, open Export, scroll to Fraction, and choose 535 in Spike Type to edit 202/205 separately. Loose ratios like 208/205 and diagnostics not explicitly mapped to strict members keep their own cycles. This is a deliberate upgrade over Tripoli, which lets each ratio keep different cycles.

Why: cycle by cycle, 206/204 × 204/205 = 206/205 and 206/207 × 207/205 = 206/205 from the same Daly beams, and ID-TIMS uses their errors to infer covariances—splitting them made the propagated product 2SE about 38–49 % smaller than an overlap-weighted diagnostic in synthetic tests (not a calibrated post-selection error).

What filters do now: Tripoli 2σ, Chauvenet, kσ, and expected-noise rules still detect outliers ratio by ratio, then remove any flagged strict-group cycle from the whole strict group once, subject to the minimum-`n` guard. Tripoli 2σ discards about 15.7 % of good cycles across five ratios in the clean synthetic known-noise test, while expected-noise 4σ discards about 0.08 cycle per run (≈0.03 %), so 4σ is the default when raw data allow it. Preview shows cycles lost before you apply.

Read more: [Shared cycle selection in the user guide](guide:shared-cycle-selection)
