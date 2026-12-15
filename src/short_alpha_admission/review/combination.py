from __future__ import annotations

import pandas as pd

from short_alpha_admission.review.core import metrics
from short_alpha_admission.review.overlap import pnl_overlap


def _active_weights(weights: dict[str, float]) -> dict[str, float]:
    """Only positive allocations participate in the base portfolio."""
    return {strategy_id: float(weight) for strategy_id, weight in weights.items() if float(weight) > 0}


def _portfolio(daily: pd.DataFrame, weights: dict[str, float]) -> pd.DataFrame:
    frame = daily.copy()
    frame["weight"] = pd.to_numeric(frame["strategy_id"].map(weights), errors="coerce").fillna(0.0).astype(float)
    frame["weighted_return"] = pd.to_numeric(frame["net_return"], errors="coerce").fillna(0.0) * frame["weight"]
    usage = frame["capital_usage"] if "capital_usage" in frame.columns else 0.0
    frame["weighted_usage"] = pd.to_numeric(usage, errors="coerce").fillna(0.0) * frame["weight"]
    return frame.groupby("trade_date", as_index=False).agg(
        net_return=("weighted_return", "sum"), capital_usage=("weighted_usage", "sum"),
    )


def _crash_overlap(daily: pd.DataFrame, weights: dict[str, float]) -> float:
    """Return the weighted mean pairwise crash-day Jaccard for a sleeve.

    The old implementation emitted a constant zero, which made the marginal
    board look complete while hiding the very risk it was meant to compare.
    Diagonal rows are excluded; a one-sleeve portfolio has no pairwise overlap.
    """
    active = {sid: float(weight) for sid, weight in weights.items() if float(weight) > 0}
    if len(active) < 2:
        return 0.0
    frame = daily[daily["strategy_id"].isin(active)].copy()
    board = pnl_overlap(frame)
    if board.empty:
        return 0.0
    board = board[board["left_strategy_id"] != board["right_strategy_id"]].copy()
    if board.empty:
        return 0.0
    board["pair_weight"] = board.apply(
        lambda row: min(active.get(str(row["left_strategy_id"]), 0.0),
                        active.get(str(row["right_strategy_id"]), 0.0)), axis=1,
    )
    total = float(board["pair_weight"].sum())
    return float((board["same_crash_jaccard"].fillna(0.0) * board["pair_weight"]).sum() / total) if total else 0.0


def _row_with_deltas(
    portfolio: pd.DataFrame,
    base: pd.DataFrame,
    base_metrics: dict,
    base_max_dd: float,
    crash_overlap: float,
    base_crash_overlap: float,
) -> dict[str, float]:
    current = metrics(portfolio["net_return"])
    worst_dates = set(base.nsmallest(min(5, len(base)), "net_return")["trade_date"])
    base_worst = float(base.loc[base["trade_date"].isin(worst_dates), "net_return"].sum())
    current_worst = float(portfolio.loc[portfolio["trade_date"].isin(worst_dates), "net_return"].sum())
    return {
        **current,
        "delta_sharpe_vs_base": current.get("sharpe", 0.0) - base_metrics.get("sharpe", 0.0),
        "delta_total_return_vs_base": current.get("total_return", 0.0) - base_metrics.get("total_return", 0.0),
        "delta_max_drawdown": current.get("max_drawdown", 0.0) - base_max_dd,
        "delta_crash_overlap_vs_base": crash_overlap - base_crash_overlap,
        "delta_worst_5_dates_return": current_worst - base_worst,
        "delta_capacity_usage_vs_base": float(portfolio["capital_usage"].mean() - base["capital_usage"].mean()),
    }


def combination_board(
    daily: pd.DataFrame,
    weights: dict[str, float],
    candidate_weights: dict[str, list[float]] | None = None,
) -> pd.DataFrame:
    """Evaluate leave-one-out and predeclared cash-funded add-one candidates.

    No candidate is inferred from performance.  Add-one experiments retain the
    existing active allocations and consume only explicitly available cash.
    """
    if daily.empty:
        return pd.DataFrame()
    base_weights = _active_weights(weights)
    if sum(base_weights.values()) > 1.000001:
        raise ValueError("base portfolio weights exceed 100%")
    base = _portfolio(daily[daily.strategy_id.isin(base_weights)], base_weights)
    base_metrics = metrics(base["net_return"])
    base_max_dd = base_metrics.get("max_drawdown", 0.0)
    base_crash_overlap = _crash_overlap(daily, base_weights)
    rows: list[dict[str, object]] = [{
        "comparison": "base", "removed_strategy_id": "", "candidate_strategy_id": "",
        "candidate_weight": 0.0, "cash_weight": 1.0 - sum(base_weights.values()),
        **base_metrics, "delta_sharpe_vs_base": 0.0, "delta_total_return_vs_base": 0.0,
        "delta_max_drawdown": 0.0, "delta_worst_5_dates_return": 0.0,
        "delta_crash_overlap_vs_base": 0.0,
        "delta_capacity_usage_vs_base": 0.0,
    }]
    if not base_weights:
        # Shadow-only books have no live portfolio to perturb.  Emit an
        # explicit per-strategy observation row instead of pretending the
        # marginal experiment is missing.
        for candidate in sorted(set(daily["strategy_id"])):
            rows.append({
                "comparison": "observation_only", "removed_strategy_id": "",
                "candidate_strategy_id": candidate, "candidate_weight": 0.0,
                "cash_weight": 1.0, "n_days": int(daily[daily.strategy_id.eq(candidate)]["trade_date"].nunique()),
                "evidence_status": "not_applicable_observation_only",
                "delta_sharpe_vs_base": 0.0, "delta_total_return_vs_base": 0.0,
                "delta_max_drawdown": 0.0, "delta_worst_5_dates_return": 0.0,
                "delta_crash_overlap_vs_base": 0.0, "delta_capacity_usage_vs_base": 0.0,
            })
    for removed in sorted(base_weights):
        remaining = {key: value for key, value in base_weights.items() if key != removed}
        row = {"comparison": "leave_one_out", "removed_strategy_id": removed,
               "candidate_strategy_id": "", "candidate_weight": 0.0,
               "cash_weight": 1.0 - sum(remaining.values())}
        rem_portfolio = (
            _portfolio(daily[daily.strategy_id.isin(remaining)], remaining)
            if remaining
            else pd.DataFrame({"trade_date": base["trade_date"], "net_return": 0.0, "capital_usage": 0.0})
        )
        row.update(_row_with_deltas(
            rem_portfolio, base,
            base_metrics, base_max_dd, _crash_overlap(daily, remaining), base_crash_overlap,
        ))
        rows.append(row)
    grids = candidate_weights or {}
    for candidate, grid in sorted(grids.items()):
        if candidate in base_weights or candidate not in set(daily["strategy_id"]):
            continue
        for weight in grid:
            weight = float(weight)
            augmented = {**base_weights, candidate: weight}
            if weight <= 0 or sum(augmented.values()) > 1.000001:
                continue
            row = {"comparison": "add_one", "removed_strategy_id": "",
                   "candidate_strategy_id": candidate, "candidate_weight": weight,
                   "cash_weight": 1.0 - sum(augmented.values())}
            row.update(_row_with_deltas(
                _portfolio(daily[daily.strategy_id.isin(augmented)], augmented), base,
                base_metrics, base_max_dd, _crash_overlap(daily, augmented), base_crash_overlap,
            ))
            rows.append(row)
    return pd.DataFrame(rows)


def add_one_board(
    base_daily: pd.DataFrame,
    base_weights: dict[str, float],
    candidate_id: str,
    candidate_daily: pd.DataFrame,
    candidate_weights: list[float] | None = None,
) -> pd.DataFrame:
    combined = pd.concat([base_daily, candidate_daily], ignore_index=True)
    return combination_board(
        combined,
        base_weights,
        {candidate_id: candidate_weights or [0.05, 0.10, 0.15, 0.20]},
    )
