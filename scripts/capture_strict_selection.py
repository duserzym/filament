#!/usr/bin/env python3
"""Offscreen strict-selection evidence. Invented data only; no acquisitions read."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
    raise SystemExit('QT_QPA_PLATFORM=offscreen is required')
from PySide6 import QtCore, QtGui, QtWidgets
import numpy as np
from rawtims.analysis import Analysis
from rawtims.expected_sigma import ExpectedSigma
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.readers.functions import build_functions
from rawtims.analysis import replay
from rawtims.fractions import Fraction
from rawtims_gui import main as gui
from rawtims_gui.correlations import unify_dialog
from rawtims_gui.studio.theme import build_application


def synthetic_analysis(n=228):
    """Invented shared beams, matching REPORT2's clean fixture (seed 61208).

    Beam noise is illustrative, not an instrument calibration. Ratios inherit
    the common numerator/denominator noise instead of independent ratio noise.
    """
    rng = np.random.default_rng(61208)
    masses = [204, 205, 206, 207, 208, 202]
    means = np.array([195., 1e6, 1.85e6, .84e6, 2.5e6, .4e6])
    sd = np.array([.010, .002, .0015, .002, .002, .003])
    noise = rng.normal(size=(n, 6)) * sd
    common = rng.normal(0, .006, size=(n, 1))
    beams = means * np.exp(common + noise - sd**2 / 2)
    pairs = [(206, 204), (206, 207), (206, 205), (207, 205),
             (204, 205), (208, 205), (202, 205)]
    keys = [f'{a}/{b} D' for a, b in pairs]
    values = np.column_stack([beams[:, masses.index(a)] / beams[:, masses.index(b)]
                              for a, b in pairs])
    run = Run('synthetic-strict-selection',
              RawFile('/nonexistent/SYNTHETIC.xls', 'SYNTHETIC shared beams · invented data.xls',
                      0, 'ab'*32, 'ionvantage_xls'),
              'Pb', RunMetadata(sample_id='SYNTHETIC', cycles_per_block=19),
              tuple(build_functions(keys)), np.arange(1, n+1),
              np.arange(n)//19+1, np.arange(n, dtype=float), values,
              np.zeros(values.shape, dtype=bool))
    analysis = Analysis(run)
    payload = json.dumps({'fixture': 'SYNTHETIC shared beams; not detector validation', 'n': n})
    sigma = [means[masses.index(a)]/means[masses.index(b)] *
             np.sqrt(np.expm1(sd[masses.index(a)]**2 + sd[masses.index(b)]**2))
             for a, b in pairs]
    analysis._expected_cache = ExpectedSigma(
        input_json=payload, input_hash=hashlib.sha256(payload.encode()).hexdigest(),
        systematic_factors={key: np.zeros((n, 0)) for key in keys},
        factors={key: np.eye(n)*sigma[i] for i, key in enumerate(keys)})
    return analysis


def install(window, n=228):
    analysis = synthetic_analysis(n)
    fraction = Fraction('SYNTHETIC shared beams', pb=analysis)
    window.workspace.fractions = [fraction]
    window.fraction_list.set_fractions([fraction], None)
    window.select_run(fraction, 'Pb')
    window.set_plotted(analysis.run.keys, kind='ratios')
    return analysis


def settle(app):
    for _ in range(8):
        app.processEvents()


def capture_overlay(window, dialog, path):
    """Capture the actual non-modal child above its filtering-page backdrop."""
    dialog.move(window.mapToGlobal(QtCore.QPoint((window.width()-dialog.width())//2, 160)))
    settle(QtWidgets.QApplication.instance())
    pixmap = window.grab()
    painter = QtGui.QPainter(pixmap)
    painter.drawPixmap(window.mapFromGlobal(dialog.pos()), dialog.grab())
    painter.end()
    assert pixmap.save(str(path))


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
        window.distribution_workspace.selection_help_button.click()
        capture_overlay(window, window.selection_help_dialog, output/'06-selection-helper-filtering-page.png')
        window.selection_help_dialog.close()
        # Exercise the real GUI preview handler and engine refusal. The obsolete
        # per-ratio option is intentionally hidden in ordinary use.
        window.rules_panel.set_rule('legacy_two_sigma')
        parameters = window.rules_panel.parameters
        window.rules_panel.parameters = lambda: {**parameters(), 'per_ratio': True}
        window.preview_rule()
        window.rules_panel.parameters = parameters
        box = window.selection_blocked_dialog
        settle(app)
        assert box.grab().save(str(output/'03-strict-split-refused.png'))
        capture_overlay(window, box, output/'07-blocked-selection-filtering-page.png')
        box.close()
        window.set_plot_mode('ratios')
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
