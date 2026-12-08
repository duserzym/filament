"""Optional, versioned engine provenance shared by contract and cycle exports."""
import math

from rawtims.branding import EXPECTED_SPREAD_FORMAT, FILTER_RULE_FORMAT
from rawtims.expected_sigma import array_hash, canonical_json
from rawtims.rules import EXPECTED_RULES


def filter_rule_json(analysis):
    operations = list(analysis._history_view())
    if not any(op.get("rule") in EXPECTED_RULES for op in operations):
        return ""
    return canonical_json({"schema": FILTER_RULE_FORMAT, "scope": "run", "operations": operations,
                           "source_sha256": analysis.run.raw.sha256, "raw_inputs": analysis.run.provenance.get("raw_inputs", {}),
                           "data_hash": array_hash(analysis.values), "mask_hash": array_hash(analysis.effective),
                           "cycle_mask_hash": array_hash(analysis.included), "block_mask_hash": array_hash(analysis.block_included),
                           "noise_inputs": analysis.run.provenance.get("expected_sigma_inputs", {}),
                           "rejected": analysis.rejected_summary()})


def spread_json(analysis):
    model = analysis.expected_sigma()
    ratios = {}
    def summary(stats):
        return {"n": stats.n, "nu": stats.nu, "spread": stats.spread if math.isfinite(stats.spread) else None,
                "spread_95_interval": [v if math.isfinite(v) else None for v in stats.spread_interval],
                "flags": list(stats.flags), "reason": stats.reason}
    for key in analysis.ratio_keys:
        if key not in model.factors:
            ratios[key] = {"reason": model.reasons.get(key, model.reason)}
            continue
        stats = analysis.distribution(key)
        ratios[key] = {"run": summary(stats.run), "blocks": {str(k): summary(v) for k, v in stats.blocks.items()}}
    return canonical_json({"schema": EXPECTED_SPREAD_FORMAT, "model_id": model.model_id,
                           "input_hash": model.input_hash, "mask_hash": array_hash(analysis.effective),
                           "population": "current retained cycles (post-selection diagnostics)",
                           "reason": model.reason, "ratios": ratios})
