#!/usr/bin/env python3
"""Reproduce B/C screenshots and fit evidence, using invented data only.

Run with QT_QPA_PLATFORM=offscreen. Never opens a native visible window or reads
laboratory data. The UI specimen injects an explicitly synthetic covariance;
this capture is not a validation of detector physics.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

from PIL import Image

from rawtims import branding

if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
    raise SystemExit('This capture requires QT_QPA_PLATFORM=offscreen')
os.environ[f'{branding.APP_NAME.upper()}_BOISE_EXAMPLES'] = '/nonexistent'
os.environ[f'{branding.APP_NAME.upper()}_BSU_SHEETS'] = '/nonexistent'
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tests'))

from PySide6 import QtCore, QtWidgets
from synthetic_distributions import install

from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application


def settle(app):
    for _ in range(6):
        app.processEvents()


def guide_capture(window, path):
    # Match the existing guide's 1440×900 / 250 kB indexed PNG budget.
    assert window.grab().save(str(path))
    with Image.open(path) as source:
        source.convert('RGB').quantize(colors=128, method=Image.Quantize.MEDIANCUT).save(path, optimize=True)
    assert path.stat().st_size <= 250_000


def capture(output):
    app = build_application(['synthetic-distribution-capture'], theme_mode='light')
    output.mkdir(parents=True, exist_ok=True)
    records, shots = [], []
    with tempfile.TemporaryDirectory(prefix=f'{branding.CACHE_DIR_NAME}-distribution-shots-') as temp:
        settings = QtCore.QSettings(str(Path(temp)/'capture.ini'), QtCore.QSettings.Format.IniFormat)
        gui.app_settings = lambda: settings
        w = gui.MainWindow(restore_geometry=False)
        w.resize(1512, 982)
        w.show()
        install(w, n=720)
        w.statusBar().showMessage('SYNTHETIC demonstration · invented data and expected covariance')
        for theme in ('light', 'dark'):
            w.set_theme(theme)
            for width, height in ((1512, 982), (1440, 900), (1280, 800), (1024, 640)):
                w.set_plot_mode('ratios')
                w.resize(width, height)
                settle(app)
                w.plot_wall.refresh_diagnostics()
                settle(app)
                records.append({'view': 'B', 'theme': theme, 'requested': [width, height],
                                'actual': [w.width(), w.height()],
                                'row_height': w.plot_wall.cards[0].distribution_row.height(),
                                'scatter_min_height': min(c.plot.height() for c in w.plot_wall.cards),
                                'horizontal_overflow': w.plot_wall.horizontalScrollBar().isVisible()})
                if width in (1512, 1280):
                    name = f'wall-B-{width}x{height}-{theme}.png'
                    assert w.grab().save(str(output/name))
                    shots.append(name)
                if width == 1440 and theme == 'light':
                    guide_capture(w, output/'guide-distributions-wall.png')
                w.open_distributions('206/204 D')
                w.preview_objective()
                w.distribution_workspace.refresh_heavy()
                settle(app)
                c = w.distribution_workspace
                areas = [area for area in c.findChildren(QtWidgets.QAbstractScrollArea) if area.isVisibleTo(w)]
                records.append({'view': 'C', 'theme': theme, 'requested': [width, height],
                                'actual': [w.width(), w.height()],
                                'horizontal_overflow': [area.objectName() or type(area).__name__ for area in areas if area.horizontalScrollBar().isVisible()],
                                'plot_width': c.plot.width(), 'histogram_width': c.histogram.width(),
                                'panel_width': c.panel.width(),
                                'pending_cycles': len(w.current_proposal().cycles)})
                if width == 1512:
                    name = f'workspace-C-preview-1512x982-{theme}.png'
                    assert w.grab().save(str(output/name))
                    shots.append(name)
                if width == 1440 and theme == 'light':
                    guide_capture(w, output/'guide-distributions-workspace.png')
                w.discard_preview()
        w.resize(1512, 982)
        install(w, unavailable=True)
        for theme in ('light', 'dark'):
            w.set_theme(theme)
            w.set_plot_mode('ratios')
            settle(app)
            name = f'wall-B-unavailable-{theme}.png'
            assert w.grab().save(str(output/name))
            shots.append(name)
            w.open_distributions('206/204 D')
            w.distribution_workspace.refresh_heavy()
            settle(app)
            name = f'workspace-C-unavailable-{theme}.png'
            assert w.grab().save(str(output/name))
            shots.append(name)
        w.unsaved_prompt = lambda _: 'discard'
        w.close()
        w.deleteLater()
        app.sendPostedEvents(None, QtCore.QEvent.Type.DeferredDelete)
    result = {'synthetic_only': True, 'fit': records, 'screenshots': shots}
    (output/'fit-results.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    capture(parser.parse_args().output)
