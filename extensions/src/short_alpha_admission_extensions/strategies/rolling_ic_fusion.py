"""Rolling IC Fusion v5-clean strategy builder.

Port of rolling_ic_fusion_v5_clean/ from QSearch research project.
Three factors with rolling IC-weighted fusion + industry neutralization:

  F1_amount:  -amount_ma5  (liquidity premium, IC=-0.0455)
  F2_mom20:   -cumret_20   (20-day reversal, IC=-0.0184)
  F3_lowvol20: -ts_std(ret, 20)  (20-day low volatility, IC=+0.0402)

Industry neutralization: Shenwan level-2, demean method.
Volatility risk control: 4-tier position sizing based on CSI500 volatility.
Price limit filter: remove stocks near +/-9.5%.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import (
    attach_complete_industry,
    cross_sectional_standardize,
    daily_rank_ic,
    ic_weights,
    industry_neutralize,
    mature_daily_ic,
    percentage_to_decimal,
    rolling_amount_factor,
    rolling_ic,
    rolling_low_volatility_factor,
    rolling_reversal_factor,
)


STRATEGY_VERSION = "v5_clean_v1"

# ── IC / weight parameters ──
IC_WINDOW = 30
IC_MIN_PERIODS = 20
IC_HALFLIFE = 7
SMOOTH_ALPHA = 0.85
MIN_WEIGHT = 0.05

# ── Volatility risk control tiers ──
VOL_TIERS = [(0.80, 0.75), (0.90, 0.50), (0.95, 0.25)]
VOL_WINDOW = 20
RECOVERY_PCTILE = 0.50

# ── Selection ──
DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 5

# ── Price limit filter ──
LIMIT_THRESHOLD = 0.095


def _volatility_risk_control(
    csi500_ret: pd.Series | None,
    trade_dates: list[pd.Timestamp],
) -> dict[pd.Timestamp, float]:
    """Compute position multiplier per date based on CSI500 trailing volatility."""
    if csi500_ret is None or len(csi500_ret) < VOL_WINDOW:
        return {d: 1.0 for d in trade_dates}

    rolling_vol = csi500_ret.sort_index().rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std()

    multipliers = {}
    prev_mult = 1.0
    for d in trade_dates:
        history = rolling_vol.loc[rolling_vol.index <= d].dropna()
        if history.empty or d not in history.index:
            multipliers[d] = prev_mult
            continue
        # Expanding as-of percentile: never rank today's volatility against a
        # future observation.
        pct = float(history.le(history.loc[d]).mean())
        mult = 1.0
        for threshold, reduction in sorted(VOL_TIERS, key=lambda item: item[0], reverse=True):
            if pct >= threshold:
                mult = reduction
                break
        if prev_mult < 1.0 and pct < RECOVERY_PCTILE:
            mult = 1.0
        multipliers[d] = mult
        prev_mult = mult
    return multipliers


def build_rolling_ic_fusion(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build Rolling IC Fusion v5-clean signals.

    Three factors (rolled IC-weighted):
      F1: -amount_ma5     -- low-amount liquidity premium
      F2: -cumret_20      -- 20-day reversal
      F3: -ts_std(ret,20) -- 20-day low volatility

    Each factor is cross-sectional z-scored per day, then industry-demeaned
    by Shenwan level-2 industry. Composite score = IC-weighted fusion.
    Selection: Top N per day from CSI1000, equal-weight.
    Volatility risk control: 4-tier position sizing.
    Price limit filter: remove stocks near +/-9.5%.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Compute pct_change from close if not already in raw data
    panel["pct_change"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change().fillna(0.0) * 100.0,
    )

    # Compute factors
    factor_cols = {
        "f1_amount": rolling_amount_factor(panel),
        "f2_mom20": rolling_reversal_factor(panel),
        "f3_lowvol20": rolling_low_volatility_factor(panel),
    }

    # Cross-sectional z-score each factor
    for fname, fvalues in factor_cols.items():
        zcol = f"{fname}_zscore"
        panel[zcol] = cross_sectional_standardize(fvalues, panel["trade_date"]).fillna(0.0)

    # Industry neutralization (Shenwan level-2, demean)
    ind = data_provider.read("industry_pit", request)
    panel = attach_complete_industry(panel, ind)
    for fname in ["f1_amount", "f2_mom20", "f3_lowvol20"]:
        zcol = f"{fname}_zscore"
        panel = industry_neutralize(panel, zcol, "industry_l2")
        panel[zcol] = panel[f"{zcol}_neutral"]

    # Compute forward returns for IC
    fwd_horizon = kwargs.get("hold_days", DEFAULT_HOLD_DAYS)
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(
        lambda x: x.shift(-fwd_horizon).rolling(fwd_horizon, min_periods=1).sum(),
    )
    panel["fwd_ret"] = percentage_to_decimal(ret.fillna(0.0))

    # Rolling IC-weighted fusion
    factor_zcols = ["f1_amount_zscore", "f2_mom20_zscore", "f3_lowvol20_zscore"]
    daily_ic = daily_rank_ic(panel, factor_zcols, "fwd_ret")
    # An IC dated T uses returns through T+hold_days and is not observable on
    # T. Shift the completed IC series by the forward horizon before it can
    # influence factor weights.
    trade_index = pd.DatetimeIndex(pd.to_datetime(sorted(panel["trade_date"].unique())))
    matured_ic = mature_daily_ic(daily_ic, trade_index, fwd_horizon)
    rolling_ic_frame = (
        rolling_ic(matured_ic, halflife=IC_HALFLIFE, min_periods=IC_MIN_PERIODS)
        if not matured_ic.empty else pd.DataFrame()
    )

    # Compute composite score per date
    panel["score"] = 0.0
    trade_dates = sorted(panel["trade_date"].unique())
    latest_ic = None

    for d in trade_dates:
        mask = panel["trade_date"] == d
        prev_dates = rolling_ic_frame.index[rolling_ic_frame.index <= d] if not rolling_ic_frame.empty else []
        if len(prev_dates) > 0:
            latest_ic = rolling_ic_frame.loc[prev_dates[-1]]
        if latest_ic is not None and isinstance(latest_ic, pd.Series):
            weights = ic_weights(
                np.array([latest_ic.get(c, 0.0) for c in factor_zcols]),
                min_weight=MIN_WEIGHT,
            )
        else:
            weights = np.ones(len(factor_zcols)) / len(factor_zcols)

        composite = pd.Series(0.0, index=panel.index)
        for j, col in enumerate(factor_zcols):
            composite += panel.loc[mask, col].rank(pct=True).fillna(0.5) * weights[j]
        panel.loc[mask, "score"] = composite

    # Price limit filter
    if LIMIT_THRESHOLD > 0:
        panel = panel[panel["pct_change"].abs() < LIMIT_THRESHOLD * 100].copy()

    # Selection: Top N per day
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

    # Volatility risk control is part of the strategy contract, so the
    # benchmark is mandatory and must be recorded by the provider.
    bm_df = data_provider.read(
        "benchmark_zz500", DataRequest.build(start=start, end=end)
    )
    if bm_df.empty:
        raise ValueError("benchmark_zz500 is required for volatility risk control")
    bm_df["trade_date"] = pd.to_datetime(bm_df["trade_date"])
    bm_df = bm_df.sort_values("trade_date")
    if "pct_change" in bm_df.columns:
        csi500_ret = percentage_to_decimal(bm_df.set_index("trade_date")["pct_change"])
    elif "close" in bm_df.columns:
        csi500_ret = bm_df.set_index("trade_date")["close"].pct_change().fillna(0.0)
    else:
        raise ValueError("benchmark_zz500 requires pct_change or close")

    signal_dates = [pd.Timestamp(d) for d in sorted(selected["trade_date"].unique())]
    vol_mult = _volatility_risk_control(csi500_ret, signal_dates)

    # Apply volatility multiplier to normalized daily target_weight so gross
    # exposure actually scales down to cash under high-volatility tiers.
    selected["trade_date_ts"] = pd.to_datetime(selected["trade_date"])
    selected["vol_mult"] = selected["trade_date_ts"].map(vol_mult).fillna(1.0)
    date_sums = selected.groupby("trade_date")["target_weight"].transform("sum").replace(0.0, np.nan)
    selected["target_weight"] = (selected["target_weight"] / date_sums).fillna(0.0) * selected["vol_mult"]

    # Known-at
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "industry_pit", "benchmark_zz500"], selected["trade_date"]
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "rolling_ic_fusion_v5_clean", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", "local_tushare:rolling_ic_fusion_v5_clean",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "lowvol_fusion_window"
    signals["alpha_tag"] = "rolling_ic_f3_fusion"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "ic_attenuation;lowvol_factor_decay;industry_bet;capacity_medium"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
    ).reset_index()
    daily["strategy_id"] = "rolling_ic_fusion_v5_clean"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
