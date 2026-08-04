from __future__ import annotations

import numpy as np
import pandas as pd


def strategy_disposition_board(
    single_strategy: pd.DataFrame,
    combo_marginal: pd.DataFrame,
) -> pd.DataFrame:
    """Turn current evidence into non-binding research dispositions.

    This is deliberately a disposition board, not a live allocator. The
    thresholds are guardrails for human review; the source PnL and paper book
    are never modified by this function.
    """
    columns = [
        "strategy_id", "strategy_version", "research_disposition",
        "standalone_ann_return", "standalone_sharpe", "standalone_max_drawdown",
        "avg_active_positions", "leave_one_out_delta_sharpe",
        "leave_one_out_delta_total_return", "reason", "application_status",
    ]
    if single_strategy is None or single_strategy.empty:
        return pd.DataFrame(columns=columns)
    single = single_strategy.copy()
    combo = combo_marginal.copy() if combo_marginal is not None else pd.DataFrame()
    if not combo.empty:
        combo = combo[combo.get("comparison", "").eq("leave_one_out")].copy()
        combo = combo.drop_duplicates("removed_strategy_id", keep="last").set_index("removed_strategy_id")
    rows = []
    for row in single.to_dict("records"):
        sid = str(row.get("strategy_id", ""))
        ann = float(row.get("ann_return", np.nan))
        sharpe = float(row.get("sharpe", np.nan))
        drawdown = float(row.get("max_drawdown", np.nan))
        positions = float(row.get("avg_active_positions", np.nan))
        marginal = combo.loc[sid] if sid in combo.index else pd.Series(dtype=object)
        delta_sharpe = float(marginal.get("delta_sharpe_vs_base", np.nan))
        delta_total = float(marginal.get("delta_total_return_vs_base", np.nan))
        if np.isfinite(sharpe) and sharpe <= -1.0 and np.isfinite(delta_sharpe) and delta_sharpe >= 0.25:
            disposition = "PAUSE_CANDIDATE"
            reason = "standalone loss is severe and removing the sleeve improves combination Sharpe"
        elif np.isfinite(sharpe) and sharpe < 0 and np.isfinite(delta_sharpe) and delta_sharpe >= 0.05:
            disposition = "REDUCE_CANDIDATE"
            reason = "standalone sleeve is weak and has positive leave-one-out improvement"
        elif np.isfinite(sharpe) and sharpe >= 0.3 and np.isfinite(delta_sharpe) and delta_sharpe <= -0.10:
            disposition = "RETAIN_PAPER"
            reason = "standalone evidence is positive and removing the sleeve worsens combination Sharpe"
        elif np.isfinite(positions) and positions < 3:
            disposition = "WATCH_THIN_ALPHA"
            reason = "low average active positions make capacity and signal scarcity material"
        else:
            disposition = "WATCH"
            reason = "evidence does not justify a stronger research disposition"
        rows.append({
            "strategy_id": sid,
            "strategy_version": row.get("strategy_version", ""),
            "research_disposition": disposition,
            "standalone_ann_return": ann,
            "standalone_sharpe": sharpe,
            "standalone_max_drawdown": drawdown,
            "avg_active_positions": positions,
            "leave_one_out_delta_sharpe": delta_sharpe,
            "leave_one_out_delta_total_return": delta_total,
            "reason": reason,
            "application_status": "HUMAN_REVIEW_ONLY_NOT_APPLIED",
        })
    return pd.DataFrame(rows, columns=columns)
