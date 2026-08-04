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
from short_alpha_admission.schema import normalise_signals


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


def _pct_to_decimal(s: pd.Series) -> pd.Series:
    """Convert percentage pct_change to decimal (e.g. +1.2 -> 0.012)."""
    return s / 100.0


def _compute_f1_amount(panel: pd.DataFrame) -> pd.Series:
    """F1: 成交额倒序 = -amount_ma5 (low amount = liquidity premium)."""
    amt = panel.groupby("stock_code", group_keys=False)["amount_cny"].transform(
        lambda x: x.rolling(5, min_periods=2).mean(),
    )
    return (-amt).fillna(0.0)


def _compute_f2_mom20(panel: pd.DataFrame) -> pd.Series:
    """F2: 20日动量倒序 = -cumret_20 (reversal effect)."""
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(_pct_to_decimal)
    cumret = ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(20, min_periods=5).apply(
            lambda y: np.prod(1 + y) - 1, raw=True,
        ),
    )
    return (-cumret).fillna(0.0)


def _compute_f3_lowvol_20(panel: pd.DataFrame) -> pd.Series:
    """F3: 20日低波动 = -ts_std(ret, 20)."""
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(_pct_to_decimal)
    vol = ret.groupby(panel["stock_code"], group_keys=False).transform(
        lambda x: x.rolling(20, min_periods=5).std(),
    )
    return (-vol).fillna(0.0)


def _cross_sectional_zscore(series: pd.Series, group: pd.Series) -> pd.Series:
    """Cross-sectional z-score by group (trade_date)."""
    return series.groupby(group, group_keys=False).transform(
        lambda x: (x - x.mean()) / (x.std() + 1e-10),
    )


def _industry_neutralize(
    df: pd.DataFrame,
    value_col: str,
    industry_col: str,
) -> pd.DataFrame:
    """Demean within-industry for the given column."""
    neutral_col = f"{value_col}_neutral"
    df[neutral_col] = np.nan
    has_ind = df[industry_col].notna()
    for d in sorted(df["trade_date"].unique()):
        mask = (df["trade_date"] == d) & has_ind
        if mask.sum() < 5:
            df.loc[mask, neutral_col] = df.loc[mask, value_col]
            continue
        sub = df.loc[mask]
        fv = sub[value_col].values
        inds = sub[industry_col].values
        result = np.full(len(sub), 0.0)
        for ind_val in np.unique(inds):
            ind_mask = inds == ind_val
            if ind_mask.sum() < 3:
                result[ind_mask] = fv[ind_mask]
                continue
            result[ind_mask] = fv[ind_mask] - np.mean(fv[ind_mask])
        df.loc[mask, neutral_col] = result
    return df


def _compute_daily_rank_ic(
    df: pd.DataFrame,
    factor_zscore_cols: list[str],
    fwd_ret_col: str = "fwd_ret",
    min_stocks: int = 30,
) -> pd.DataFrame:
    """Compute cross-sectional rank IC per factor per date using Spearman correlation."""
    from scipy.stats import spearmanr
    dates = sorted(df["trade_date"].unique())
    ic_records = []
    for d in dates:
        sub = df[df["trade_date"] == d].dropna(subset=factor_zscore_cols + [fwd_ret_col])
        if len(sub) < min_stocks:
            continue
        row = {"trade_date": d}
        for col in factor_zscore_cols:
            vals = sub[col].values
            fwd = sub[fwd_ret_col].values
            mask = np.isfinite(vals) & np.isfinite(fwd)
            if mask.sum() >= min_stocks:
                factor_values = vals[mask]
                forward_values = fwd[mask]
                # A constant cross-section has no rank information. Avoid
                # scipy's ConstantInputWarning and keep the existing neutral
                # contribution convention.
                if np.ptp(factor_values) == 0 or np.ptp(forward_values) == 0:
                    row[col] = 0.0
                else:
                    ic_val, _ = spearmanr(factor_values, forward_values)
                    row[col] = ic_val if not np.isnan(ic_val) else 0.0
            else:
                row[col] = 0.0
        ic_records.append(row)
    if not ic_records:
        return pd.DataFrame()
    ic_df = pd.DataFrame(ic_records).set_index("trade_date")
    return ic_df


def _compute_rolling_ic(
    daily_ic: pd.DataFrame,
    halflife: int = IC_HALFLIFE,
    min_periods: int = IC_MIN_PERIODS,
) -> pd.DataFrame:
    """Compute exponentially weighted rolling IC."""
    return daily_ic.ewm(halflife=halflife, min_periods=min_periods, ignore_na=True).mean()


def _ic_to_weights(ic_values: np.ndarray, method: str = "positive") -> np.ndarray:
    """Map IC values to factor weights."""
    vals = np.nan_to_num(ic_values.copy(), nan=0.0)
    if method == "positive":
        weights = np.maximum(vals, 0)
    else:
        weights = vals.copy()
    total = weights.sum()
    if total > 0:
        weights = weights / total
    else:
        weights = np.ones(len(vals)) / len(vals)
    weights = np.clip(weights, MIN_WEIGHT, 0.70)
    weights = weights / weights.sum()
    return weights


def _volatility_risk_control(
    csi500_ret: pd.Series | None,
    trade_dates: list[pd.Timestamp],
) -> dict[pd.Timestamp, float]:
    """Compute position multiplier per date based on CSI500 trailing volatility."""
    if csi500_ret is None or len(csi500_ret) < VOL_WINDOW:
        return {d: 1.0 for d in trade_dates}

    rolling_vol = csi500_ret.rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std()
    vol_pctile = rolling_vol.rank(pct=True)
    vol_pctile = vol_pctile.fillna(0.5)

    multipliers = {}
    prev_mult = 1.0
    for d in trade_dates:
        if d not in vol_pctile.index:
            multipliers[d] = prev_mult
            continue
        pct = vol_pctile.loc[d]
        mult = 1.0
        for threshold, reduction in VOL_TIERS:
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
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Compute pct_change from close if not already in raw data
    panel["pct_change"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.pct_change().fillna(0.0) * 100.0,
    )

    # Enrich with daily_basic
    db = data_provider.read("daily_basic", request)
    if not db.empty:
        panel = panel.merge(
            db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        panel["circ_mv_cny"] = np.nan
        panel["turnover_rate_f_pct"] = np.nan

    # Compute factors
    factor_cols = {
        "f1_amount": _compute_f1_amount(panel),
        "f2_mom20": _compute_f2_mom20(panel),
        "f3_lowvol20": _compute_f3_lowvol_20(panel),
    }

    # Cross-sectional z-score each factor
    for fname, fvalues in factor_cols.items():
        zcol = f"{fname}_zscore"
        panel[zcol] = _cross_sectional_zscore(fvalues, panel["trade_date"]).fillna(0.0)

    # Industry neutralization (Shenwan level-2, demean)
    ind = data_provider.read("industry_pit", request)
    if not ind.empty:
        ind_map = ind.drop_duplicates(subset=["stock_code", "trade_date"])
        panel = panel.merge(
            ind_map[["stock_code", "trade_date", "industry_l2"]],
            on=["stock_code", "trade_date"], how="left", validate="many_to_one",
        )
        for fname in ["f1_amount", "f2_mom20", "f3_lowvol20"]:
            zcol = f"{fname}_zscore"
            if zcol not in panel.columns:
                continue
            panel = _industry_neutralize(panel, zcol, "industry_l2")
            ncol = f"{zcol}_neutral"
            if ncol in panel.columns:
                neutralized = panel[ncol].notna()
                panel.loc[neutralized, zcol] = panel.loc[neutralized, ncol]
    else:
        panel["industry_l2"] = "UNKNOWN"

    # Compute forward returns for IC
    fwd_horizon = kwargs.get("hold_days", DEFAULT_HOLD_DAYS)
    ret = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(
        lambda x: x.shift(-fwd_horizon).rolling(fwd_horizon, min_periods=1).sum(),
    )
    panel["fwd_ret"] = _pct_to_decimal(ret.fillna(0.0))

    # Rolling IC-weighted fusion
    factor_zcols = ["f1_amount_zscore", "f2_mom20_zscore", "f3_lowvol20_zscore"]
    daily_ic = _compute_daily_rank_ic(panel, factor_zcols, "fwd_ret")
    rolling_ic = _compute_rolling_ic(daily_ic) if not daily_ic.empty else pd.DataFrame()

    # Compute composite score per date
    panel["score"] = 0.0
    trade_dates = sorted(panel["trade_date"].unique())
    latest_ic = None

    for d in trade_dates:
        mask = panel["trade_date"] == d
        prev_dates = rolling_ic.index[rolling_ic.index <= d] if not rolling_ic.empty else []
        if len(prev_dates) > 0:
            latest_ic = rolling_ic.loc[prev_dates[-1]]
        if latest_ic is not None and isinstance(latest_ic, pd.Series):
            weights = _ic_to_weights(np.array([latest_ic.get(c, 0.0) for c in factor_zcols]))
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

    # Volatility risk control (CSI500 benchmark)
    if root is not None:
        bm_path = root / "data" / "tushare" / "benchmark" / "benchmark_zz500.parquet"
    else:
        bm_path = Path("data/tushare/benchmark/benchmark_zz500.parquet")

    csi500_ret = None
    if bm_path.exists():
        bm_df = pd.read_parquet(bm_path)
        bm_df["trade_date"] = pd.to_datetime(bm_df["trade_date"])
        bm_df = bm_df.sort_values("trade_date")
        if "pct_change" in bm_df.columns:
            csi500_ret = _pct_to_decimal(bm_df.set_index("trade_date")["pct_change"])
        elif "close" in bm_df.columns:
            csi500_ret = bm_df.set_index("trade_date")["close"].pct_change().fillna(0.0)

    signal_dates = [pd.Timestamp(d) for d in sorted(selected["trade_date"].unique())]
    vol_mult = _volatility_risk_control(csi500_ret, signal_dates)

    # Apply volatility multiplier to target_weight
    selected["trade_date_ts"] = pd.to_datetime(selected["trade_date"])
    selected["vol_mult"] = selected["trade_date_ts"].map(vol_mult).fillna(1.0)
    selected["target_weight"] = selected["target_weight"] * selected["vol_mult"]
    selected["target_weight"] = selected["target_weight"] / selected.groupby("trade_date")["target_weight"].transform("sum")

    # Known-at
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic"], selected["trade_date"]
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
