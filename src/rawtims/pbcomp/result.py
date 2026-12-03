"""Immutable Pb composition result and stable, portable JSON representation."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Mapping
from ._common import OUTPUT_RATIOS
from .dynamic import DynamicResult
from .inversion import InversionResult
from .spike import DoubleSpike
from .uncertainty import UncertaintyResult

ENGINE_VERSION = "pbcomp-1"
RHO_NAMES = ("rho64_74", "rho64_84", "rho76_86", "rho46_76")


@dataclass(frozen=True)
class PbCompositionResult:
    inversion: InversionResult
    uncertainty: UncertaintyResult
    ic: DynamicResult
    ds: DynamicResult
    ic_metadata: Mapping
    ds_metadata: Mapping
    spike: DoubleSpike
    parameters: Mapping
    engine_version: str = ENGINE_VERSION

    @property
    def ratios(self):
        return self.inversion.ratios

    @property
    def sigma2(self):
        return self.uncertainty.sigma2

    @property
    def rhos(self):
        return self.uncertainty.rhos

    @property
    def Vu(self):
        return self.uncertainty.Vu

    @property
    def VN(self):
        return self.uncertainty.VN

    @property
    def covariance(self):
        return self.Vu if self.parameters["scheme"] == "hamelin_linear_2025" else self.VN

    def to_dict(self):
        inv, unc = self.inversion, self.uncertainty
        return {"engine_version": self.engine_version, "parameters": dict(self.parameters),
                "spike": self.spike.to_dict(), "ic": {**self.ic_metadata, **self.ic.to_dict()},
                "ds": {**self.ds_metadata, **self.ds.to_dict()},
                "ratios": dict(zip(OUTPUT_RATIOS, map(float, self.ratios))),
                "sigma2_abs": dict(zip(OUTPUT_RATIOS, map(float, self.sigma2))),
                "rhos": dict(zip(RHO_NAMES, map(float, self.rhos))),
                "Vu": self.Vu.tolist(), "VN": self.VN.tolist(), "covariance": self.covariance.tolist(),
                "p": inv.p, "lambda": inv.lambda_, "alpha": inv.alpha, "beta": inv.beta,
                "eU": inv.eU, "eM": inv.eM,
                "linear": {"q": inv.q, "r": inv.r, "eU": inv.eU_linear, "eM": inv.eM_linear,
                           "ratios": dict(zip(OUTPUT_RATIOS, map(float, inv.linear_ratios))), "A": inv.A.tolist()},
                "hamelin_sigma2_abs": dict(zip(OUTPUT_RATIOS, map(float, unc.hamelin_sigma2))),
                "exponential_sigma2_abs": dict(zip(OUTPUT_RATIOS, map(float, unc.exponential_sigma2))),
                "residual": inv.residual.tolist(), "iterations": inv.iterations}
