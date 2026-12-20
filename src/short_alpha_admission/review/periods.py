from __future__ import annotations

import pandas as pd

from short_alpha_admission.review.core import metrics


def add_period_label(daily: pd.DataFrame, periods) -> pd.DataFrame:
    out = daily.copy()
    out["period_label"] = out["trade_date"].map(periods.label)
    return out


def period_board(daily: pd.DataFrame, periods) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame()
    frame = add_period_label(daily, periods)
    rows = []
    group_cols = [c for c in ("strategy_id", "strategy_version", "scenario_id", "period_label") if c in frame]
    for keys, group in frame.groupby(group_cols, dropna=False):
        if not isinstance(keys, tuple):
            keys = (keys,)
        row = dict(zip(group_cols, keys))
        row.update(metrics(group["net_return"]))
        row.update({
            "active_days": int(group["is_active"].sum()) if "is_active" in group else int((group["active_positions"] > 0).sum()),
            "active_day_rate": float(group["is_active"].mean()) if "is_active" in group else float((group["active_positions"] > 0).mean()),
            "avg_capital_usage": float(group["capital_usage"].mean()),
            "max_capital_usage": float(group["capital_usage"].max()),
            "avg_active_positions": float(group["active_positions"].mean()),
            "total_turnover": float(group.get("turnover", pd.Series(0, index=group.index)).sum()),
            "has_benchmark_excess": bool(
                (group["full_benchmark_excess"].notna().any() if "full_benchmark_excess" in group else False)
                or (group["net_excess"].notna().any() if "net_excess" in group else False)
            ),
            "full_excess_total": float(group.get("full_benchmark_excess", group.get("net_excess", group["net_return"])).sum()),
            "capital_matched_excess_total": float(group.get("capital_matched_excess", group.get("net_excess", group["net_return"])).sum()),
        })
        rows.append(row)
    return pd.DataFrame(rows)


def yearly_board(daily: pd.DataFrame) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame()
    frame = daily.copy()
    frame["year"] = pd.to_datetime(frame["trade_date"]).dt.year
    rows = []
    for keys, group in frame.groupby(["strategy_id", "strategy_version", "year"], dropna=False):
        row = dict(zip(["strategy_id", "strategy_version", "year"], keys))
        row.update(metrics(group["net_return"]))
        rows.append(row)
    return pd.DataFrame(rows)
