# Install and update

!!! abstract "In short"
    Download the macOS Apple silicon app, unpack it and move it to Applications.
    The manual covers 0.6.0 development; the latest tagged release is 0.5.0.

## Download

Get the [latest release](https://github.com/duserzym/filament/releases/latest).
The latest tagged archive is
[filament 0.5.0 for macOS](https://github.com/duserzym/filament/releases/download/v0.5.0/filament-0.5.0-darwin-arm64.zip).
A source checkout is needed for the unreleased 0.6.0 composition workflow.
If macOS blocks the first launch, choose **System Settings → Privacy & Security → Open Anyway**.

## First launch

Choose your appearance, then open a synthetic acquisition or your own local run.
[The screen guide](app.md) explains Import, Review, correction and Export.
No database connection is required for file-based review.

## Updates

The circular-arrows toolbar button opens the update popover; the version chip
opens update settings. Installed apps check stable releases in the background
and verify signatures before replacement. A source checkout offers the download
page. Save your session before restarting to update.

## Build from source

Use Python 3.12 or newer; the project develops with Python 3.14.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -e '.[gui,dev,build]'
.venv/bin/filament-gui
```

See the [repository README](https://github.com/duserzym/filament#development) for
build, test and install commands. filament is released under the
[MIT Licence](https://github.com/duserzym/filament/blob/main/LICENSE); bundled third-party
components retain their own notices.
