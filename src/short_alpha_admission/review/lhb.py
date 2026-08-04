from __future__ import annotations

import pandas as pd


def lhb_diagnosis_board(
    executions: pd.DataFrame,
    daily: pd.DataFrame,
    strategy_prefix: str = "lhb",
) -> pd.DataFrame:
    """Break LHB outcomes by the dimensions that can explain the loss.

    The outcome is the strategy daily net return on the entry date, scaled by
    filled weight. It is deliberately labelled contextual rather than a
    per-order attribution because overlapping three-day holdings share PnL.
    """
    if executions.empty or daily.empty or "strategy_id" not in executions:
        return pd.DataFrame()
    orders = executions[executions["strategy_id"].astype(str).str.startswith(strategy_prefix)].copy()
    if orders.empty:
        return pd.DataFrame()
    orders["entry_date"] = pd.to_datetime(orders["entry_date"])
    daily = daily.copy()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    keep = ["strategy_id", "trade_date", "net_return"]
    orders = orders.merge(daily[keep], left_on=["strategy_id", "entry_date"], right_on=["strategy_id", "trade_date"], how="left")
    filled_weight = pd.to_numeric(orders["filled_weight"], errors="coerce").fillna(0) if "filled_weight" in orders else pd.Series(0.0, index=orders.index)
    orders["outcome_context"] = pd.to_numeric(orders["net_return"], errors="coerce") * filled_weight
    dimensions = [
        "grade", "inst_hint", "signal_limit_up", "gap_risk", "tradeability",
        "can_enter", "reject_reason", "signal_type", "hold_days", "reason_text",
    ]
    rows = []
    for dimension in dimensions:
        if dimension not in orders:
            continue
        values = orders[dimension].astype("string").fillna("UNKNOWN").astype(str)
        grouped = orders.assign(_dimension=values).groupby(["strategy_id", "_dimension"], dropna=False)
        for (sid, value), part in grouped:
            rows.append({
                "strategy_id": sid,
                "diagnostic_dimension": dimension,
                "diagnostic_value": value[:160],
                "n_signals": int(len(part)),
                "tradable_rate": float(part["can_enter"].mean()) if "can_enter" in part else None,
                "mean_fill_ratio": float(pd.to_numeric(part.get("fill_ratio"), errors="coerce").mean()) if "fill_ratio" in part else None,
                "mean_open_gap": float(pd.to_numeric(part.get("open_gap"), errors="coerce").mean()) if "open_gap" in part else None,
                "context_outcome_sum": float(part["outcome_context"].sum()),
                "context_outcome_mean": float(part["outcome_context"].mean()),
            })
    return pd.DataFrame(rows)


def lhb_horizon_diagnosis_board(holdings: pd.DataFrame) -> pd.DataFrame:
    """Compare the first one to three held days for the LHB sleeve.

    Contributions are normalized by portfolio weight when available, so this
    reports sleeve-level behavior rather than the current allocation size.
    Only tranches with a positive filled entry notional are included.
    """
    if holdings.empty or "strategy_id" not in holdings or "day_index" not in holdings:
        return pd.DataFrame()
    frame = holdings[holdings["strategy_id"].eq("lhb_overlay")].copy()
    required = {"tranche_id", "net_contribution", "day_index", "entry_filled_notional"}
    if frame.empty or not required.issubset(frame.columns):
        return pd.DataFrame()
    frame["entry_filled_notional"] = pd.to_numeric(frame["entry_filled_notional"], errors="coerce").fillna(0.0)
    filled_ids = frame.groupby("tranche_id")["entry_filled_notional"].max()
    frame = frame[frame["tranche_id"].isin(filled_ids[filled_ids.gt(0)].index)].copy()
    if frame.empty:
        return pd.DataFrame()
    frame["net_contribution"] = pd.to_numeric(frame["net_contribution"], errors="coerce").fillna(0.0)
    if "portfolio_weight" in frame:
        allocation = pd.to_numeric(frame["portfolio_weight"], errors="coerce")
        frame["sleeve_contribution"] = frame["net_contribution"].div(allocation.where(allocation.gt(0), 1.0))
    else:
        frame["sleeve_contribution"] = frame["net_contribution"]
    frame["day_index"] = pd.to_numeric(frame["day_index"], errors="coerce")
    rows = []
    for horizon in (1, 2, 3):
        grouped = frame[frame["day_index"].lt(horizon)].groupby("tranche_id")["sleeve_contribution"].sum()
        if grouped.empty:
            continue
        rows.append({
            "strategy_id": "lhb_overlay",
            "horizon_days": horizon,
            "filled_tranches": int(grouped.size),
            "mean_sleeve_contribution": float(grouped.mean()),
            "median_sleeve_contribution": float(grouped.median()),
            "win_rate": float(grouped.gt(0).mean()),
            "total_sleeve_contribution": float(grouped.sum()),
            "evidence_status": "ok" if len(grouped) >= 100 else "small_sample",
        })
    return pd.DataFrame(rows)
