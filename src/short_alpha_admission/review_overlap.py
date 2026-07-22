from __future__ import annotations


import numpy as np
import pandas as pd


def _experiment_family(cards: list) -> dict[str, str]:
    """Extract experiment family from card evidence blocks."""
    result: dict[str, str] = {}
    for card in cards:
        raw = getattr(card, "raw", card) if not isinstance(card, dict) else card
        if isinstance(raw, dict):
            family = raw.get("evidence", {}).get("experiment_family", "")
        else:
            family = ""
        sid = (getattr(card, "strategy_id", card.get("strategy_id", ""))
               if isinstance(card, dict) else getattr(card, "strategy_id", ""))
        result[str(sid)] = str(family) if family else ""
    return result


def _wide(daily: pd.DataFrame, value: str = "net_return") -> pd.DataFrame:
    return daily.pivot_table(index="trade_date", columns="strategy_id", values=value, aggfunc="sum").fillna(0.0)


def _drawdown(values: pd.Series) -> pd.Series:
    nav = (1 + values.fillna(0)).cumprod()
    return nav / nav.cummax() - 1


def pnl_overlap(daily: pd.DataFrame, crash_quantile: float = 0.05, market_quantile: float = 0.10,
                cards: list | None = None) -> pd.DataFrame:
    wide = _wide(daily)
    if wide.empty:
        return pd.DataFrame()
    family_map: dict[str, str] = {}
    if cards:
        family_map = _experiment_family(cards)
    threshold = {}
    for column in wide:
        active = wide[column].ne(0)
        threshold[column] = wide.loc[active, column].quantile(crash_quantile) if active.any() else np.nan
    rows = []
    for left in wide.columns:
        for right in wide.columns:
            left_family = family_map.get(str(left), "")
            right_family = family_map.get(str(right), "")
            same_family = left_family == right_family and bool(left_family)
            left_bad = wide[left].ne(0) & wide[left].le(threshold[left])
            right_bad = wide[right].ne(0) & wide[right].le(threshold[right])
            market_bad = wide.mean(axis=1).le(wide.mean(axis=1).quantile(market_quantile))
            row = {
                "left_strategy_id": left, "right_strategy_id": right,
                "pnl_corr": float(wide[left].corr(wide[right])),
                "both_active_corr": float(
                    wide.loc[(wide[left] != 0) & (wide[right] != 0), left].corr(
                        wide.loc[(wide[left] != 0) & (wide[right] != 0), right]
                    )
                ) if ((wide[left] != 0) & (wide[right] != 0)).sum() > 2 else np.nan,
                "worst_market_10pct_corr": float(
                    wide.loc[market_bad, left].corr(wide.loc[market_bad, right])
                ) if market_bad.sum() > 2 else np.nan,
                "same_crash_jaccard": float(
                    (left_bad & right_bad).sum() / (left_bad | right_bad).sum()
                ) if (left_bad | right_bad).any() else 0.0,
                "left_crash_days": int(left_bad.sum()), "right_crash_days": int(right_bad.sum()),
                "same_crash_days": int((left_bad & right_bad).sum()),
                "same_experiment_family": same_family,
                "family_variant_corr": (
                    float(wide[left].corr(wide[right])) if same_family and len(wide) > 2 else None
                ),
            }
            rows.append(row)
    return pd.DataFrame(rows)


def drawdown_overlap(daily: pd.DataFrame) -> pd.DataFrame:
    wide = _wide(daily)
    dd = pd.DataFrame({column: _drawdown(wide[column]) for column in wide})
    return dd.corr().rename_axis("left_strategy_id").reset_index().melt(
        id_vars="left_strategy_id", var_name="right_strategy_id", value_name="drawdown_corr"
    )


def holding_overlap(holdings: pd.DataFrame) -> pd.DataFrame:
    if holdings.empty:
        return pd.DataFrame()
    # Pre-aggregate once.  The previous implementation filtered the full
    # holdings frame inside every strategy-pair/date iteration, turning a
    # normal admission review into an O(pairs * days * rows) operation.
    frame = holdings[["trade_date", "strategy_id", "stock_code", "weight"]].copy()
    frame["stock_code"] = frame["stock_code"].astype(str)
    grouped = frame.groupby(["trade_date", "strategy_id", "stock_code"], sort=False)["weight"].sum()
    by_day: dict[tuple[object, object], dict[str, float]] = {}
    for (date, sid, stock), weight in grouped.items():
        by_day.setdefault((date, sid), {})[stock] = float(weight)
    strategies = sorted(frame["strategy_id"].unique())
    dates = sorted(frame["trade_date"].unique())
    rows = []
    for left in strategies:
        for right in strategies:
            values = []
            weights = []
            for date in dates:
                left_map = by_day.get((date, left), {})
                right_map = by_day.get((date, right), {})
                left_codes = set(left_map)
                right_codes = set(right_map)
                union = left_codes | right_codes
                values.append(len(left_codes & right_codes) / len(union) if union else 0.0)
                weights.append(sum(min(left_map.get(code, 0.0), right_map.get(code, 0.0))
                                  for code in left_codes & right_codes))
            rows.append({"left_strategy_id": left, "right_strategy_id": right,
                         "mean_position_jaccard": float(np.mean(values)) if values else 0.0,
                         "mean_weight_overlap": float(np.mean(weights)) if weights else 0.0,
                         "overlap_days": len(values)})
    return pd.DataFrame(rows)


def overlap_risk_board(daily: pd.DataFrame, holdings: pd.DataFrame | None = None,
                       cards: list | None = None) -> pd.DataFrame:
    """Build combined overlap risk board with PnL, drawdown, holding overlap, and experiment family."""
    pnl = pnl_overlap(daily, cards=cards)
    dd = drawdown_overlap(daily)
    if not pnl.empty and not dd.empty:
        pnl = pnl.merge(dd, on=["left_strategy_id", "right_strategy_id"], how="left", suffixes=("", "_dd"))
    if holdings is not None and not holdings.empty:
        hold = holding_overlap(holdings)
        if not hold.empty:
            pnl = pnl.merge(hold, on=["left_strategy_id", "right_strategy_id"], how="left", suffixes=("", "_hold"))
    if "drawdown_corr" not in pnl.columns:
        pnl["drawdown_corr"] = None
    if "mean_position_jaccard" not in pnl.columns:
        pnl["mean_position_jaccard"] = None
    # Evidence status uses n_days/n_observations.  Preserve the actual overlap
    # sample size so a complete board is not mislabeled as insufficient merely
    # because it is pairwise rather than a PnL board.
    if "overlap_days" in pnl.columns and "n_days" not in pnl.columns:
        pnl["n_days"] = pnl["overlap_days"]
    return pnl
