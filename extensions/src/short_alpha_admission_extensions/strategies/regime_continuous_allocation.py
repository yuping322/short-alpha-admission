"""Continuous Regime-Scaled Allocation sleeve (macro timing + quality/low-vol base).

Upgrades the binary 0/1 bull-bear switch (``regime_timing_sleeve_v1``) to a
smooth 4-tier continuous exposure controller computed strictly on T-1 data:

=== Exposure Votes (all evaluated at T-1, zero look-ahead) ===

1. Bull-bear indicator: ``bull_bear_regime.is_bull`` (vol/turnover MA20 <= MA60)
2. Index trend health:  ``CSI1000 close > MA20`` OR ``MA20 > MA60``
3. Market breadth:      fraction of CSI1000 members above own MA20 >= 0.45

Exposure scale by total votes:
    0 votes -> 0.00 (full cash, emit no signal)
    1 vote  -> 0.30 (defensive partial exposure)
    2 votes -> 0.65 (constructive exposure)
    3 votes -> 1.00 (full risk-on exposure)

=== Base Selection ===

Equal-rank blend of 20d momentum + 20d low-volatility + PIT profitability
(``roe_waa`` when available), Top 40 with causal rank-buffer (``exit_rank=100``),
hold 15 trading days. Daily ``target_weight`` sums to ``exposure_scale``.
"""

from __future__ import annotations

import logging

from pathlib import Path

import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .factor_utils import merge_required_features
from .market_regime_signals import bull_bear_regime, market_breadth, universe_turnover_by_date
from .quality_factors import merge_quality_into_panel
from .small_cap_universe import apply_universe_history, load_universe
from .strategy_utils import select_with_rank_buffer

STRATEGY_VERSION = "v1"
DEFAULT_TOP_N = 40
DEFAULT_EXIT_RANK = 100
DEFAULT_HOLD_DAYS = 15
BREADTH_THRESHOLD = 0.45

EXPOSURE_BY_VOTES = {0: 0.0, 1: 0.30, 2: 0.65, 3: 1.00}


def compute_continuous_exposure(
    benchmark: pd.DataFrame,
    turnover_by_date: pd.DataFrame,
    breadth_df: pd.DataFrame,
) -> pd.DataFrame:
    """Compute strictly T-1-known continuous exposure scale in {0, 0.30, 0.65, 1.00}."""
    bm = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
    bm["trade_date"] = pd.to_datetime(bm["trade_date"])
    close = pd.to_numeric(bm["close"], errors="coerce")
    ma20 = close.rolling(20, min_periods=10).mean()
    ma60 = close.rolling(60, min_periods=20).mean()
    # Trend health on day t -> shift(1) so trade date t only sees t-1
    trend_ok = (close.gt(ma20) | ma20.gt(ma60)).shift(1).fillna(False).astype(int)

    bb = bull_bear_regime(bm, turnover_by_date).sort_values("trade_date")
    bb["trade_date"] = pd.to_datetime(bb["trade_date"])
    bb["bb_vote"] = bb["is_bull"].shift(1).fillna(False).astype(int)

    br = breadth_df.copy()
    br["trade_date"] = pd.to_datetime(br["trade_date"])
    # market_breadth() already shifts per-stock above-MA20 by 1 day (known at t-1)
    br["breadth_vote"] = pd.to_numeric(br["breadth"], errors="coerce").ge(BREADTH_THRESHOLD).fillna(False).astype(int)

    out = pd.DataFrame({"trade_date": bm["trade_date"], "trend_vote": trend_ok})
    out = out.merge(bb[["trade_date", "bb_vote"]], on="trade_date", how="left")
    out = out.merge(br[["trade_date", "breadth_vote"]], on="trade_date", how="left")
    out["bb_vote"] = out["bb_vote"].fillna(0).astype(int)
    out["breadth_vote"] = out["breadth_vote"].fillna(0).astype(int)
    out["votes"] = out["trend_vote"] + out["bb_vote"] + out["breadth_vote"]
    out["exposure_scale"] = out["votes"].map(EXPOSURE_BY_VOTES).fillna(0.0).astype(float)
    return out


def build_regime_continuous_allocation(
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
    """Build the continuous regime-scaled allocation signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=260)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    from .factor_utils import attach_adjusted_close

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    panel["_mom20"] = panel.groupby("stock_code", sort=False)["adj_close"].pct_change(20, fill_method=None)
    panel["_lowvol20"] = -panel.groupby("stock_code", sort=False)["adj_ret1"].transform(
        lambda x: x.rolling(20, min_periods=5).std(),
    )
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    benchmark = data_provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        raise ValueError("benchmark_csi1000 is required for regime_continuous_allocation_v1")

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(panel, db, ["turnover_rate_f_pct"], dataset_id="daily_basic")

    turnover_by_date = universe_turnover_by_date(panel)
    breadth_df = market_breadth(panel, window=20)
    exposure = compute_continuous_exposure(benchmark, turnover_by_date, breadth_df)

    # Base score: 20d momentum + 20d low-vol (+ PIT roe_waa when available)
    mom_rk = panel["_mom20"].groupby(panel["trade_date"], sort=False).rank(pct=True)
    lv_rk = panel["_lowvol20"].groupby(panel["trade_date"], sort=False).rank(pct=True)

    source_ids = ["stock_daily", "benchmark_csi1000", "daily_basic"]
    try:
        fina_req = DataRequest.build(
            start=(pd.Timestamp(start) - pd.Timedelta(days=450)).strftime("%Y-%m-%d"),
            end=end,
            stock_codes=codes,
        )
        panel_q = merge_quality_into_panel(panel, data_provider, fina_req, required_columns=("roe_waa",))
        roe_rk = pd.to_numeric(panel_q["roe_waa"], errors="coerce").groupby(panel_q["trade_date"], sort=False).rank(pct=True)
        mom_q = panel_q["_mom20"].groupby(panel_q["trade_date"], sort=False).rank(pct=True)
        lv_q = panel_q["_lowvol20"].groupby(panel_q["trade_date"], sort=False).rank(pct=True)
        panel = panel_q
        panel["score"] = (mom_q + lv_q + roe_rk.fillna(0.5)) / 3.0
        source_ids.append("fina_indicator")
    except ValueError as exc:
        logging.getLogger(__name__).warning("regime_continuous_allocation ROE leg unavailable: %s", exc)
        panel["score"] = (mom_rk + lv_rk) / 2.0

    panel["trade_date"] = pd.to_datetime(panel["trade_date"])
    panel = panel.merge(exposure[["trade_date", "exposure_scale", "votes"]], on="trade_date", how="left")
    panel["exposure_scale"] = panel["exposure_scale"].fillna(0.0)
    eval_panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if eval_panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Reset rank-buffer held state whenever exposure drops to 0.0 (full cash)
    # so re-entry after a cash window does not carry stale pre-bear holdings.
    day_exp = eval_panel.groupby("trade_date", sort=True)["exposure_scale"].first()
    active_flag = day_exp.gt(0.0)
    active_run_map = (~active_flag).cumsum()[active_flag]
    if active_run_map.empty:
        return pd.DataFrame(), pd.DataFrame()

    active_panel = eval_panel[eval_panel["exposure_scale"] > 0.0].dropna(subset=["score"]).copy()
    from .factor_utils import filter_tradable_pit

    active_panel = filter_tradable_pit(active_panel, data_provider, start, end)
    if active_panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    active_panel["_regime_run"] = active_panel["trade_date"].map(active_run_map)

    selected_runs = [
        select_with_rank_buffer(run_df, top_n=top_n, exit_rank=exit_rank, score_col="score")
        for _, run_df in active_panel.groupby("_regime_run", sort=True)
    ]
    selected_runs = [df for df in selected_runs if not df.empty]
    if not selected_runs:
        return pd.DataFrame(), pd.DataFrame()
    selected = pd.concat(selected_runs, ignore_index=False).drop(columns=["_regime_run"])

    counts = selected.groupby("trade_date")["stock_code"].transform("count")
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = selected["exposure_scale"] / counts
    selected["known_at"] = data_provider.known_at(source_ids, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "regime_continuous_allocation_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:regime_continuous_allocation",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "continuous_regime_scaled_quality_lowvol"
    signals["alpha_tag"] = "regime_continuous_allocation"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "bull_bear_uses_universe_turnover_proxy;no_trial_census"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        exposure_scale=("exposure_scale", "first"),
    ).reset_index()
    daily["strategy_id"] = "regime_continuous_allocation_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
