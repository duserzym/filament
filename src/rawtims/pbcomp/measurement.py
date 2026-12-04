"""Immutable measured IC/DS run statistics, with no composition calculation."""
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .dynamic import DynamicResult, reduce_dynamic

ENGINE_VERSION = 'pb-ratios-1'


@dataclass(frozen=True)
class PbMeasurementResult:
    ic: DynamicResult
    ds: DynamicResult
    ic_metadata: Mapping
    ds_metadata: Mapping
    parameters: Mapping
    engine_version: str = ENGINE_VERSION

    def to_dict(self):
        return {'engine_version': self.engine_version, 'parameters': dict(self.parameters),
                'ic': {**self.ic_metadata, **self.ic.to_dict()},
                'ds': {**self.ds_metadata, **self.ds.to_dict()}}


def measure_pair(ic, ds, *, min_relative_intensity=.2, outlier_sd=2., ic_mask=None, ds_mask=None,
                 ic_forced=None, ds_forced=None):
    options = {'min_relative_intensity': float(min_relative_intensity), 'outlier_sd': float(outlier_sd)}

    def metadata(run):
        return MappingProxyType({**{k: getattr(run, k) for k in (
            'file_name', 'sha256', 'method_name', 'serial_number', 'analysis_filename')},
            'cycle_numbers': tuple(map(int, run.cycle_numbers))})

    parameters = {**options, 'reduction_algorithm': ENGINE_VERSION,
                  'mask_policy': 'automatic_and_manual',
                  'masks': {'ic': dict(ic_mask or {}), 'ds': dict(ds_mask or {})}}
    if any((ic_forced or {}).values()) or any((ds_forced or {}).values()):
        parameters.update(mask_policy='automatic_and_manual_or_forced',
                          forced={'ic': dict(ic_forced or {}), 'ds': dict(ds_forced or {})})
    return PbMeasurementResult(reduce_dynamic(ic, **options, mask=ic_mask, forced=ic_forced),
                               reduce_dynamic(ds, **options, mask=ds_mask, forced=ds_forced),
                               metadata(ic), metadata(ds), MappingProxyType(parameters))
