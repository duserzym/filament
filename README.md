<p align="center"><img src="src/rawtims_gui/assets/filament.svg" width="112" alt=""></p>
<h1 align="center">filament</h1>
<p align="center">Review raw ID-TIMS cycles and carry checked isotope ratios into reduction</p>
<p align="center">
  <a href="https://github.com/duserzym/filament/releases/latest">Download</a> ·
  <a href="https://duserzym.github.io/filament/">Manual</a> ·
  <a href="https://github.com/duserzym/upblab">UPb Lab</a> ·
  <a href="https://github.com/duserzym/grainatlas">GrainAtlas</a> ·
  <a href="https://github.com/duserzym/UPbRPy">UPbRPy</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/site/images/review-1440x900-dark.webp">
  <img src="docs/site/images/review-1440x900-light.webp" width="100%" alt="Synthetic Pb run with ratio plots and cycle statistics">
</picture>

filament reviews raw IsotopX ID-TIMS acquisitions before age reduction. Inspect
signals and ratios, reject cycles with an explicit history, check corrections,
and hand full-precision ratios and correlations to
[ID-TIMS Reduction](https://duserzym.github.io/IDTIMS_UPbRPy/). Sessions stay local;
optional upbdb publication shares versioned results with the lab.

The [manual](https://duserzym.github.io/filament/) documents **0.6.0 (unreleased)**,
including Pb composition mode. The latest tagged release is **0.5.0**.
Screenshots use the bundled synthetic ET2535 Pb acquisition.

## Features

### Review cycles and block statistics

Plot ratio or intensity time series beside block means and errors. Switch to the
table for individual values, include or exclude cycles, and undo edits.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/site/images/table-1440x900-dark.webp">
  <img src="docs/site/images/table-1440x900-light.webp" width="100%" alt="Synthetic cycle values in the table view">
</picture>

### Preview rejection before applying it

Inspect the effect of repeated Chauvenet or sigma rules and choose per-ratio
masks or their union. Saved sessions preserve masks and reduction parameters.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/site/images/rules-1440x900-dark.webp">
  <img src="docs/site/images/rules-1440x900-light.webp" width="100%" alt="Rule controls beside synthetic ratio plots">
</picture>

### Export ratios and measure Pb composition

Export cycle-filtered ratios through `idtims-fractions/1`, review tables and
clipboard text. In 0.6.0, **Mode → Pb composition** pairs unspiked (IC) and
207Pb–204Pb double-spiked (DS) Phoenix runs, filters cycles, and exports
measured run ratios (`filament-pb-ratios/1`) or publishes Pb ratio revisions to
upbdb. [ID-TIMS Reduction](https://duserzym.github.io/IDTIMS_UPbRPy/guide.html#pb-composition)
then loads those ratio revisions, confirms the DS74 spike version, runs the
double-spike unmixing, and publishes the composition. Read the
[composition walkthrough](https://duserzym.github.io/filament/pb-composition.html).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/site/images/export-1440x900-dark.webp">
  <img src="docs/site/images/export-1440x900-light.webp" width="100%" alt="Export inspector for an invented Pb acquisition">
</picture>

## Install

Download the macOS Apple silicon ZIP from the
[latest release](https://github.com/duserzym/filament/releases/latest), unpack it
and move filament to Applications. The latest tagged archive is
[filament 0.5.0](https://github.com/duserzym/filament/releases/download/v0.5.0/filament-0.5.0-darwin-arm64.zip).
If macOS blocks first launch, use **System Settings → Privacy & Security → Open Anyway**.
The update button checks releases; the version chip opens update settings.
A source checkout is required to try unreleased 0.6.0 features.

## Development

```sh
/opt/homebrew/bin/python3.14 -m venv .venv
.venv/bin/python -m pip install -e '.[gui,dev,build]'
make test-quick   # affected tests after each change (skips slow tests)
make test         # full suite, before any build or install
make build        # PyInstaller app outside the repository, lab-sign when available, then offscreen checks
make build BUILD_ARGS=--archive  # ZIP, update tarball and SHA256 checksums
make install      # verify a staged copy, then atomically swap it into /Applications (quit the app first)
make clean-build  # remove the PyInstaller output afterwards
```

The engine is `src/rawtims/` (no Qt), the GUI `src/rawtims_gui/`; every user-visible name is in
`src/rawtims/branding.py`. Test fixtures under `tests/fixtures/tripoli/` come from CIRDLES Tripoli and the
Tripoli manual; see the `NOTICE` there and `tests/fixtures/MANIFEST.toml`.

The Pb composition API test targets a **throwaway** upbdb (contract checked against
`c765b67`). Set `UPBDB_URL` to its base URL and `UPBDB_TOKEN` to a write-capable
token with lab membership, then run:

```sh
env -u PYTHONPATH QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -m live tests/test_pbcomp_live.py -q
```

It creates invented samples, DS74 calibrations, fractions, original workbook
attachments and current revisions, then checks both uncertainty schemes against
the stored ratios and covariance. Records remain on the throwaway server.
`UPBDB_LAB_ID` optionally selects a lab; otherwise the test uses the first writable
membership. Both credentials and explicit `-m live` are required; ordinary test
runs skip it even when credentials are present.

Builds stamp the version from the checkout's `pyproject.toml`, independent of the
venv's editable metadata. A frozen version mismatch fails even with
`BUILD_ARGS=--no-smoke-test`, before any archive is created. `--version-output FILE`
writes the bare package version without opening a window. Set
`APPLE_SIGNING_IDENTITY=-` to retain PyInstaller's ad hoc signing for a local check;
normal builds automatically use **UPb Lab Code Signing** if its certificate exists.
`RAWTIMS_BUILD_ROOT` can select another disposable folder outside the checkout.

## In-app updates and releases

The circular-arrows button and version chip sit at the right of the review
toolbar (beside the app name in the classic layout). The button opens the update
popover; the chip opens Update settings. Supported installed apps check after
8 seconds and every 6 hours, follow the latest stable GitHub release, and verify
its signature before replacement. Source checkouts can check manually and offer
the GitHub download page. A previous beta preference migrates silently to stable.
After an in-app update or manual reinstall, an existing installation shows
“What's new” once. Its notes can be reopened from the popover.

For each version, write `release-notes/<version>.md`: plain lab-user text or at
most five `- ` bullets, no headings, at most 600 characters. The feed generator
rejects missing, empty or oversized notes. The root files are authoritative;
`src/rawtims_gui/release-notes` links to them for setuptools package data, and the
PyInstaller recipe bundles them in the same package location. This lets both
wheels and frozen apps show notes after manual reinstalls.

To publish a macOS arm64 release:

```sh
.venv/bin/python -m pip install -e '.[gui,dev,build]'
make test
make build BUILD_ARGS="--archive --sign-with $HOME/.tauri/filament-updater.key"
# Alternatively: FILAMENT_UPDATER_KEY=/path/to/key make build BUILD_ARGS=--archive
```

Install `cargo-tauri` for the signing command. The update key is independent of
the Apple code-signing identity. The build keeps the existing
`filament-<version>-darwin-arm64.zip` and `.zip.sha256`, and also creates
`filament-<version>-macOS-arm64.app.tar.gz` with bundle symlinks preserved.
With an update key, the vendored `labupdate.release` signs the tarball and verifies
it against this app's embedded public key before writing `.app.tar.gz.sig` and
`latest.json`. `SHA256SUMS.txt` covers the release assets. Upload the ZIP, tarball,
signature, `latest.json`, and checksum files to the public GitHub release tagged
`v<version>` in `duserzym/filament`; copy the short lab notes into the release
description too. Without an update key, `--archive` still produces the archives
and checksums, but no signed feed.

The frozen smoke test runs `--update-self-test file:///.../latest.json` with a
disposable signed archive, verifies positive and tampered signature vectors,
and requires a valid production public key. It sets nonexistent `SSL_CERT_FILE`
and `SSL_CERT_DIR` paths and uses `sandbox-exec`, when available, to hide both
Homebrew OpenSSL certificate folders. Every verification must pass; only an
offline github.com reachability result is allowed with a warning. The command
also supports `--update-self-test-output FILE` for windowed executables.
Before publishing, test replacement and relaunch from an installed frozen app
on each target OS. The canonical package and its source hashes are recorded in
`src/rawtims_gui/labupdate/VENDORED`; change its upstream copy and recopy it,
without editing the vendored sources here.

Verify the chosen ribbon icon and regenerate its Windows `.ico` with `.venv/bin/python scripts/make_icon.py`
and guide screenshots with `.venv/bin/python scripts/capture_guide.py`. Both use
existing development dependencies; they do not install packages. The SVG, seven PNGs
(including refined 16/32 px artwork) and macOS ICNS are copied unchanged from
IDTIMS_UPbRPy v2c; [provenance and SHA-256](docs/icon-provenance.json) and the
[small-size comparison](docs/icon-small-sizes.png) record the selection.

## Licence

filament is released under the [MIT Licence](LICENSE). [Third-party notices](THIRD_PARTY_NOTICES) document bundled dependencies, which keep their own licences (the Tripoli reference resources are Apache-2.0).
