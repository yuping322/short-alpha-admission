from __future__ import annotations


import numpy as np
import pandas as pd

from types import SimpleNamespace


def _cumulative_nav(returns: pd.Series) -> pd.Series:
    """NAV from simple returns without coercing missing days to zero return.

    Interior missing returns poison the tail (same policy as
    ``quant_core.evaluation.performance.cumulative_nav``).
    """
    clean = pd.to_numeric(returns, errors="coerce")
    out = np.empty(len(clean), dtype=float)
    acc = 1.0
    started = False
    poisoned = False
    values = clean.to_numpy(dtype=float, copy=False)
    for i, r in enumerate(values):
        if poisoned:
            out[i] = np.nan
            continue
        if np.isnan(r):
            if started:
                poisoned = True
            out[i] = np.nan
            continue
        started = True
        acc *= 1.0 + r
        out[i] = acc
    return pd.Series(out, index=clean.index, dtype=float)


def _drawdown_series(nav: pd.Series) -> SimpleNamespace:
    running_max = nav.cummax().replace(0.0, np.nan)
    dd = (nav / running_max - 1.0)
    return SimpleNamespace(series=dd)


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
    return daily.pivot_table(index="trade_date", columns="strategy_id", values=value, aggfunc="sum")


def _active_wide(daily: pd.DataFrame, returns: pd.DataFrame) -> pd.DataFrame:
    """Return a strategy/date mask for days with actual exposure.

    Calendarized PnL contains zero-filled rows for inactive days.  Those rows
    are useful for NAV accounting but are not observations of strategy
    co-movement.  Prefer explicit exposure fields and fall back to non-zero
    returns for older inputs that do not carry an activity field.
    """
    exposure_columns = [column for column in ("active_positions", "capital_usage") if column in daily]
    explicit = pd.DataFrame(False, index=returns.index, columns=returns.columns)
    for activity_column in exposure_columns:
        activity = daily.pivot_table(
            index="trade_date",
            columns="strategy_id",
            values=activity_column,
            aggfunc="max",
        ).reindex(index=returns.index, columns=returns.columns)
        explicit |= activity.fillna(0.0).gt(0.0)
    if not exposure_columns and "is_active" in daily:
        activity = daily.pivot_table(
            index="trade_date",
            columns="strategy_id",
            values="is_active",
            aggfunc="max",
        ).reindex(index=returns.index, columns=returns.columns)
        explicit = activity.fillna(False).astype(bool)
    return explicit | (returns.notna() & returns.ne(0.0))


def _both_active(
    returns: pd.DataFrame,
    active: pd.DataFrame,
    left: object,
    right: object,
) -> pd.DataFrame:
    mask = active[left] & active[right] & returns[left].notna() & returns[right].notna()
    return returns.loc[mask, [left, right]]


def _pair_corr(pair: pd.DataFrame) -> float:
    if len(pair) <= 2:
        return np.nan
    left = pair.iloc[:, 0]
    right = pair.iloc[:, 1]
    if left.nunique(dropna=True) < 2 or right.nunique(dropna=True) < 2:
        return np.nan
    return float(left.corr(right))


def _drawdown(values: pd.Series) -> pd.Series:
    return _drawdown_series(_cumulative_nav(values)).series


def pnl_overlap(daily: pd.DataFrame, crash_quantile: float = 0.05, market_quantile: float = 0.10,
                cards: list | None = None) -> pd.DataFrame:
    returns = _wide(daily)
    if returns.empty:
        return pd.DataFrame()
    active_wide = _active_wide(daily, returns)
    # Zero-filled calendar returns remain appropriate for market-stress and
    # crash-day calculations, but not for pairwise correlation estimates.
    wide = returns.fillna(0.0)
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
            active_pair = _both_active(returns, active_wide, left, right)
            active_corr = _pair_corr(active_pair)
            left_family = family_map.get(str(left), "")
            right_family = family_map.get(str(right), "")
            same_family = left_family == right_family and bool(left_family)
            left_bad = wide[left].ne(0) & wide[left].le(threshold[left])
            right_bad = wide[right].ne(0) & wide[right].le(threshold[right])
            market_bad = wide.mean(axis=1).le(wide.mean(axis=1).quantile(market_quantile))
            row = {
                "left_strategy_id": left, "right_strategy_id": right,
                "pnl_corr": active_corr,
                # Retained as a compatibility alias for existing consumers.
                "both_active_corr": active_corr,
                "worst_market_10pct_corr": _pair_corr(wide.loc[market_bad, [left, right]]),
                "same_crash_jaccard": float(
                    (left_bad & right_bad).sum() / (left_bad | right_bad).sum()
                ) if (left_bad | right_bad).any() else 0.0,
                "left_crash_days": int(left_bad.sum()), "right_crash_days": int(right_bad.sum()),
                "same_crash_days": int((left_bad & right_bad).sum()),
                "same_experiment_family": same_family,
                "family_variant_corr": (
                    active_corr if same_family else None
                ),
            }
            rows.append(row)
    return pd.DataFrame(rows)


def drawdown_overlap(daily: pd.DataFrame) -> pd.DataFrame:
    returns = _wide(daily)
    if returns.empty:
        return pd.DataFrame()
    active_wide = _active_wide(daily, returns)
    rows = []
    for left in returns.columns:
        for right in returns.columns:
            active_pair = _both_active(returns, active_wide, left, right)
            if len(active_pair) > 2:
                left_drawdown = _drawdown(active_pair.iloc[:, 0])
                right_drawdown = _drawdown(active_pair.iloc[:, 1])
                corr = _pair_corr(pd.concat([left_drawdown, right_drawdown], axis=1))
            else:
                corr = np.nan
            rows.append({
                "left_strategy_id": left,
                "right_strategy_id": right,
                "drawdown_corr": corr,
            })
    return pd.DataFrame(rows)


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
                if not union:
                    continue
                values.append(len(left_codes & right_codes) / len(union))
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
