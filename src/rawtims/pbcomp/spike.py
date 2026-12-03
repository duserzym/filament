"""Load a versioned, explicitly uncertain 207Pb–204Pb double spike."""
from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import tomllib
import numpy as np
from ._common import INPUT_RATIOS, readonly


@dataclass(frozen=True)
class DoubleSpike:
    id: str
    version: str
    spike_type: str
    values: np.ndarray
    se_pct: np.ndarray

    def to_dict(self):
        return {"id": self.id, "version": self.version, "spike_type": self.spike_type,
                "ratios": {name: {"value": float(value), "uncertainty": float(error),
                                   "uncertainty_type": "1sd_rel_pct"}
                           for name, value, error in zip(INPUT_RATIOS, self.values, self.se_pct)}}


def _percent_sd(value, uncertainty, kind):
    factors = {"1sd_rel_pct": 1., "2sd_rel_pct": .5, "1se_rel_pct": 1., "2se_rel_pct": .5,
               "1sd_abs": 100/value, "2sd_abs": 50/value,
               "1se_abs": 100/value, "2se_abs": 50/value,
               "1sd_rel": 100., "2sd_rel": 50., "1se_rel": 100., "2se_rel": 50.}
    if not isinstance(kind, str) or kind not in factors:
        raise ValueError(f"unsupported spike uncertainty_type: {kind}")
    return uncertainty*factors[kind]


def load_spike(source: str | Path | Mapping, *, version: str | None = None) -> DoubleSpike:
    """Read a registry TOML or dictionary; use the final version by default.

    Supported errors are 1sd/2sd (or 1se/2se) with _rel_pct, _rel (fraction),
    or _abs suffixes. No uncertainty is inferred when one is missing.
    """
    if isinstance(source, Mapping):
        data = source
    else:
        with Path(source).open("rb") as handle:
            data = tomllib.load(handle)
    if not isinstance(data, Mapping):
        raise ValueError("spike source must be a table")
    spike = data.get("spike", data)
    if not isinstance(spike, Mapping):
        raise ValueError("spike must be a table")
    versions = spike.get("versions")
    if versions is not None:
        if not isinstance(versions, list) or not versions:
            raise ValueError("spike versions must be a nonempty list")
        if any(not isinstance(v, Mapping) for v in versions):
            raise ValueError("each spike version must be a table")
        choices = [v for v in versions if version is None or str(v.get("version")) == version]
        if not choices:
            raise ValueError(f"spike version not found: {version}")
        selected = choices[-1]
    else:
        selected = spike
    ratios = selected.get("ratios", {})
    if not isinstance(ratios, Mapping):
        raise ValueError("spike ratios must be a table")
    missing = [name for name in INPUT_RATIOS if name not in ratios]
    if missing:
        raise ValueError(f"spike missing ratios: {', '.join(missing)}")
    values, errors = [], []
    for name in INPUT_RATIOS:
        entry = ratios[name]
        if not isinstance(entry, Mapping) or any(key not in entry for key in ("value", "uncertainty", "uncertainty_type")):
            raise ValueError(f"spike {name} requires value, uncertainty and uncertainty_type")
        try:
            value, error = float(entry["value"]), float(entry["uncertainty"])
        except (ValueError, TypeError) as exc:
            raise ValueError(f"spike {name}: invalid value or uncertainty") from exc
        if not np.isfinite(value) or value <= 0 or not np.isfinite(error) or error < 0:
            raise ValueError(f"spike {name}: value must be positive and uncertainty nonnegative, both finite")
        values.append(value)
        errors.append(_percent_sd(value, error, entry["uncertainty_type"]))
    spike_type = str(spike.get("spike_type", "74"))
    if spike_type != "74":
        raise ValueError("Pb composition requires spike_type 74")
    return DoubleSpike(str(spike.get("id", "")), str(selected.get("version", "")), spike_type,
                       readonly(values), readonly(errors))
