"""Low-turnover Quality + Cash-Flow Yield + Balance-Sheet Safety + Low-Vol strategy.

A genuinely orthogonal fundamental-value/quality sleeve utilizing the full PIT
``fina_indicator`` columns (``roe_waa``, ``roa``, ``ocfps``, ``ocf_to_profit``,
``debt_to_assets``) plus ``daily_basic.pb`` and 60-day realized low volatility.

=== Formula (PIT-compliant) ===

- Profitability (30%):       0.5 * z(roe_waa) + 0.5 * z(roa)
- Cash-flow quality (30%):   0.5 * z(ocfps / close) + 0.5 * z(ocf_to_profit)
- Value & safety (20%):      0.5 * z(1 / pb) + 0.5 * z(-debt_to_assets)
- Calm volatility (20%):     z(-hv_60d)

Fail-closed quality floor: requires ``roe_waa > 0`` and ``ocf_to_profit > 0`` and
20-day average turnover >= 20M CNY.
Low-turnover selection: CSI1000 PIT universe, Top 40 with causal rank-buffer
(``exit_rank=100``), equal weight, hold 20 trading days.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .factor_utils import merge_required_features
from .quality_factors import merge_quality_into_panel
from .small_cap_universe import apply_universe_history, load_universe
from .strategy_utils import select_with_rank_buffer

STRATEGY_VERSION = "v1"
DEFAULT_TOP_N = 40
DEFAULT_EXIT_RANK = 100
DEFAULT_HOLD_DAYS = 20
VOL_WINDOW = 60
MIN_AMOUNT_20D_CNY = 20_000_000.0


def _winsorized_zscore(values: pd.Series, dates: pd.Series) -> pd.Series:
    num = pd.to_numeric(values, errors="coerce").replace([np.inf, -np.inf], np.nan)
    clipped = num.groupby(dates, sort=False).transform(
        lambda s: s.clip(lower=s.quantile(0.02), upper=s.quantile(0.98)) if s.notna().sum() >= 5 else s,
    )
    mean = clipped.groupby(dates, sort=False).transform("mean")
    centered = clipped - mean
    std = np.sqrt((centered * centered).groupby(dates, sort=False).transform("mean"))
    out = centered / std.replace(0.0, np.nan)
    return out.where(np.isfinite(out), np.nan)


def build_quality_cashflow_lowvol(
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
    """Build the low-turnover quality + cash-flow yield + low-vol signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    daily_start = (pd.Timestamp(start) - pd.Timedelta(days=120)).strftime("%Y-%m-%d")
    fina_start = (pd.Timestamp(start) - pd.Timedelta(days=450)).strftime("%Y-%m-%d")
    daily_req = DataRequest.build(start=daily_start, end=end, stock_codes=codes)
    fina_req = DataRequest.build(start=fina_start, end=end, stock_codes=codes)

    panel = data_provider.read("stock_daily", daily_req)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    from .factor_utils import attach_adjusted_close

    panel = attach_adjusted_close(panel)
    panel["_ret"] = panel["adj_ret1"]
    panel["hv_60d"] = panel.groupby("stock_code", sort=False)["_ret"].transform(
        lambda x: x.rolling(VOL_WINDOW, min_periods=20).std(),
    )
    panel["amount_ma20"] = panel.groupby("stock_code", sort=False)["amount_cny"].transform(
        lambda x: x.rolling(20, min_periods=5).mean(),
    )
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    db = data_provider.read("daily_basic", daily_req)
    panel = merge_required_features(panel, db, ["pb"], dataset_id="daily_basic", coverage="available")

    panel = merge_quality_into_panel(
        panel,
        data_provider,
        fina_req,
        required_columns=("roe_waa", "roa", "ocf_to_profit", "ocfps", "debt_to_assets"),
    )

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Quality & liquidity eligibility floor
    roe = pd.to_numeric(panel["roe_waa"], errors="coerce")
    ocf_ratio = pd.to_numeric(panel["ocf_to_profit"], errors="coerce")
    pb = pd.to_numeric(panel["pb"], errors="coerce")
    close = pd.to_numeric(panel["close"], errors="coerce")
    ocfps = pd.to_numeric(panel["ocfps"], errors="coerce")
    debt = pd.to_numeric(panel["debt_to_assets"], errors="coerce")
    roa = pd.to_numeric(panel["roa"], errors="coerce")

    eligible = (
        roe.gt(0.0)
        & ocf_ratio.gt(0.0)
        & pb.gt(0.0)
        & panel["amount_ma20"].fillna(0.0).ge(MIN_AMOUNT_20D_CNY)
    )
    panel = panel.loc[eligible].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    dates = panel["trade_date"]
    z_roe = _winsorized_zscore(roe.loc[panel.index], dates).fillna(0.0)
    z_roa = _winsorized_zscore(roa.loc[panel.index], dates).fillna(0.0)
    ocf_yield = ocfps.loc[panel.index] / close.loc[panel.index].replace(0.0, np.nan)
    z_ocf_y = _winsorized_zscore(ocf_yield, dates).fillna(0.0)
    z_ocf_q = _winsorized_zscore(ocf_ratio.loc[panel.index], dates).fillna(0.0)
    z_bp = _winsorized_zscore(1.0 / pb.loc[panel.index], dates).fillna(0.0)
    z_safe = _winsorized_zscore(-debt.loc[panel.index], dates).fillna(0.0)
    z_lv = _winsorized_zscore(-panel["hv_60d"], dates).fillna(0.0)

    panel["score"] = (
        0.15 * z_roe
        + 0.15 * z_roa
        + 0.15 * z_ocf_y
        + 0.15 * z_ocf_q
        + 0.10 * z_bp
        + 0.10 * z_safe
        + 0.20 * z_lv
    )
    panel = panel.dropna(subset=["score"]).copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = select_with_rank_buffer(panel, top_n=top_n, exit_rank=exit_rank, score_col="score")
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "fina_indicator"], selected["trade_date"],
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "quality_cashflow_lowvol_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "core",
        "research_derived", "local_tushare:quality_cashflow_lowvol",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "quality_cashflow_lowvol"
    signals["alpha_tag"] = "quality_cashflow_lowvol"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "quality_cashflow_lowvol_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
