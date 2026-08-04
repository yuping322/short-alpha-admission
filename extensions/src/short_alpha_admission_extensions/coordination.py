"""Optional cross-strategy coordination supplied by the extension project.

The stable runner only asks the installed extension catalog for a coordinator;
strategy-specific IDs and merge rules stay here with the strategies that own
them.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .strategies.e5c import (
    compute_cross_strategy_synergy,
    compute_cross_strategy_weights,
    merge_strategy_signals,
)


def coordinate_signals(
    core_signals: dict[str, pd.DataFrame],
    staging: Path,
) -> tuple[dict[str, pd.DataFrame], list[dict[str, str]]]:
    """Apply the extension's optional coordination rules transactionally."""
    if "e5c" not in core_signals:
        return core_signals, []

    original = core_signals["e5c"]
    candidate = original.copy()
    warnings: list[dict[str, str]] = []
    pending: list[tuple[str, pd.DataFrame]] = []
    try:
        for target_id in ("structure_repair", "moneyflow_confirm"):
            if target_id not in core_signals:
                continue
            double_gated = compute_cross_strategy_weights(
                candidate, core_signals[target_id], double_gate_mode="e5c_filter",
            )
            if not double_gated.empty:
                candidate = double_gated
            synergy = compute_cross_strategy_synergy(candidate, core_signals[target_id])
            pending.append((f"synergy_double_gate_{target_id}.parquet", pd.DataFrame([{
                "target_id": target_id, "mode": "double_gate_boost", **synergy,
            }])))
        if "industry_heat" in core_signals:
            merged, merge_report = merge_strategy_signals(candidate, core_signals["industry_heat"])
            if not merged.empty:
                candidate = merged
            pending.append(("merge_report_industry_heat.parquet", merge_report))
            synergy = compute_cross_strategy_synergy(candidate, core_signals["industry_heat"])
            pending.append(("synergy_industry_heat.parquet", pd.DataFrame([{
                "target_id": "industry_heat", "mode": "overlap_removal", **synergy,
            }])))
        target_dir = staging / "strategies" / "e5c"
        target_dir.mkdir(parents=True, exist_ok=True)
        for name, frame in pending:
            frame.to_parquet(target_dir / name, index=False)
        result = dict(core_signals)
        result["e5c"] = candidate
        return result, warnings
    except (KeyError, ValueError, TypeError, OSError) as exc:
        warnings.append({
            "phase": "cross_strategy_coordination", "target": "e5c",
            "exception_type": type(exc).__name__, "message": str(exc),
            "fallback_action": "preserve_original_signal",
        })
        return {**core_signals, "e5c": original}, warnings


__all__ = ["coordinate_signals"]
