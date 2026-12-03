# Manual and calculation walkthrough

The public manual lives in `docs/site/`, configured by `mkdocs.yml`. Other notes
under `docs/` stay outside the published build. It covers the 0.6.0 development
app and labels 0.5.0 as the latest tagged download.

## Build locally

```sh
python3.14 -m venv .venv-docs
.venv-docs/bin/python -m pip install mkdocs==1.6.1 mkdocs-material==9.8.1 mkdocs-macros-plugin==1.5.0 pymdown-extensions==13.1
NO_MKDOCS_2_WARNING=1 .venv-docs/bin/python -m mkdocs build --strict
.venv-docs/bin/python scripts/docs_site_check.py
```

Output is `build/site/` (already gitignored). Open its `index.html` directly;
`use_directory_urls: false` supports local file links. The existing walkthrough
uses pinned MathJax and Plotly CDN scripts; its rendered equations and interactive
plots need a network. The app itself supports local offline review.

## Publish

Publication uses `.github/workflows/pages.yml`, by **workflow_dispatch only**.
The repository owner must first choose **Settings → Pages → Source → GitHub Actions**,
then run the Pages workflow manually. Adding this file does not enable Pages or
publish anything. The strict build is uploaded as a Pages artifact.

## Numerical data and screenshots

Existing numerical macros read `docs/site/data/values.json` and the interactive
plot reads `docs/site/javascripts/z1-data.js`. `scripts/docs_site_data.py` owns
those files. Do not regenerate them from lab acquisitions as part of screenshot
work. The established privacy/math tests validate the payloads and references.

```sh
env -u PYTHONPATH .venv/bin/python -m pytest -q tests/test_docs_site.py -m 'not slow'
env -u PYTHONPATH QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/docs_screenshots.py
```

The screenshot command uses only `tests/fixtures/synthetic/synthetic_ET2535_Pb_202.xls`
and isolated temporary settings. It captures the current source app at 1440×900
in light and dark themes and writes WebP images to `docs/site/images/`.
The slow read-only regeneration test depends on separately available acquisition
inputs and is not needed to rebuild the manual.

The build and link checker reject a manual or README labelled with an older app version.
