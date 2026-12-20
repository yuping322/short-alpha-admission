from __future__ import annotations

import pandas as pd

from short_alpha_admission.review.core import metrics
from short_alpha_admission.review.periods import add_period_label


def execution_board(
    executions: pd.DataFrame,
    daily: pd.DataFrame,
    periods,
    *,
    holdings: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if executions.empty:
        return pd.DataFrame()
    e = executions.copy()
    e["period_label"] = e["signal_date"].map(periods.label)
    rows = []
    for keys, group in e.groupby(["strategy_id", "strategy_version", "scenario_id", "period_label"], dropna=False):
        sid, version, scenario, period = keys
        d = daily[(daily["strategy_id"] == sid) & (daily["strategy_version"] == version)]
        if "scenario_id" in d:
            d = d[d["scenario_id"].eq(scenario)]
        d = add_period_label(d, periods) if not d.empty else d
        d = d[d["period_label"].eq(period)] if not d.empty else d
        reject = group.loc[~group["can_enter"], "reject_reason"].value_counts().to_dict()
        row = {
            "strategy_id": sid, "strategy_version": version, "scenario_id": scenario, "period_label": period,
            "signal_count": int(len(group)), "tradable_signal_rate": float(group["can_enter"].mean()),
            "fill_ratio": float(group["fill_ratio"].fillna(0).mean()),
            "requested_notional": float(group["requested_notional"].sum()),
            "filled_notional": float(group["filled_notional"].sum()),
            "max_capital_usage": float(d["capital_usage"].max()) if not d.empty else 0.0,
            "mean_open_gap": float(group["open_gap"].mean()),
            "mean_entry_price": float(group["entry_price"].mean()),
            "reject_reasons": ";".join(f"{k}={v}" for k, v in sorted(reject.items())),
        }
        if holdings is not None and not holdings.empty and "exit_status" in holdings.columns:
            h = holdings[
                (holdings.get("strategy_id") == sid)
                & (holdings.get("strategy_version") == version)
            ]
            if "scenario_id" in h.columns:
                h = h[h["scenario_id"].eq(scenario)]
            if not h.empty and "tranche_id" in h.columns:
                tranches = h.drop_duplicates(subset=["tranche_id"])
                untradable_mask = tranches["exit_status"].astype(str).str.endswith("pending_untradable")
                total_w = float(pd.to_numeric(tranches["weight"], errors="coerce").fillna(0.0).sum())
                untradable_w = float(pd.to_numeric(tranches.loc[untradable_mask, "weight"], errors="coerce").fillna(0.0).sum())
                row["pending_untradable_count"] = int(untradable_mask.sum())
                row["pending_untradable_weight_pct"] = untradable_w / total_w if total_w > 0.0 else 0.0
            else:
                row["pending_untradable_count"] = 0
                row["pending_untradable_weight_pct"] = 0.0
        if not d.empty:
            row.update({f"pnl_{key}": value for key, value in metrics(d["net_return"]).items()})
        rows.append(row)
    return pd.DataFrame(rows)


def capacity_board(executions: pd.DataFrame, daily: pd.DataFrame, periods) -> pd.DataFrame:
    if executions.empty:
        return pd.DataFrame()
    rows = []
    group_cols = ["strategy_id"] + (["participation_rate"] if "participation_rate" in executions else [])
    for keys, group in executions.groupby(group_cols, dropna=False):
        if not isinstance(keys, tuple):
            keys = (keys,)
        row = dict(zip(group_cols, keys))
        filled_notional = float(group["filled_notional"].fillna(0).sum())
        requested_notional = (
            float(group["requested_notional"].fillna(0).sum())
            if "requested_notional" in group.columns
            else 0.0
        )
        weighted_fill = (
            filled_notional / requested_notional
            if requested_notional > 0
            else float(group["fill_ratio"].fillna(0).mean())
        )
        row.update({
            "strategy_count": 1,
            "signal_count": int(len(group)),
            "tradable_rate": float(group["can_enter"].mean()),
            "fill_ratio": weighted_fill,
            "filled_notional": filled_notional,
            "evidence_status": "ok" if len(group) > 0 else "insufficient_sample",
        })
        rows.append(row)
    return pd.DataFrame(rows)
