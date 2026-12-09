"""PyInstaller recipe for the desktop app.

Every user-visible name comes from src/rawtims/branding.py and the version
from pyproject.toml, so renaming the app never touches this file.
"""

# PyInstaller injects the build classes and paths when evaluating this recipe.
# ruff: noqa: F821
from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

import certifi

PACKAGING_DIRECTORY = Path(SPECPATH).resolve()
PROJECT_ROOT = PACKAGING_DIRECTORY.parent
SOURCE_ROOT = PROJECT_ROOT / "src"
PROJECT_VERSION = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]

sys.path.insert(0, str(SOURCE_ROOT))
from rawtims import branding

APPLICATION_NAME = branding.DISPLAY_NAME
EXECUTABLE_NAME = branding.EXECUTABLE_NAME
BUNDLE_ID = branding.BUNDLE_ID
URL_SCHEME = branding.URL_SCHEME

data_files = [
    (str(SOURCE_ROOT / "rawtims" / "resources"), "rawtims/resources"),
    (certifi.where(), "certifi"),
    (str(PROJECT_ROOT / "release-notes" / "*.md"), "rawtims_gui/release-notes"),
    (str(SOURCE_ROOT / "rawtims_gui" / "studio" / "assets" / "icons"), "rawtims_gui/studio/assets/icons"),
    (str(PROJECT_ROOT / "docs" / "user-guide.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "help"), "guide/help"),
    (str(PROJECT_ROOT / "docs" / "database-publication.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "recalculation-demo.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "tripoli-gap.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "p7-fractionation-preview.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "p8-mcmc1-forward-model.md"), "guide"),
    (str(PROJECT_ROOT / "docs" / "p9-resources-demos.md"), "guide"),
    (str(SOURCE_ROOT / "rawtims_gui" / "assets" / "*.png"), "rawtims_gui/assets"),
    (str(PROJECT_ROOT / "docs" / "guide"), "guide/guide"),
    (str(PROJECT_ROOT / "packaging" / branding.ICON_FILENAME), "rawtims_gui/assets"),
]
# Never copy the venv's editable-install metadata: it can name another checkout.
metadata_directory = Path(workpath) / "checkout-metadata" / "rawtims.egg-info"
metadata_directory.mkdir(parents=True, exist_ok=True)
(metadata_directory / "PKG-INFO").write_text(
    f"Metadata-Version: 2.1\nName: rawtims\nVersion: {PROJECT_VERSION}\n\n",
    encoding="utf-8",
)

analysis = Analysis(
    [str(SOURCE_ROOT / "rawtims_gui" / "main.py")],
    pathex=[str(SOURCE_ROOT)],
    binaries=[],
    datas=data_files,
    hiddenimports=["PySide6.QtSvg", "openpyxl", "et_xmlfile", "keyring", "keyring.backends.macOS", "keyring.backends.Windows", "keyring.backends.SecretService", "truststore", "certifi"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "IPython",
        "PyQt5",
        "PyQt6",
        "bokeh",
        "jedi",
        "jupyterlab",
        "matplotlib",
        "nbformat",
        "notebook",
        "pandas",
        "panel",
        "pygments",
        "pytest",
        "requests",
        "scipy",
        "tkinter",
        "traitlets",
        "zmq",
    ],
    noarchive=False,
    optimize=1,
)

# Analysis may collect metadata implicitly through importlib.metadata calls.
analysis.datas = [entry for entry in analysis.datas
    if not (entry[0].endswith("direct_url.json") and ".dist-info" in entry[0])
    and not re.fullmatch(r"rawtims(?:-.+)?\.(?:egg|dist)-info", Path(entry[0]).parts[0], re.IGNORECASE)]
analysis.datas.append(("rawtims.egg-info/PKG-INFO", str(metadata_directory / "PKG-INFO"), "DATA"))

python_archive = PYZ(analysis.pure)

executable = EXE(
    python_archive,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name=EXECUTABLE_NAME,
    icon=str(PACKAGING_DIRECTORY / (branding.ICO_FILENAME if sys.platform == "win32" else branding.ICON_FILENAME)),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

application_directory = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=EXECUTABLE_NAME,
)

if sys.platform == "darwin":
    application_bundle = BUNDLE(
        application_directory,
        name=f"{APPLICATION_NAME}.app",
        icon=str(PACKAGING_DIRECTORY / branding.ICON_FILENAME),
        bundle_identifier=BUNDLE_ID,
        version=PROJECT_VERSION,
        info_plist={
            "CFBundleDisplayName": APPLICATION_NAME,
            "CFBundleName": APPLICATION_NAME,
            "CFBundleShortVersionString": PROJECT_VERSION,
            "CFBundleVersion": PROJECT_VERSION,
            "LSApplicationCategoryType": "public.app-category.education",
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
            # Fraction and chemistry-batch links from UPb Lab open database evidence.
            "CFBundleURLTypes": [
                {
                    "CFBundleURLName": f"{BUNDLE_ID}.link",
                    "CFBundleURLSchemes": [URL_SCHEME],
                    "CFBundleTypeRole": "Viewer",
                }
            ],
        },
    )
