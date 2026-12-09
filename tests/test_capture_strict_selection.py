"""The docs screenshot fixture must preserve beam-derived ratio identities."""
import runpy
from pathlib import Path

import numpy as np


def test_screenshot_ratios_share_synthetic_beams(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    capture = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/capture_strict_selection.py'))
    a = capture['synthetic_analysis']()
    column = lambda key: a.column(key + ' D')
    np.testing.assert_allclose(column('206/204') * column('204/205'), column('206/205'), rtol=1e-14)
    np.testing.assert_allclose(column('206/207') * column('207/205'), column('206/205'), rtol=1e-14)
    assert -.98 < np.corrcoef(column('206/204'), column('204/205'))[0, 1] < -.95
    assert -.62 < np.corrcoef(column('206/207'), column('207/205'))[0, 1] < -.52
    assert 'SYNTHETIC' in a.run.raw.name
    assert '202/205 D' in a.keys
