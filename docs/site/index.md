# filament

!!! abstract "In short"
    Review raw ID-TIMS acquisitions, check cycle masks and corrections, then export
    ratios for age reduction. This manual covers 0.6.0, including unreleased Pb
    composition mode; the latest tagged download is 0.5.0.

filament is the raw-data review app in the UPb Lab suite. It keeps acquisition
review separate from isotope-dilution age reduction, with local saved sessions,
full-precision exports and optional versioned database publication.

[Download and install](install.md){ .md-button .md-button--primary }
[Use the app](app.md){ .md-button }
[Follow the calculation](walkthrough.md){ .md-button }

![Ratio review with synthetic measurements](images/review-1440x900-light.webp)

## Start with the app

1. [Open a run](app.md#import): choose acquisitions or a saved session.
2. [Review](app.md#review): inspect signals, statistics and cycle masks.
3. [Correct and export](app.md#correct-and-export): check parameters and hand ratios to
   [ID-TIMS Reduction](https://duserzym.github.io/IDTIMS_UPbRPy/).
4. For common-Pb (DS74) measurements, pair IC and DS runs and publish Pb ratio
   revisions in [Pb double-spike composition](pb-composition.md);
   [ID-TIMS Reduction](https://duserzym.github.io/IDTIMS_UPbRPy/guide.html#pb-composition)
   calculates and publishes the composition.

## Understand the numbers

The [calculation walkthrough](walkthrough.md) follows pulses, scans, cycles,
baselines, gain, rejection, errors, oxide correction and the age-engine hand-off.
Its existing worked numerical example is distinct from the invented acquisition
used in the app screenshots. Read the assumptions and uncertainty limits on each page.

Use the app without a database. Database loading and publication require an
explicit connection; saved sessions and exported files remain usable offline.
