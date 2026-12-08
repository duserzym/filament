"""Seeded UI-only specimen with explicitly invented expected covariance.

This is not an instrument calibration or a simulation validation of the model.
Engine correctness is covered separately by the decoded-acquisition tests.
"""
import hashlib
import json

import numpy as np

from rawtims.analysis import Analysis
from rawtims.expected_sigma import ExpectedSigma
from rawtims.fractions import Fraction
from rawtims.model import RawFile, Run, RunMetadata
from rawtims.readers.functions import build_functions


def synthetic_analysis(n=228, blocks=12, unavailable=False):
    rng = np.random.default_rng(61208)
    keys = ['206/204 D', '206/205 D', '207/205 D', '204/205 D', '208/205 D', '206/207 D']
    means = np.array([9499.4, 1.85283, .84, .000195, 2.5, 2.21])
    sigma = means*np.array([.002, .00045, .0007, .0018, .0006, .0007])
    values = means + rng.normal(size=(n, 6))*sigma
    block = np.minimum(np.arange(n)*blocks//n+1, blocks)
    drift_rows = np.flatnonzero(block == 5)
    values[drift_rows, 0] += np.linspace(-4, 4, len(drift_rows))*sigma[0]
    cluster_rows = np.flatnonzero(block == 9)
    signs = np.resize([-1., 1.], len(cluster_rows))
    rng.shuffle(signs)
    values[cluster_rows, 0] += signs*3*sigma[0]
    for row, col, sign in ((30, 0, 1), (65, 0, -1), (110, 0, 1), (141, 2, -1), (206, 0, 1)):
        if row < n:
            values[row, col] += 6*sign*sigma[col]
    run = Run('synthetic-distribution-ui', RawFile('/nonexistent/SYNTHETIC.xls', 'SYNTHETIC KD33-like · invented data.xls', 0, 'ab'*32, 'ionvantage_xls'),
              'Pb', RunMetadata(), tuple(build_functions(keys)), np.arange(1, n+1), block,
              np.arange(n, dtype=float), values, np.zeros(values.shape, dtype=bool))
    a = Analysis(run)
    payload = json.dumps({'fixture': 'synthetic UI covariance, not detector validation', 'n': n, 'blocks': blocks})
    a._expected_cache = ExpectedSigma(input_json=payload, input_hash=hashlib.sha256(payload.encode()).hexdigest(),
                                     reason='synthetic cached workbook has no acquisition inputs' if unavailable else '',
                                     systematic_factors={key: np.zeros((n, 0)) for key in keys},
                                     factors={} if unavailable else {key: np.eye(n)*sigma[i] for i, key in enumerate(keys)})
    return a


def install(window, **kwargs):
    a = synthetic_analysis(**kwargs)
    fraction = Fraction('SYNTHETIC KD33-like', pb=a)
    window.workspace.fractions = [fraction]
    window.fraction_list.set_fractions([fraction], None)
    window.select_run(fraction, 'Pb')
    window.set_plotted(a.run.keys, kind='ratios')
    return a
