"""Legacy composition kernel retained only for ID-TIMS transfer and regression tests."""
from __future__ import annotations

from pathlib import Path
from types import MappingProxyType

from rawtims.readers import read_phoenix_pb_composition
from rawtims.readers.phoenix_xlsx import PhoenixPbRun

from .dynamic import reduce_dynamic
from .inversion import invert
from .result import PbCompositionResult
from .spike import DoubleSpike, load_spike
from .uncertainty import propagate


def reduce_pair(ic: PhoenixPbRun | str | Path, ds: PhoenixPbRun | str | Path,
                spike: DoubleSpike | dict | str | Path, *, scheme="hamelin_linear_2025",
                min_relative_intensity=0.2, outlier_sd=2.0, legacy_epsilon_mass=False,
                ic_mask=None, ds_mask=None) -> PbCompositionResult:
    """Reduce one IC/DS pair with explicit run provenance and both covariances."""
    ic = ic if isinstance(ic, PhoenixPbRun) else read_phoenix_pb_composition(ic)
    ds = ds if isinstance(ds, PhoenixPbRun) else read_phoenix_pb_composition(ds)
    spike = spike if isinstance(spike, DoubleSpike) else load_spike(spike)
    options = {"min_relative_intensity": float(min_relative_intensity), "outlier_sd": float(outlier_sd)}
    ic_summary = reduce_dynamic(ic, **options, mask=ic_mask)
    ds_summary = reduce_dynamic(ds, **options, mask=ds_mask)
    solution = invert(spike.values[:3], ds_summary.means[:3], ic_summary.means,
                      legacy_epsilon_mass=legacy_epsilon_mass)
    uncertainty = propagate(spike.values[:3], ds_summary.means[:3], ic_summary.means,
                            spike.se_pct, ds_summary.se_pct, ic_summary.se_pct, solution, scheme=scheme)

    def metadata(run):
        return MappingProxyType({"file_name": run.file_name, "sha256": run.sha256,
                                 "method_name": run.method_name, "serial_number": run.serial_number,
                                 "analysis_filename": run.analysis_filename,
                                 "cycle_numbers": tuple(map(int, run.cycle_numbers))})

    parameters = MappingProxyType({"scheme": scheme, **options, "legacy_epsilon_mass": bool(legacy_epsilon_mass)})
    if ic_mask or ds_mask:
        parameters = MappingProxyType({**parameters, 'masks': {'ic': dict(ic_mask or {}), 'ds': dict(ds_mask or {})}})
    return PbCompositionResult(solution, uncertainty, ic_summary, ds_summary, metadata(ic), metadata(ds), spike, parameters)


__all__ = ["DoubleSpike", "PbCompositionResult", "load_spike", "reduce_pair"]
