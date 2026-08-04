"""Price-volume short-cycle composite strategy.

Four independently-verified daily price-volume factors, equal-weight
fused. Three come from QuantGPT's out-of-sample walk-forward validation
(`docs/knowledge/oos_validation_v3_results.json`, 7 rolling windows,
direction_consistency=1.0 on CSI1000/5d); the fourth is the jk2bt
`team_coin_cond_mom` factor (IC_IR +1.34 @5d per analysis_v2
`docs/jk2bt_factors_design.md`), the only Tier-S jk2bt factor with a
positive, significant IC.

Formulas (frozen at import; not re-searched in this project):

    F1 = rank(-1 * ts_corr(close, volume, 5))
    F2 = rank(-1 * ts_delta(close, 5))
    F3 = rank(-1 * ts_delta(volume, 5) / ts_mean(volume, 20))
    F4 = TeamCoin conditional intraday momentum:
         ret_intraday   = close/open - 1
         ret_20d_intra  = ts_mean(ret_intraday, 20)   (per stock)
         vol_20d_intra  = ts_std(ret_intraday, 20)    (per stock)
         flag_vol       = +1 if vol_20d_intra > cross-sectional mean else -1
         F4 = cross_sectional_demean(ret_20d_intra) * flag_vol

Each factor is cross-sectional z-scored per day, then Shenwan L2
industry-demeaned (reusing the same convention as rolling_ic_fusion.py),
then equal-weight summed. Selection: CSI1000, Top 50, hold 5 days.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals
from .rolling_ic_fusion import _cross_sectional_zscore, _industry_neutralize


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 5
CORR_WINDOW = 5
DELTA_WINDOW = 5
VOLUME_MA_WINDOW = 20
TEAMCOIN_WINDOW = 20


def _compute_f1_corr_close_vol(panel: pd.DataFrame) -> pd.Series:
    """F1: rank(-1 * ts_corr(close, volume, 5))."""
    def _roll_corr(group: pd.DataFrame) -> pd.Series:
        return group["close"].rolling(CORR_WINDOW, min_periods=3).corr(group["volume_shares"])

    corr = panel.groupby("stock_code", group_keys=False)[["close", "volume_shares"]].apply(_roll_corr)
    corr.index = panel.index
    return -corr.replace([np.inf, -np.inf], np.nan).fillna(0.0)


def _compute_f2_short_term_rev(panel: pd.DataFrame) -> pd.Series:
    """F2: rank(-1 * ts_delta(close, 5))."""
    delta = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.diff(DELTA_WINDOW),
    )
    return -delta.fillna(0.0)


def _compute_f3_vol_rel_mean(panel: pd.DataFrame) -> pd.Series:
    """F3: rank(-1 * ts_delta(volume, 5) / ts_mean(volume, 20))."""
    delta = panel.groupby("stock_code", group_keys=False)["volume_shares"].transform(
        lambda x: x.diff(DELTA_WINDOW),
    )
    ma = panel.groupby("stock_code", group_keys=False)["volume_shares"].transform(
        lambda x: x.rolling(VOLUME_MA_WINDOW, min_periods=5).mean(),
    )
    ratio = delta / ma.replace(0.0, np.nan)
    return (-ratio).replace([np.inf, -np.inf], np.nan).fillna(0.0)


def _compute_f4_team_coin(panel: pd.DataFrame) -> pd.Series:
    """F4: TeamCoin conditional intraday momentum (jk2bt digest)."""
    ret_intraday = panel["close"] / panel["open"].replace(0.0, np.nan) - 1.0
    ret_intraday = ret_intraday.replace([np.inf, -np.inf], np.nan).fillna(0.0)

    ret_20d = ret_intraday.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(TEAMCOIN_WINDOW, min_periods=5).mean(),
    )
    vol_20d = ret_intraday.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(TEAMCOIN_WINDOW, min_periods=5).std(),
    )
    market_avg_vol = vol_20d.groupby(panel["trade_date"], group_keys=False).transform("mean")
    flag_vol = np.where(vol_20d > market_avg_vol, 1.0, -1.0)

    ret_20d_demeaned = ret_20d.groupby(panel["trade_date"], group_keys=False).transform(
        lambda x: x - x.mean(),
    )
    return (ret_20d_demeaned * flag_vol).fillna(0.0)


def build_pv_short_cycle(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the price-volume short-cycle composite signal."""
    codes = data_provider.universe(pool, as_of=end or start)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    factor_cols = {
        "f1_corr_close_vol": _compute_f1_corr_close_vol(panel),
        "f2_short_term_rev": _compute_f2_short_term_rev(panel),
        "f3_vol_rel_mean": _compute_f3_vol_rel_mean(panel),
        "f4_team_coin": _compute_f4_team_coin(panel),
    }
    for fname, fvalues in factor_cols.items():
        zcol = f"{fname}_zscore"
        panel[zcol] = _cross_sectional_zscore(fvalues, panel["trade_date"]).fillna(0.0)

    factor_zcols = [f"{f}_zscore" for f in factor_cols]

    ind = data_provider.read("industry_pit", request)
    if not ind.empty:
        ind_map = ind.drop_duplicates(subset=["stock_code", "trade_date"])
        panel = panel.merge(
            ind_map[["stock_code", "trade_date", "industry_l2"]],
            on=["stock_code", "trade_date"], how="left", validate="many_to_one",
        )
        for zcol in factor_zcols:
            panel = _industry_neutralize(panel, zcol, "industry_l2")
            ncol = f"{zcol}_neutral"
            if ncol in panel.columns:
                neutralized = panel[ncol].notna()
                panel.loc[neutralized, zcol] = panel.loc[neutralized, ncol]
    else:
        panel["industry_l2"] = "UNKNOWN"

    panel["score"] = panel[factor_zcols].mean(axis=1)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel.dropna(subset=["score"])
    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "pv_short_cycle_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", "local_tushare:pv_short_cycle",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "price_volume_short_cycle"
    signals["alpha_tag"] = "pv_short_cycle_composite"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "mining_derived_factors;large_search_space_not_fully_censused;correlation_with_rolling_ic_pending"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "pv_short_cycle_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
