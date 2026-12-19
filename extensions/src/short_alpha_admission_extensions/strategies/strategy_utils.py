"""Shared strategy-level scheduling, market-gate, and weighting primitives."""
from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider


def weekly_rebalance_mask(trade_dates: pd.Series) -> pd.Series:
    dates = pd.to_datetime(trade_dates)
    iso = dates.dt.isocalendar()
    week_key = iso["year"].astype(str) + "-W" + iso["week"].astype(str)
    frame = pd.DataFrame({"trade_date": dates, "week_key": week_key})
    first_per_week = frame.groupby("week_key")["trade_date"].transform("min")
    return frame["trade_date"].eq(first_per_week)


def calendar_lookback_date(start: str, calendar_days: int) -> str:
    """Return an ISO date exactly ``calendar_days`` before ``start``."""
    return (pd.Timestamp(start) - pd.Timedelta(days=calendar_days)).strftime("%Y-%m-%d")


def industry_market_gate(
    data_provider: MarketDataProvider, start: str, end: str | None,
) -> pd.DataFrame:
    requested_start = pd.Timestamp(start)
    request = DataRequest.build(start=calendar_lookback_date(start, 90), end=end)
    benchmark = data_provider.read("benchmark_csi1000", request)
    pcr = data_provider.read("option_pcr", request)
    if benchmark.empty:
        raise RuntimeError("industry market gate requires benchmark_csi1000")
    if pcr.empty:
        raise RuntimeError("industry market gate requires option_pcr")
    require_unique(benchmark, ["trade_date"], "benchmark_csi1000")
    require_unique(pcr, ["trade_date"], "option_pcr")
    benchmark = benchmark.sort_values("trade_date").copy()
    pcr = pcr.sort_values("trade_date").copy()
    benchmark["market_ret_20"] = benchmark["close"].pct_change(20)
    benchmark["market_ret_5"] = benchmark["close"].pct_change(5)
    benchmark["market_ma_10"] = benchmark["close"].rolling(10, min_periods=10).mean()
    benchmark["market_ret_20_change_5"] = (
        benchmark["market_ret_20"] - benchmark["market_ret_20"].shift(5)
    )
    benchmark["market_trend_recovery"] = (
        (
            benchmark["market_ret_20_change_5"].gt(0)
            & benchmark["market_ret_5"].gt(0)
        )
        | benchmark["close"].gt(benchmark["market_ma_10"])
    )
    rolling_mean = pcr["pcr_volume"].rolling(20, min_periods=10).mean()
    rolling_std = pcr["pcr_volume"].rolling(20, min_periods=10).std(ddof=0)
    pcr["pcr_z20"] = (pcr["pcr_volume"] - rolling_mean) / rolling_std.replace(0, np.nan)
    market = benchmark[[
        "trade_date", "market_ret_20", "market_ret_5", "market_ma_10",
        "market_ret_20_change_5", "market_trend_recovery",
    ]].merge(
        pcr[["trade_date", "pcr_z20"]], on="trade_date", how="left", validate="one_to_one",
    )
    requested = market.loc[market["trade_date"].ge(requested_start)].copy()
    requested["market_trend_recovery"] = requested["market_trend_recovery"].fillna(False)
    return requested.reset_index(drop=True)


def biweekly_rebalance_mask(trade_dates: pd.Series) -> pd.Series:
    """True on the first trading day of every even ISO week (calendar-anchored)."""
    dates = pd.to_datetime(trade_dates)
    iso = dates.dt.isocalendar()
    week_num = iso["week"].astype(int)
    week_key = iso["year"].astype(str) + "-W" + week_num.astype(str)
    frame = pd.DataFrame({"trade_date": dates, "week_key": week_key, "even": (week_num % 2 == 0)})
    first_per_week = frame.groupby("week_key")["trade_date"].transform("min")
    return frame["trade_date"].eq(first_per_week) & frame["even"]


def every_n_sessions_mask(trade_dates: pd.Series, *, step: int = 30) -> pd.Series:
    """Strictly causal rebalance mask firing every ``step`` unique trading sessions."""
    if step <= 0:
        raise ValueError(f"step must be positive, got {step}")
    dates = pd.to_datetime(trade_dates)
    unique_dates = pd.Index(sorted(dates.dropna().unique()))
    rebalance_days = set(unique_dates[::step])
    return dates.isin(rebalance_days)


def select_with_rank_buffer(
    panel: pd.DataFrame,
    *,
    top_n: int,
    exit_rank: int | None = None,
    score_col: str = "score",
) -> pd.DataFrame:
    """Strictly causal rank-buffer selection that curbs unnecessary portfolio churn."""
    if panel.empty or top_n <= 0:
        return panel.iloc[0:0].copy()
    keep_cutoff = max(top_n, exit_rank if exit_rank is not None else int(round(top_n * 2.5)))
    ordered = panel.sort_values(
        ["trade_date", score_col, "stock_code"], ascending=[True, False, True],
    )
    selected_parts: list[pd.DataFrame] = []
    held: set[str] = set()
    for _, grp in ordered.groupby("trade_date", sort=True):
        codes = grp["stock_code"].tolist()
        ranks = range(1, len(codes) + 1)
        kept_codes = [c for c, r in zip(codes, ranks) if c in held and r <= keep_cutoff]
        kept_codes = kept_codes[:top_n]
        kept_set = set(kept_codes)
        need = top_n - len(kept_codes)
        new_codes: list[str] = []
        if need > 0:
            for c in codes:
                if c not in kept_set:
                    new_codes.append(c)
                    if len(new_codes) >= need:
                        break
        chosen = set(kept_codes) | set(new_codes)
        held = chosen
        selected_parts.append(grp.loc[grp["stock_code"].isin(chosen)])
    return pd.concat(selected_parts, ignore_index=False) if selected_parts else panel.iloc[0:0].copy()


def assign_capped_weights(
    day_df: pd.DataFrame,
    *,
    mode: str = "sqrt_circ_mv",
    mv_col: str = "circ_mv_cny",
    industry_col: str = "industry_l2",
    max_single_weight: float = 0.06,
    max_industry_weight: float = 0.20,
    max_iter: int = 30,
) -> pd.Series:
    """Compute portfolio-level weights with hard single-name and industry caps."""
    if day_df.empty:
        return pd.Series(dtype=float, index=day_df.index)
    if mode not in {"equal", "sqrt_circ_mv", "circ_mv"}:
        raise ValueError(f"unsupported weighting mode: {mode}")
    n = len(day_df)
    if mode == "equal" or mv_col not in day_df.columns:
        raw = np.ones(n, dtype=float)
    else:
        mv = pd.to_numeric(day_df[mv_col], errors="coerce").to_numpy(dtype=float)
        valid = np.isfinite(mv) & (mv > 0)
        if not valid.any():
            raw = np.ones(n, dtype=float)
        else:
            fill_val = float(np.nanmedian(mv[valid]))
            mv = np.where(valid, mv, fill_val)
            raw = np.sqrt(mv) if mode == "sqrt_circ_mv" else mv

    w = raw / float(raw.sum())
    has_ind = industry_col in day_df.columns
    inds = day_df[industry_col].fillna("UNKNOWN").astype(str).to_numpy() if has_ind else None

    single_cap = float(max_single_weight) if max_single_weight and max_single_weight > 0 else 1.0
    ind_cap = float(max_industry_weight) if max_industry_weight and max_industry_weight > 0 else 1.0

    if inds is not None:
        max_feasible = sum(min(ind_cap, int(np.sum(inds == ind)) * single_cap) for ind in np.unique(inds))
        target_total = min(1.0, max_feasible)
    else:
        target_total = min(1.0, n * single_cap)

    for _ in range(max_iter):
        changed = False
        if (w > single_cap + 1e-12).any():
            w = np.minimum(w, single_cap)
            changed = True
        if inds is not None:
            for ind in np.unique(inds):
                m = inds == ind
                s = float(w[m].sum())
                if s > ind_cap + 1e-12:
                    w[m] *= ind_cap / s
                    changed = True
        slack = target_total - float(w.sum())
        if slack > 1e-10:
            eligible = w < single_cap - 1e-12
            if inds is not None:
                for ind in np.unique(inds):
                    m = inds == ind
                    if float(w[m].sum()) >= ind_cap - 1e-12:
                        eligible[m] = False
            if eligible.any():
                elig_sum = float(w[eligible].sum())
                if elig_sum > 1e-12:
                    w[eligible] += slack * (w[eligible] / elig_sum)
                else:
                    w[eligible] += slack / float(eligible.sum())
                changed = True
        if not changed:
            break

    w = np.minimum(w, single_cap)
    if inds is not None:
        for ind in np.unique(inds):
            m = inds == ind
            s = float(w[m].sum())
            if s > ind_cap:
                w[m] *= ind_cap / s
    total = float(w.sum())
    if total > 1.0:
        w /= total
    return pd.Series(w, index=day_df.index, dtype=float)


__all__ = [
    "assign_capped_weights",
    "biweekly_rebalance_mask",
    "calendar_lookback_date",
    "every_n_sessions_mask",
    "industry_market_gate",
    "select_with_rank_buffer",
    "weekly_rebalance_mask",
]
