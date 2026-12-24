# Install and update

!!! abstract "In short"
    Download the macOS Apple silicon app, unpack it and move it to Applications.
    The manual covers 0.7.1.

## Download

Get the [latest release](https://github.com/duserzym/filament/releases/latest).
If macOS blocks the first launch, choose **System Settings → Privacy & Security → Open Anyway**.

## First launch

Choose your appearance, then open a synthetic acquisition or your own local run.
[The screen guide](app.md) explains Import, Review, correction and Export.
No database connection is required for file-based review.

## Updates

The version and circular-arrows control in the card header opens update settings
and actions. The collapsed inspector retains its update icon and badge.
Installed apps check stable releases in the background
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
