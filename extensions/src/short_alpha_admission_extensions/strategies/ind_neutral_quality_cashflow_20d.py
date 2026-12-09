"""Industry-neutral Quality + Cash-Flow + Safety + Low-Vol sleeve (20d hold).

Cross-sector analogue to ``quality_cashflow_lowvol_v1``: within each SW2021
industry, z-score profitability, cash-flow yield/quality, balance-sheet
safety, and 60d realized volatility; pick top names under a per-industry cap on
liquid profitable A-shares (20d avg amount >= 100M CNY).

All features on signal_date T use only information available at T close /
T after-close. Execution is T+1 ``next_vwap`` with ``hold_days=20``.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .low_turnover_core import (
    DEFAULT_HOLD_DAYS,
    _WARMUP_CALENDAR_DAYS,
    _fast_group_zscore,
    _merge_pit_industry,
    _select_with_industry_cap,
)
from .quality_factors import merge_quality_into_panel


STRATEGY_ID = "ind_neutral_quality_cashflow_20d_v1"
STRATEGY_VERSION = "v1"
DEFAULT_TOP_N = 30
DEFAULT_MIN_AMOUNT_20D = 100_000_000.0
VOL_WINDOW = 60


def build_ind_neutral_quality_cashflow_20d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    top_n: int = DEFAULT_TOP_N,
    hold_days: int = DEFAULT_HOLD_DAYS,
    min_amount_20d: float = DEFAULT_MIN_AMOUNT_20D,
    max_per_industry: int | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    max_per_industry = max_per_industry if max_per_industry is not None else max(1, top_n // 6)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    fina_start = (pd.Timestamp(start) - pd.Timedelta(days=450)).strftime("%Y-%m-%d")
    req = DataRequest.build(start=lookback_start, end=end)
    fina_req = DataRequest.build(start=fina_start, end=end)

    prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()
    basic = data_provider.read("daily_basic", req)
    if basic is None or basic.empty:
        raise ValueError(f"daily_basic is required for {STRATEGY_ID}")

    panel = prices[["stock_code", "trade_date", "close", "amount_cny"]].copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"], errors="coerce")
    basic = basic.copy()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce")
    keep_b = [c for c in ("stock_code", "trade_date", "pe_ttm", "pb") if c in basic.columns]
    basic = basic[keep_b].drop_duplicates(["stock_code", "trade_date"], keep="last")
    panel = panel.merge(basic, on=["stock_code", "trade_date"], how="left")
    panel = _merge_pit_industry(panel, data_provider, lookback_start, end)

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret1"] = g["close"].pct_change(1, fill_method=None)
    panel["vol60"] = panel.groupby("stock_code")["ret1"].rolling(VOL_WINDOW, min_periods=20).std().reset_index(
        level=0, drop=True,
    )
    panel["amt20"] = panel.groupby("stock_code")["amount_cny"].rolling(20, min_periods=10).mean().reset_index(
        level=0, drop=True,
    )
    panel["hist_bars"] = g.cumcount() + 1

    eval_start = pd.Timestamp(start)
    panel = panel[panel["trade_date"] >= eval_start].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    codes = panel["stock_code"].fillna("")
    is_star = codes.str.contains(r"\.68[89]\d{3}", na=False)
    is_b = codes.str.contains(r"\.(?:200|900)\d{3}", na=False)
    is_bj = codes.str.startswith("bj.", na=False)
    pe = pd.to_numeric(panel.get("pe_ttm"), errors="coerce")
    pb = pd.to_numeric(panel.get("pb"), errors="coerce")
    panel["ep"] = np.where((pe > 0) & (pe < 300), 1.0 / pe, np.nan)

    panel = merge_quality_into_panel(
        panel,
        data_provider,
        fina_req,
        required_columns=("roe_waa", "roa", "ocf_to_profit", "ocfps", "debt_to_assets"),
    )

    roe = pd.to_numeric(panel["roe_waa"], errors="coerce")
    roa = pd.to_numeric(panel["roa"], errors="coerce")
    ocf_ratio = pd.to_numeric(panel["ocf_to_profit"], errors="coerce")
    close = pd.to_numeric(panel["close"], errors="coerce")
    ocfps = pd.to_numeric(panel["ocfps"], errors="coerce")
    debt = pd.to_numeric(panel["debt_to_assets"], errors="coerce")
    pb_num = pd.to_numeric(panel["pb"], errors="coerce")

    prelim = (
        (~is_star) & (~is_b) & (~is_bj)
        & (panel["hist_bars"] >= 60)
        & (close >= 3.0)
        & (panel["amt20"] >= min_amount_20d)
        & panel["ep"].notna()
        & roe.gt(0.0)
        & ocf_ratio.gt(0.0)
        & pb_num.gt(0.0)
    )
    work = panel.loc[prelim].copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    try:
        st_df = data_provider.read(
            "st_flags_pit",
            DataRequest.build(start=start, end=end, stock_codes=sorted(work["stock_code"].unique())),
        )
        if st_df is not None and not st_df.empty and "is_st_pit" in st_df.columns:
            st_df = st_df[["stock_code", "trade_date", "is_st_pit"]].copy()
            st_df["trade_date"] = pd.to_datetime(st_df["trade_date"], errors="coerce")
            st_df = st_df.drop_duplicates(["stock_code", "trade_date"], keep="last")
            work = work.merge(st_df, on=["stock_code", "trade_date"], how="left")
            work = work.loc[~work["is_st_pit"].fillna(False).astype(bool)].copy()
    except Exception:
        pass
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    grp_keys = [work["trade_date"], work["industry_tag"]]
    z_roe = _fast_group_zscore(roe.loc[work.index], grp_keys).fillna(0.0)
    z_roa = _fast_group_zscore(roa.loc[work.index], grp_keys).fillna(0.0)
    ocf_yield = ocfps.loc[work.index] / close.loc[work.index].replace(0.0, np.nan)
    z_ocf_y = _fast_group_zscore(ocf_yield, grp_keys).fillna(0.0)
    z_ocf_q = _fast_group_zscore(ocf_ratio.loc[work.index], grp_keys).fillna(0.0)
    z_bp = _fast_group_zscore(1.0 / pb_num.loc[work.index], grp_keys).fillna(0.0)
    z_safe = _fast_group_zscore(-debt.loc[work.index], grp_keys).fillna(0.0)
    z_lv = _fast_group_zscore(-work["vol60"], grp_keys).fillna(0.0)

    work["score"] = (
        0.15 * z_roe
        + 0.15 * z_roa
        + 0.15 * z_ocf_y
        + 0.15 * z_ocf_q
        + 0.10 * z_bp
        + 0.10 * z_safe
        + 0.20 * z_lv
    )
    work = work.dropna(subset=["score"]).copy()
    if work.empty:
        return pd.DataFrame(), pd.DataFrame()

    picks: list[pd.DataFrame] = []
    for _td, grp in work.groupby("trade_date", sort=True):
        if len(grp) < 5:
            continue
        chosen = _select_with_industry_cap(grp, top_n=top_n, max_per_industry=max_per_industry)
        if chosen.empty:
            continue
        chosen = chosen.copy()
        chosen["target_weight"] = 1.0 / float(len(chosen))
        chosen["rank_pct"] = chosen["score"].rank(pct=True)
        picks.append(chosen)

    if not picks:
        return pd.DataFrame(), pd.DataFrame()

    selected = pd.concat(picks, ignore_index=True)
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "fina_indicator", "industry_pit"],
        selected["trade_date"],
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID,
        STRATEGY_VERSION,
        hold_days,
        "core",
        "local_contract_v1",
        f"local_tushare:{STRATEGY_ID}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "ind_neutral_quality_cashflow"
    signals["alpha_tag"] = "ind_z_prof30_cfq30_safe20_lowvol20"
    signals["capacity_tag"] = "medium_large"
    signals["defect_tags"] = "long_only_equity_beta;requires_20d_holding_horizon"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_tag", "nunique"),
        mean_score=("score", "mean"),
    ).reset_index()
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily