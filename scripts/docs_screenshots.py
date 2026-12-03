"""Capture the current app with invented measurements, never the lab fixtures.

Run: env -u PYTHONPATH QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/docs_screenshots.py
"""
from pathlib import Path
import os
import tempfile

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ['QT_SCALE_FACTOR'] = '1'
from PIL import Image
from PySide6 import QtCore, QtTest, QtWidgets
from rawtims.branding import CACHE_DIR_NAME
from rawtims_gui import main as gui
from rawtims_gui.studio.theme import build_application

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs/site/images'


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f'{CACHE_DIR_NAME}-docs-') as scratch:
        os.environ['RAWTIMS_CACHE_DIR'] = scratch
        settings = QtCore.QSettings(str(Path(scratch) / 'settings.ini'), QtCore.QSettings.Format.IniFormat)
        gui.app_settings = lambda: settings
        app = build_application([], theme_mode='light')
        app.setQuitOnLastWindowClosed(False)
        for theme in ('light', 'dark'):
            window = gui.MainWindow(restore_geometry=False)
            window.resize(1440, 900)
            window.show()
            window.set_theme(theme)
            window.open_paths([str(ROOT / 'tests/fixtures/synthetic/synthetic_ET2535_Pb_202.xls')], synchronous=True)
            window.unsaved_prompt = lambda _: 'discard'
            for name in ('review', 'rules', 'table', 'export'):
                window.set_workflow_step('Review')
                window.set_plot_mode('table' if name == 'table' else 'ratios')
                tab = 'Rules' if name == 'rules' else 'Export' if name == 'export' else 'Stats'
                window.inspector_tabs.setCurrentIndex(gui.INSPECTOR_TABS.index(tab))
                if name == 'rules':
                    window.preview_rule()
                for _ in range(8):
                    app.processEvents()
                    QtTest.QTest.qWait(25)
                window.statusBar().clearMessage()
                png = Path(scratch) / 'capture.png'
                assert window.grab().save(str(png), 'PNG')
                with Image.open(png) as image:
                    assert image.size == (1440, 900)
                    image.convert('RGB').save(OUT / f'{name}-1440x900-{theme}.webp', lossless=True)
            window.close()
            window.deleteLater()
            app.processEvents()
    print('Captured 8 synthetic app screenshots at 1440x900.')


if __name__ == '__main__':
    main()
