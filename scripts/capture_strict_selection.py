#!/usr/bin/env python3
"""Offscreen strict-selection evidence. Invented data only; no acquisitions read."""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import sys
import tempfile

if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
    raise SystemExit('QT_QPA_PLATFORM=offscreen is required')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tests'))
from PySide6 import QtCore, QtWidgets
from synthetic_distributions import install
from rawtims.analysis import replay
from rawtims.fractions import Fraction
from rawtims_gui import main as gui
from rawtims_gui.correlations import unify_dialog
from rawtims_gui.studio.theme import build_application


def settle(app):
    for _ in range(8):
        app.processEvents()


def capture(output):
    output.mkdir(parents=True, exist_ok=True)
    app = build_application(['synthetic-strict-selection-capture'], theme_mode='light')
    with tempfile.TemporaryDirectory(prefix='strict-selection-shots-') as temp:
        settings=QtCore.QSettings(str(Path(temp)/'settings.ini'), QtCore.QSettings.Format.IniFormat)
        gui.app_settings=lambda: settings
        window=gui.MainWindow(restore_geometry=False)
        window.resize(1512,982)
        window.show()
        a=install(window, n=228)
        a.toggle_cycles([4,7,12], ['208/205 D'], False)
        window._after_edit()
        window.statusBar().showMessage('SYNTHETIC · invented values · strict selection and independent loose 208/205')
        settle(app)
        assert window.grab().save(str(output/'01-main-correlation-matrix.png'))
        window.open_distributions('206/204 D')
        window.distribution_workspace.refresh_heavy()
        settle(app)
        assert window.grab().save(str(output/'02-focused-distribution-correlations.png'))
        window.set_plot_mode('ratios')
        try:
            a.propose_legacy_two_sigma(per_ratio=True)
        except ValueError as error:
            box=QtWidgets.QMessageBox(QtWidgets.QMessageBox.Icon.Information, 'Strict selection protected', str(error), parent=window)
            box.setInformativeText('Use a strict-group rule preview. Detection remains per ratio; applying any strict flag rejects that cycle throughout the strict group.')
            box.show()
            settle(app)
            assert box.grab().save(str(output/'03-strict-split-refused.png'))
            box.close()
        key=a.group_keys[0]
        frozen=replay(a.run, [{'op':'toggle_cycles','cycles':[4,7],'keys':[key],'include':False,
                              'changed':[[4,key],[7,key]]}])
        fraction=Fraction('SYNTHETIC frozen legacy project',pb=frozen)
        window.workspace.fractions=[fraction]
        window.fraction_list.set_fractions([fraction],None)
        window.select_run(fraction,'Pb')
        settle(app)
        assert window.grab().save(str(output/'04-frozen-legacy-parent.png'))
        dialog=unify_dialog(window,frozen)
        dialog.show()
        settle(app)
        assert dialog.grab().save(str(output/'05-unify-selection-before-after.png'))
        dialog.close()
        window.unsaved_prompt=lambda _: 'discard'
        window.close()
        window.deleteLater()
        app.sendPostedEvents(None,QtCore.QEvent.Type.DeferredDelete)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    capture(parser.parse_args().output)
