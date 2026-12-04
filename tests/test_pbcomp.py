"""Synthetic Pb measurement, CLI and legacy spike-metadata tests."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from numpy.testing import assert_allclose
from openpyxl import Workbook, load_workbook
from pbcomp_synthetic import forward, intensities, six, spike_dict, spike_toml, workbook

from rawtims.pbcomp._common import INPUT_RATIOS
from rawtims.pbcomp.dynamic import reduce_dynamic
from rawtims.pbcomp.spike import load_spike
from rawtims.readers import UnsupportedFile, open_run, read_phoenix_pb_composition
from rawtims.readers.phoenix_xlsx import INTENSITY_COLUMNS


def test_reader_metadata_hash_and_legacy_dispatch(tmp_path):
    path = workbook(tmp_path / "S1.xlsx")
    run = read_phoenix_pb_composition(path)
    assert run.file_name == "S1.xlsx"
    assert run.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (run.method_name, run.serial_number, run.analysis_filename) == ("208Pb Dyn H1-L2", "S1", "S1.TIMSDP")
    assert list(run.cycle_numbers) == list(range(1, 41))
    assert tuple(run.intensities) == INTENSITY_COLUMNS
    assert all(a.dtype == np.float64 for a in run.intensities.values())
    with pytest.raises(UnsupportedFile, match="zip container"):
        open_run(path)
    with pytest.raises(ValueError):
        run.intensities[INTENSITY_COLUMNS[0]][0] = 1


def test_reader_names_missing_columns(tmp_path):
    missing = INTENSITY_COLUMNS[1:3]
    path = workbook(tmp_path / "S1.xlsx", missing=missing)
    with pytest.raises(ValueError, match="208Pb Dyn H1-L2") as error:
        read_phoenix_pb_composition(path)
    assert all(name in str(error.value) for name in missing)


@pytest.mark.parametrize("bad", ["not_zip", "no_cycles", "bad_intensity", "fractional_cycle"])
def test_reader_refuses_invalid_workbooks(tmp_path, bad):
    path = tmp_path / "S1.xlsx"
    if bad == "not_zip":
        path.write_text("invented")
    elif bad == "no_cycles":
        book = Workbook()
        book.save(path)
        book.close()
    else:
        workbook(path)
        book = load_workbook(path)
        book["CYCLES"]["C3" if bad == "bad_intensity" else "A3"] = "bad" if bad == "bad_intensity" else 1.5
        book.save(path)
        book.close()
    with pytest.raises(ValueError):
        read_phoenix_pb_composition(path)


def test_dynamic_noiseless_ratios_and_exact_planted_masks(tmp_path):
    path = workbook(tmp_path / "S1.xlsx", noise=0.)
    result = reduce_dynamic(read_phoenix_pb_composition(path))
    assert (result.N1, result.N2, result.N3) == (40, 38, 36)
    assert np.flatnonzero(~result.intensity_mask).tolist() == [0, 1]
    assert np.flatnonzero(~result.outlier_mask).tolist() == [0, 1, 2, 3]
    assert_allclose(result.means, six([17.5, 15.5, 37.5]), rtol=0, atol=1e-12)
    original = read_phoenix_pb_composition(path)
    assert result.mean_I208S1 == np.mean(original.intensities["Pb208 S1 int"][2:])


def test_dynamic_six_cycle_independent_reference(tmp_path):
    # Six hand-chosen values in each collector sequence (not generated noise).
    data = np.array([[38., 16., 18., 1., 41., 17., 19., 35., 14., 16.],
                     [37., 15., 17., .98, 40., 16., 18., 36., 15., 17.],
                     [39., 16., 18., 1.03, 42., 17., 19., 37., 15., 17.],
                     [36., 15., 17., .96, 39., 16., 18., 34., 14., 16.],
                     [40., 17., 19., 1.06, 43., 18., 20., 38., 16., 18.],
                     [38., 16., 18., 1.01, 41., 17., 19., 36., 15., 17.]])
    arrays = dict(zip(INTENSITY_COLUMNS, data.T))
    run = read_phoenix_pb_composition(workbook(tmp_path / "S1.xlsx", arrays=arrays))
    result = reduce_dynamic(run)
    keep = data[:, 7] > .2*(data[:, 7].mean()+data[:, 7].std(ddof=1))

    def straightforward(d):
        r = [(row[1]/row[2], row[5]/row[4], row[5]/row[6], row[8]/row[7], row[3]/row[2],
              row[7]/row[9], row[0]/row[2], row[4]/row[6]) for row in d]
        r86 = np.array([(v[5]*v[6]*v[7])**(1/3) for v in r])
        avg = sum(r86)/len(r86)
        output = []
        for v, b in zip(r, r86):
            first = (v[0]*v[1]*avg)**.5
            second = (v[2]*v[3]*avg)**.5
            a = (first*second)**.5
            c = (v[4]*v[5])/avg
            output.append([1/c, a/c, b/c, 1/b, a/b, 1/a])
        return np.array(output)

    initial = straightforward(data[keep])
    mean, sd = initial[:, :2].mean(axis=0), initial[:, :2].std(axis=0, ddof=1)
    outlier = np.all((initial[:, :2] > mean-2*sd) & (initial[:, :2] < mean+2*sd), axis=1)
    final = straightforward(data[keep][outlier])
    assert np.array_equal(result.intensity_mask, keep)
    assert np.array_equal(result.outlier_mask, outlier)
    assert_allclose(result.means, final.mean(axis=0), rtol=1e-14)
    assert_allclose(result.se_pct, final.std(axis=0, ddof=1)/np.sqrt(len(final))/final.mean(axis=0)*100, rtol=1e-13)


def test_dynamic_zero_variance_and_invalid_parameters(tmp_path):
    arrays = intensities([16., 8., 32.], n=8, noise=0., low=(), outliers=(), gains=(1., 1., 1.))
    arrays = {name: np.full(8, value[0]) for name, value in arrays.items()}
    run = read_phoenix_pb_composition(workbook(tmp_path / "S1.xlsx", arrays=arrays))
    with pytest.raises(ValueError, match="zero variance"):
        reduce_dynamic(run)
    with pytest.raises(ValueError, match="min_relative"):
        reduce_dynamic(run, min_relative_intensity=-1)
    with pytest.raises(ValueError, match="outlier_sd"):
        reduce_dynamic(run, outlier_sd=0)
    with pytest.raises(ValueError, match="intensity filter"):
        reduce_dynamic(run, min_relative_intensity=100)


@pytest.mark.parametrize("kind,factor", [("1sd_rel_pct", 1), ("2sd_rel_pct", .5), ("1sd_rel", 100),
                                          ("2sd_rel", 50), ("1sd_abs", None), ("2sd_abs", None)])
def test_spike_error_conversion(tmp_path, kind, factor):
    data = spike_dict()
    ratios = data["spike"]["versions"][0]["ratios"]
    for entry in ratios.values():
        entry["uncertainty_type"] = kind
    result = load_spike(data)
    for i, entry in enumerate(ratios.values()):
        expected = entry["uncertainty"]*(factor if factor is not None else (100 if kind == "1sd_abs" else 50)/entry["value"])
        assert result.se_pct[i] == expected
    toml_spike = load_spike(spike_toml(tmp_path / "spike.toml"))
    assert toml_spike.id == "TEST-DS74" and toml_spike.version == "test-1"


def test_spike_missing_and_unknown_uncertainties():
    data = spike_dict()
    ratios = data["spike"]["versions"][0]["ratios"]
    del ratios[INPUT_RATIOS[-1]]
    with pytest.raises(ValueError, match="206Pb/207Pb"):
        load_spike(data)
    data = spike_dict()
    del data["spike"]["versions"][0]["ratios"][INPUT_RATIOS[0]]["uncertainty"]
    with pytest.raises(ValueError, match="uncertainty"):
        load_spike(data)
    data = spike_dict()
    data["spike"]["versions"][0]["ratios"][INPUT_RATIOS[0]]["uncertainty_type"] = "unknown"
    with pytest.raises(ValueError, match="unsupported"):
        load_spike(data)


def _pair(tmp_path, label="S1"):
    _, M, U, _ = forward()
    ic = workbook(tmp_path / f"{label}-IC.xlsx", U[:3], noise=2e-5, seed=74+sum(map(ord, label)))
    ds = workbook(tmp_path / f"{label}-DS.xlsx", M, noise=2e-5, seed=75+sum(map(ord, label)))
    return ic, ds


def test_cli_two_pairs_and_atomic_failure(tmp_path):
    pairs = [_pair(tmp_path, name) for name in ("S1", "S2")]
    output = tmp_path / "out.json"
    command = [sys.executable, "scripts/pbcomp_reduce.py", "--json", str(output)]
    for ic, ds in pairs:
        command += ["--pair", str(ic), str(ds)]
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], env=environment,
                             check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode == 0, process.stderr
    payload = json.loads(output.read_text())
    assert payload["format"] == "filament-pb-ratios/1"
    assert len(payload["records"]) == 2
    assert all(p["publication"]["ic"]["N1"] == 40 and p["publication"]["ds"]["N3"] == 36 for p in payload["records"])
    original = output.read_bytes()
    process = subprocess.run(command+["--pair", str(tmp_path / "missing.xlsx"), str(pairs[0][1])],
                             cwd=Path(__file__).resolve().parents[1], env=environment,
                             check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode != 0 and "missing.xlsx" in process.stderr
    assert output.read_bytes() == original


def test_cli_rejects_duplicate_original_without_traceback(tmp_path):
    original = workbook(tmp_path/'same.xlsx')
    duplicate = tmp_path/'duplicate.xlsx'
    duplicate.write_bytes(original.read_bytes())
    command = [sys.executable, 'scripts/pbcomp_reduce.py', '--pair', str(original), str(duplicate),
               '--json', str(tmp_path/'output.json')]
    process = subprocess.run(command, check=False, capture_output=True, text=True, timeout=30)
    assert process.returncode == 1 and 'distinct' in process.stderr
    assert 'Traceback' not in process.stderr


@pytest.mark.parametrize("bad", ["version_scalar", "ratios_scalar", "type_list", "no_error_type"])
def test_spike_malformed_schema_is_a_clear_error(tmp_path, bad):
    if bad == "version_scalar":
        text = '[spike]\nversions = [1]\n'
    elif bad == "ratios_scalar":
        text = '[spike]\nratios = 1\n'
    else:
        path = spike_toml(tmp_path / "spike.toml")
        text = path.read_text()
        text = text.replace('uncertainty_type = "1sd_rel_pct"', 'uncertainty_type = []' if bad == "type_list" else '', 1)
        if bad == "no_error_type":
            text = text.replace(',  }', ' }')
    path = tmp_path / "bad.toml"
    path.write_text(text)
    with pytest.raises(ValueError):
        load_spike(path)


def test_dynamic_negative_204_outlier_uses_reference_filter(tmp_path):
    arrays = intensities([17.5, 15.5, 37.5], noise=0.)
    arrays["Pb204+Hg204 S1 int"][2:4] *= -1
    result = reduce_dynamic(read_phoenix_pb_composition(workbook(tmp_path / 'S1.xlsx', arrays=arrays)))
    assert (result.N1, result.N2, result.N3) == (40, 38, 36)
    assert np.flatnonzero(~result.outlier_mask).tolist() == [0, 1, 2, 3]
    assert_allclose(result.means, six([17.5, 15.5, 37.5]), rtol=0, atol=1e-12)


def test_forced_overrides_match_frozen_v060_release_arithmetic():
    """Fixture was evaluated by e52ec8f's 0.6.0 reducer, before this implementation."""
    from rawtims.readers.phoenix_xlsx import PhoenixPbRun
    fixture = json.loads((Path(__file__).parent/'data/pbcomp-v060-forced.json').read_text())
    run = PhoenixPbRun('synthetic.xlsx', 'a'*64, 'Synthetic', 'Synthetic', 'Synthetic',
                       np.array(fixture['cycle_numbers']),
                       {k: np.array(v) for k, v in fixture['intensities'].items()})
    result = reduce_dynamic(run, mask={'8': False}, forced={'1': True, '3': True})
    expected = fixture['expected']
    assert (result.N1, result.N2, result.N3) == (40, 38, 37)
    assert not result.intensity_mask[0] and not result.outlier_mask[0]
    assert result.intensity_mask[2] and not result.outlier_mask[2]
    assert np.flatnonzero(result.forced_mask).tolist() == [0, 2]
    assert result.accepted_mask.tolist() == expected['accepted_mask']
    assert result.intensity_mask.tolist() == expected['intensity_mask']
    assert result.outlier_mask[result.intensity_mask].tolist() == expected['outlier_mask']
    assert_allclose(result.means, list(expected['means'].values()), rtol=0, atol=0)
    assert_allclose(result.se_pct, list(expected['se_pct'].values()), rtol=0, atol=0)
    assert result.mean_I208S1 == expected['mean_I208S1']
    assert not result.forced_mask.flags.writeable


@pytest.mark.parametrize('mask,forced,message', [
    ({'1': False}, {'1': True}, 'manually exclude'),
    ({}, {'8': True}, 'automatically rejected'),
    ({}, {'999': True}, 'unique cycle'),
    ({}, {'1': 1}, 'boolean'),
])
def test_forced_overrides_refuse_conflicts_and_invalid_cycles(tmp_path, mask, forced, message):
    run = read_phoenix_pb_composition(workbook(tmp_path/'Synthetic.xlsx'))
    with pytest.raises(ValueError, match=message):
        reduce_dynamic(run, mask=mask, forced=forced)


def test_forced_can_rescue_zero_width_automatic_pass(tmp_path):
    arrays = intensities([16., 8., 32.], n=8, noise=0., low=(), outliers=(), gains=(1., 1., 1.))
    arrays = {name: np.full(8, value[0]) for name, value in arrays.items()}
    run = read_phoenix_pb_composition(workbook(tmp_path/'Synthetic.xlsx', arrays=arrays))
    result = reduce_dynamic(run, forced={'1': True, '2': True})
    assert result.N3 == 2 and not result.outlier_mask.any()
    assert_allclose(result.means, six([16., 8., 32.]))
