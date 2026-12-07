"""True Quarterly EPS Standardized Unexpected Earnings (SUE / PEAD) strategy.

Upgrades ``sue_pead_v1`` (which used a ``netprofit_yoy`` proxy) using the full
PIT quarterly ``eps`` / ``dt_eps`` history now exposed by ``fina_indicator``.

=== Formula (PIT-compliant) ===

1. Decompose Chinese A-share cumulative YTD quarterly EPS into standalone
   single-quarter EPS strictly using reports already published on or before
   each filing's ``pub_date``:
       Q1 (03-31) = ytd_eps
       Q2 (06-30) = ytd_eps(Q2) - ytd_eps(Q1 of same fiscal year)
       Q3 (09-30) = ytd_eps(Q3) - ytd_eps(Q2 of same fiscal year)
       Q4 (12-31) = ytd_eps(Q4) - ytd_eps(Q3 of same fiscal year)
2. Seasonal random-walk earnings surprise (same quarter prior year):
       surprise_q = q_eps_t - q_eps_{t-4}
       scale_q    = max(expanding_std(surprise_q), |q_eps_{t-4}|, 0.05)
       sue_q      = surprise_q / scale_q
   (When fewer than 4 quarters of history exist for a stock, falls back cleanly
   to ``dt_netprofit_yoy`` / ``netprofit_yoy`` z-score so newly available names
   degrade gracefully without look-ahead.)
3. Cash-quality confirmation:
       Requires positive operating cash-flow backing (``ocf_to_profit > 0``) and
       combines ``0.70 * z(sue_q) + 0.30 * z(ocf_to_profit)`` cross-sectionally.
4. Low-turnover selection:
       CSI1000 PIT universe, Top 40 with causal rank-buffer (``exit_rank=100``),
       equal weight, hold 20 trading days (5% daily rolling tranche rotation).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from .strategy_utils import select_with_rank_buffer

STRATEGY_VERSION = "v1"
DEFAULT_TOP_N = 40
DEFAULT_EXIT_RANK = 100
DEFAULT_HOLD_DAYS = 20
SUE_FLOOR_SCALE = 0.05


def _zscore_by_date(values: pd.Series, dates: pd.Series) -> pd.Series:
    filled = pd.to_numeric(values, errors="coerce")
    clipped = filled.groupby(dates, sort=False).transform(
        lambda s: s.clip(lower=s.quantile(0.02), upper=s.quantile(0.98)) if s.notna().sum() >= 5 else s,
    )
    mean = clipped.groupby(dates, sort=False).transform("mean")
    centered = clipped - mean
    std = np.sqrt((centered * centered).groupby(dates, sort=False).transform("mean"))
    out = centered / std.replace(0.0, np.nan)
    return out.where(np.isfinite(out), np.nan)


def compute_pit_quarterly_sue(fina: pd.DataFrame) -> pd.DataFrame:
    """Compute strictly PIT single-quarter EPS and seasonal SUE per filing.

    Input columns required: ``stock_code``, ``pub_date``, ``stat_date``, and at
    least one of ``eps`` / ``dt_eps`` (plus optional ``ocf_to_profit``,
    ``netprofit_yoy``, ``dt_netprofit_yoy``).
    """
    if fina.empty:
        return pd.DataFrame(columns=["stock_code", "pub_date", "sue_raw", "ocf_to_profit", "yoy_fallback"])

    df = fina.copy()
    df["pub_date"] = pd.to_datetime(df["pub_date"], errors="coerce")
    df["stat_date"] = pd.to_datetime(df["stat_date"], errors="coerce")
    df = df.dropna(subset=["stock_code", "pub_date", "stat_date"]).copy()
    if df.empty:
        return pd.DataFrame(columns=["stock_code", "pub_date", "sue_raw", "ocf_to_profit", "yoy_fallback"])

    eps_col = "eps" if "eps" in df.columns and df["eps"].notna().any() else "dt_eps"
    if eps_col not in df.columns:
        df["eps_ytd"] = np.nan
    else:
        df["eps_ytd"] = pd.to_numeric(df[eps_col], errors="coerce")
    nan_series = pd.Series(np.nan, index=df.index)
    df["ocf_to_profit"] = pd.to_numeric(df["ocf_to_profit"], errors="coerce") if "ocf_to_profit" in df.columns else nan_series
    yoy_primary = pd.to_numeric(df["dt_netprofit_yoy"], errors="coerce") if "dt_netprofit_yoy" in df.columns else nan_series
    yoy_alt = pd.to_numeric(df["netprofit_yoy"], errors="coerce") if "netprofit_yoy" in df.columns else nan_series
    df["yoy_fallback"] = yoy_primary.fillna(yoy_alt)

    df = (
        df.sort_values(["stock_code", "stat_date", "pub_date"])
        .drop_duplicates(["stock_code", "stat_date"], keep="last")
        .reset_index(drop=True)
    )
    df["fiscal_year"] = df["stat_date"].dt.year
    df["fiscal_month"] = df["stat_date"].dt.month

    records: list[dict[str, object]] = []
    prev_month_map = {6: 3, 9: 6, 12: 9}
    for stock_code, grp in df.groupby("stock_code", sort=False):
        # Track known YTD EPS and standalone quarterly EPS strictly by publication order
        grp = grp.sort_values(["pub_date", "stat_date"])
        ytd_known: dict[tuple[int, int], float] = {}
        q_known: dict[tuple[int, int], float] = {}
        past_surprises: list[float] = []

        for row in grp.itertuples(index=False):
            yr = int(row.fiscal_year)
            mo = int(row.fiscal_month)
            ytd_val = float(row.eps_ytd) if pd.notna(row.eps_ytd) else np.nan
            if np.isfinite(ytd_val):
                ytd_known[(yr, mo)] = ytd_val

            q_eps = np.nan
            if np.isfinite(ytd_val):
                if mo == 3:
                    q_eps = ytd_val
                elif mo in prev_month_map:
                    prev_m = prev_month_map[mo]
                    if (yr, prev_m) in ytd_known:
                        q_eps = ytd_val - ytd_known[(yr, prev_m)]
            if np.isfinite(q_eps):
                q_known[(yr, mo)] = q_eps

            sue_val = np.nan
            if np.isfinite(q_eps) and (yr - 1, mo) in q_known:
                prev_q = q_known[(yr - 1, mo)]
                surprise = q_eps - prev_q
                past_surprises.append(surprise)
                sigma = float(np.std(past_surprises, ddof=0)) if len(past_surprises) >= 3 else 0.0
                scale = max(sigma, abs(prev_q), SUE_FLOOR_SCALE)
                sue_val = surprise / scale

            records.append({
                "stock_code": stock_code,
                "pub_date": row.pub_date,
                "stat_date": row.stat_date,
                "q_eps": q_eps,
                "sue_raw": sue_val,
                "ocf_to_profit": row.ocf_to_profit,
                "yoy_fallback": row.yoy_fallback,
            })

    out = pd.DataFrame(records)
    if out.empty:
        return out
    return (
        out.sort_values(["stock_code", "pub_date", "stat_date"])
        .drop_duplicates(["stock_code", "pub_date"], keep="last")
        .reset_index(drop=True)
    )


def build_true_sue(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    exit_rank: int = DEFAULT_EXIT_RANK,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the PIT true-quarterly-EPS SUE + cash-quality signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    # 760 calendar days covers >2 full fiscal years so Q_t - Q_{t-4} is observable at ``start``
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=760)).strftime("%Y-%m-%d")
    daily_req = DataRequest.build(start=(pd.Timestamp(start) - pd.Timedelta(days=45)).strftime("%Y-%m-%d"), end=end, stock_codes=codes)
    fina_req = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)

    panel = data_provider.read("stock_daily", daily_req)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    fina = data_provider.read("fina_indicator", fina_req)
    if fina.empty:
        raise ValueError("fina_indicator is required for true_sue_v1")

    sue_tbl = compute_pit_quarterly_sue(fina)
    if sue_tbl.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel["_trade_dt"] = pd.to_datetime(panel["trade_date"]).astype("datetime64[ns]")
    sue_tbl["_pub_dt"] = pd.to_datetime(sue_tbl["pub_date"]).astype("datetime64[ns]")

    merged = pd.merge_asof(
        panel.sort_values(["_trade_dt", "stock_code"]).reset_index(drop=True),
        sue_tbl[["stock_code", "_pub_dt", "sue_raw", "ocf_to_profit", "yoy_fallback"]]
        .sort_values(["_pub_dt", "stock_code"])
        .reset_index(drop=True),
        left_on="_trade_dt",
        right_on="_pub_dt",
        by="stock_code",
        direction="backward",
    ).drop(columns=["_trade_dt", "_pub_dt"], errors="ignore")

    merged = merged[merged["trade_date"] >= pd.Timestamp(start)].copy()
    if merged.empty:
        return pd.DataFrame(), pd.DataFrame()

    z_sue = _zscore_by_date(merged["sue_raw"], merged["trade_date"])
    z_yoy = _zscore_by_date(merged["yoy_fallback"], merged["trade_date"])
    z_earn = z_sue.fillna(z_yoy)
    z_ocf = _zscore_by_date(merged["ocf_to_profit"], merged["trade_date"]).fillna(0.0)

    # Require positive cash-flow backing when ocf_to_profit is observed
    ocf_ok = merged["ocf_to_profit"].isna() | (merged["ocf_to_profit"] > 0.0)
    merged["score"] = (0.70 * z_earn + 0.30 * z_ocf).where(ocf_ok & z_earn.notna(), np.nan)
    merged = merged.dropna(subset=["score"]).copy()
    if merged.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = select_with_rank_buffer(merged, top_n=top_n, exit_rank=exit_rank, score_col="score")
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "fina_indicator"], selected["trade_date"],
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "true_sue_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:true_sue",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "quarterly_eps_surprise"
    signals["alpha_tag"] = "true_sue_cash_confirmed"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "true_sue_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
