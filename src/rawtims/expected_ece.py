"""Versioned, synthetic conditional-variance calibration for integration ECE."""
import json
from functools import lru_cache
from importlib.resources import files


class ECEUnavailable(ValueError):
    pass


@lru_cache(maxsize=1)
def calibration():
    return json.loads(files('rawtims').joinpath('resources/expected_ece_v1.json').read_text())


def variance_multiplier(n, retained, sigma, max_percent):
    if retained == n or max_percent == 0:
        return 1.0
    record = calibration()
    entry = record['tables'].get(str(n), {}).get(str(retained))
    if sigma != record['sigma'] or max_percent != record['max_percent'] or entry is None or entry['count'] < 500:
        raise ECEUnavailable(f'ECE selection {retained}/{n} at sigma={sigma:g}, max_percent={max_percent:g} lacks a validated conditional-variance calibration')
    return entry['scale']
