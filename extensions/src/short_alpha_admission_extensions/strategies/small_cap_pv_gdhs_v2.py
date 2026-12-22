"""Small-cap PV + GDHS + Quality v2 weekly strategy (``small_cap_pv_gdhs_v2``).

Track-C orthogonal alpha companion to ``micro_cap_core_v3``:
  - Composite score (SW-L2 industry-neutral, ZERO ``moneyflow`` dependency):
      * 0.50 * PV(6): low 5d turnover, narrow 5d range, 20d reversal,
        20d low volatility, 20d negative PV correlation, 20d low relative volume.
      * 0.25 * GDHS(3): cross-sectional shareholder concentration composite
        (``gdhs_score``: count, top-10 Herfindahl, change momentum).
      * 0.25 * Quality(3): ``roe_waa``, ``netprofit_yoy``, ``ocf_to_profit``.
  - Unified fail-closed PIT filter funnel (``small_cap_funnel.apply_small_cap_funnel``).
  - Weekly rebalance (first trading day of each ISO week), ``hold_days=5``,
    sticky rank buffer (``buy_n=30, hold_n=50``), sparse-safe equal weighting.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .factor_utils import (
    attach_complete_industry,
    industry_neutralize,
    merge_required_features,
    rolling_low_volatility_factor,
    rolling_price_volume_correlation,
    rolling_reversal_factor,
)
from .gdhs_factors import gdhs_score
from .quality_factors import merge_quality_into_panel, quality_score
from .small_cap_funnel import apply_rank_buffer, apply_small_cap_funnel
from .small_cap_universe import apply_universe_history, load_universe
from .strategy_utils import weekly_rebalance_mask


STRATEGY_ID = "small_cap_pv_gdhs_v2"
STRATEGY_VERSION = "v2"
DEFAULT_BUY_N = 30
DEFAULT_HOLD_N = 50
DEFAULT_HOLD_DAYS = 5
_WARMUP_CALENDAR_DAYS = 320


def _pv_composite_6(panel: pd.DataFrame) -> pd.Series:
    """Compute equal-weight 6-factor price-volume composite (strictly causal, no moneyflow)."""
    work = panel.sort_values(["stock_code", "trade_date"]).copy()
    g = work.groupby("stock_code", group_keys=False)

    close = pd.to_numeric(work["close"], errors="coerce")
    high = pd.to_numeric(work.get("high", close), errors="coerce")
    low = pd.to_numeric(work.get("low", close), errors="coerce")
    turnover = pd.to_numeric(work["turnover_rate_f_pct"], errors="coerce")
    amt = pd.to_numeric(work["amount_cny"], errors="coerce")

    range_pct = (high - low) / close.replace(0.0, np.nan)
    f_low_to = -turnover.groupby(work["stock_code"], group_keys=False).transform(
        lambda s: s.rolling(5, min_periods=3).mean()
    )
    f_narrow = -range_pct.groupby(work["stock_code"], group_keys=False).transform(
        lambda s: s.rolling(5, min_periods=3).mean()
    )
    if "pct_change" not in work.columns:
        work["pct_change"] = g["close"].pct_change(1, fill_method=None) * 100.0
    f_rev20 = rolling_reversal_factor(work)
    f_lowvol20 = rolling_low_volatility_factor(work)
    f_pvcorr = -rolling_price_volume_correlation(work, window=20)
    amt_ma20 = amt.groupby(work["stock_code"], group_keys=False).transform(
        lambda s: s.rolling(20, min_periods=5).mean()
    ).replace(0.0, np.nan)
    f_low_rel_amt = -(amt / amt_ma20)

    parts = []
    for ser in (f_low_to, f_narrow, f_rev20, f_lowvol20, f_pvcorr, f_low_rel_amt):
        z = pd.to_numeric(ser, errors="coerce").groupby(work["trade_date"], group_keys=False).transform(zscore)
        parts.append(z)
    composite = pd.concat(parts, axis=1).mean(axis=1, skipna=False)
    return composite.reindex(panel.index)


def build_small_cap_pv_gdhs_v2(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    buy_n: int = DEFAULT_BUY_N,
    hold_n: int = DEFAULT_HOLD_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build weekly SW-L2 industry-neutral PV(6) + GDHS(3) + Quality(3) small-cap signals."""
    del root, kwargs
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)

    panel = data_provider.read("stock_daily", request)
    if panel is None or panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel["trade_date"] = pd.to_datetime(panel["trade_date"], errors="coerce").astype("datetime64[ns]")

    basic = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel,
        basic,
        ["circ_mv_cny", "turnover_rate_f_pct", "pe_ttm"],
        dataset_id="daily_basic",
        coverage="complete_keys",
    )
    for opt_col in ("total_mv_cny", "ps_ttm"):
        if opt_col in basic.columns and opt_col not in panel.columns:
            b_opt = basic[["stock_code", "trade_date", opt_col]].copy()
            b_opt["trade_date"] = pd.to_datetime(b_opt["trade_date"], errors="coerce").astype("datetime64[ns]")
            b_opt = b_opt.drop_duplicates(["stock_code", "trade_date"], keep="last")
            panel = panel.merge(b_opt, on=["stock_code", "trade_date"], how="left")

    gdhs = data_provider.read("gdhs.daily", request)
    panel = merge_required_features(
        panel,
        gdhs,
        ["gdhs_count_current", "top10_herfindahl", "gdhs_change_pct"],
        dataset_id="gdhs.daily",
        coverage="available",
    )

    fina_start = (pd.Timestamp(lookback_start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    panel = merge_quality_into_panel(
        panel,
        data_provider,
        DataRequest.build(start=fina_start, end=end, stock_codes=codes),
        required_columns=("roe_waa", "netprofit_yoy", "ocf_to_profit"),
    )

    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Compute 3 orthogonal factor blocks before weekly slicing so rolling windows are complete.
    panel["pv_raw"] = _pv_composite_6(panel)
    gdhs_s = gdhs_score(panel)
    panel["gdhs_raw"] = gdhs_s.reindex(panel.index) if gdhs_s is not None else np.nan
    panel["quality_raw"] = quality_score(panel).reindex(panel.index)

    eligible = apply_small_cap_funnel(
        panel,
        data_provider=data_provider,
        start=lookback_start,
        end=end,
        require_fundamentals=True,
    )
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    all_dates = pd.Series(sorted(panel["trade_date"].dropna().unique()))
    rebalance_dates = set(all_dates.loc[weekly_rebalance_mask(all_dates)])
    eval_start = pd.Timestamp(start)
    eligible = eligible.loc[
        eligible["trade_date"].ge(eval_start) & eligible["trade_date"].isin(rebalance_dates)
    ].copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    # SW-L2 industry-neutral z-scoring on each block before 50/25/25 blend.
    eligible = industry_neutralize(eligible, "pv_raw", "industry_l2")
    eligible = industry_neutralize(eligible, "gdhs_raw", "industry_l2")
    eligible = industry_neutralize(eligible, "quality_raw", "industry_l2")

    eligible["score"] = (
        0.50 * eligible["pv_raw_neutral"]
        + 0.25 * eligible["gdhs_raw_neutral"]
        + 0.25 * eligible["quality_raw_neutral"]
    )
    eligible = eligible.dropna(subset=["score"]).copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = apply_rank_buffer(eligible, buy_n=int(buy_n), hold_n=int(hold_n))
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    day_counts = selected.groupby("trade_date")["stock_code"].transform("count").clip(lower=int(buy_n)).astype(float)
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / day_counts
    selected["industry_tag"] = selected["industry_l2"]
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "gdhs.daily", "fina_indicator", "industry_pit"],
        selected["trade_date"],
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID, STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", f"local_tushare:{STRATEGY_ID}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_ind_neutral_weekly"
    signals["alpha_tag"] = "pv6_gdhs3_quality3_no_moneyflow"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "gdhs_quarterly_forward_filled;pit_industry_dependency"

    daily = selected.groupby("trade_date", as_index=False).agg(
        n_names=("stock_code", "nunique"),
        n_industries=("industry_l2", "nunique"),
    )
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily
