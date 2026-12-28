"""Alpha-Governor v8.0 unlevered 3-sleeve + MA60->Treasury strategy.

Strategy ID: ``alpha_governor_multiasset_3sleeve_v8_lite``
- Unlevered 3 risk-on sleeves (default: CSI300/A-share equity, Gold ETF, Nasdaq ETF)
- Inverse-volatility weighting with strictly causal rolling volatility (lagged 1 bar)
- MA60 trend gate: any sleeve whose close < MA60 parks its entire weight into
  the safe-haven Treasury bond ETF (default ``511260.SH`` 10Y Treasury)
- Strictly zero-external-dependency, zero-seed deterministic
"""

from __future__ import annotations
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest

from .jq_complement_common import emit_signals

STRATEGY_ID = "alpha_governor_multiasset_3sleeve_v8_lite"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20

DEFAULT_SLEEVES = ("510300.SH", "518880.SH", "513100.SH")
DEFAULT_TREASURY = "511260.SH"


def compute_three_sleeve_weights_frame_lite(
    close_frame: pd.DataFrame,
    *,
    sleeves: tuple[str, ...] = DEFAULT_SLEEVES,
    vol_window: int = 60,
    min_periods: int = 20,
) -> pd.DataFrame:
    """Compute strictly causal unlevered inverse-volatility weights across 3 sleeves.

    Volatility on date ``t`` uses returns strictly up to ``t-1`` (shift(1)) so
    there is zero lookahead bias.
    """
    missing = [s for s in sleeves if s not in close_frame.columns]
    if missing:
        raise ValueError(f"close_frame missing sleeve columns: {missing}")
    px = close_frame[list(sleeves)].apply(pd.to_numeric, errors="coerce").sort_index()
    rets = px.pct_change()
    vol = rets.rolling(vol_window, min_periods=min_periods).std(ddof=1).shift(1)
    inv_vol = 1.0 / vol.replace(0.0, np.nan)
    inv_vol = inv_vol.where(np.isfinite(inv_vol), np.nan)
    row_sum = inv_vol.sum(axis=1)
    weights = inv_vol.div(row_sum, axis=0)
    # Before warm-up completes, default to equal-weight across valid sleeves
    eq = pd.DataFrame(1.0 / len(sleeves), index=px.index, columns=list(sleeves))
    return weights.fillna(eq)


def build_three_sleeve_ma60_targets_lite(
    close_frame: pd.DataFrame,
    *,
    sleeves: tuple[str, ...] = DEFAULT_SLEEVES,
    treasury_symbol: str = DEFAULT_TREASURY,
    vol_window: int = 60,
    ma_window: int = 60,
    rebalance_step: int = HOLD_DAYS,
) -> pd.DataFrame:
    """Apply MA60 trend gate to unlevered 3-sleeve InvVol weights, parking risk-off weight in Treasury."""
    base_w = compute_three_sleeve_weights_frame_lite(close_frame, sleeves=sleeves, vol_window=vol_window)
    px = close_frame[list(sleeves)].apply(pd.to_numeric, errors="coerce").sort_index()
    ma = px.rolling(ma_window, min_periods=ma_window).mean()
    # Strictly causal: compare close[t] vs MA60[t] to generate end-of-day target for t+1
    trend_on = (px >= ma).fillna(True)

    target_cols = [*sleeves, treasury_symbol]
    targets = pd.DataFrame(0.0, index=px.index, columns=target_cols)
    for col in sleeves:
        targets[col] = base_w[col].where(trend_on[col], 0.0)
    targets[treasury_symbol] = (1.0 - targets[list(sleeves)].sum(axis=1)).clip(lower=0.0)

    if rebalance_step > 1 and len(targets) > 0:
        keep_idx = set(targets.index[::rebalance_step])
        held = targets.copy()
        last_row = None
        for dt in targets.index:
            if dt in keep_idx or last_row is None:
                last_row = targets.loc[dt].copy()
            held.loc[dt] = last_row
        targets = held
    return targets


def simulate_three_sleeve_ma60_lite(
    close_frame: pd.DataFrame,
    *,
    sleeves: tuple[str, ...] = DEFAULT_SLEEVES,
    treasury_symbol: str = DEFAULT_TREASURY,
    vol_window: int = 60,
    ma_window: int = 60,
    rebalance_step: int = HOLD_DAYS,
    one_way_cost: float = 0.0005,
) -> dict[str, object]:
    """Run a clean daily simulation of the 3-sleeve + MA60->Treasury strategy."""
    required = [*sleeves, treasury_symbol]
    missing = [c for c in required if c not in close_frame.columns]
    if missing:
        raise ValueError(f"close_frame missing required columns: {missing}")

    targets = build_three_sleeve_ma60_targets_lite(
        close_frame,
        sleeves=sleeves,
        treasury_symbol=treasury_symbol,
        vol_window=vol_window,
        ma_window=ma_window,
        rebalance_step=rebalance_step,
    )
    rets = close_frame[required].apply(pd.to_numeric, errors="coerce").sort_index().pct_change().fillna(0.0)
    # Apply targets decided at close t-1 to returns on day t (zero lookahead)
    held_w = targets.shift(1).fillna(0.0)
    prev_w = held_w.shift(1).fillna(0.0)
    turnover_one_way = 0.5 * (held_w - prev_w).abs().sum(axis=1)
    gross_ret = (held_w * rets).sum(axis=1)
    net_ret = gross_ret - turnover_one_way * (2.0 * one_way_cost)
    nav = (1.0 + net_ret).cumprod()
    peak = nav.cummax()
    dd = nav / peak - 1.0
    n_days = max(1, len(net_ret))
    cagr = float(nav.iloc[-1] ** (252.0 / n_days) - 1.0)
    vol = float(net_ret.std(ddof=1) * np.sqrt(252.0)) if len(net_ret) > 1 else 0.0
    sharpe = float((net_ret.mean() * 252.0) / vol) if vol > 1e-12 else 0.0
    return {
        "targets": targets,
        "daily_return": net_ret,
        "nav": nav,
        "cagr": cagr,
        "sharpe": sharpe,
        "max_drawdown": float(dd.min()),
        "annual_one_way_turnover": float(turnover_one_way.mean() * 252.0),
    }


def build_alpha_governor_multiasset_3sleeve_v8_lite(
    *,
    start: str,
    end: str,
    data_provider: Any,
    sleeves: tuple[str, ...] = DEFAULT_SLEEVES,
    treasury_symbol: str = DEFAULT_TREASURY,
    vol_window: int = 60,
    ma_window: int = 60,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """SAA StrategyBuilder entrypoint for ``alpha_governor_multiasset_3sleeve_v8_lite``."""
    symbols = [*sleeves, treasury_symbol]
    req = DataRequest.build(start=start, end=end, stock_codes=symbols)
    try:
        prices = data_provider.read("etf_daily", req)
    except Exception:
        prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()

    px = prices.copy()
    px["trade_date"] = pd.to_datetime(px["trade_date"], errors="coerce").dt.normalize()
    px["stock_code"] = px["stock_code"].astype(str)
    pivot = px.pivot_table(index="trade_date", columns="stock_code", values="close", aggfunc="last").sort_index()
    if any(sym not in pivot.columns for sym in symbols):
        return pd.DataFrame(), pd.DataFrame()

    targets = build_three_sleeve_ma60_targets_lite(
        pivot,
        sleeves=sleeves,
        treasury_symbol=treasury_symbol,
        vol_window=vol_window,
        ma_window=ma_window,
        rebalance_step=HOLD_DAYS,
    )
    rows: list[dict[str, object]] = []
    for dt in targets.index[::HOLD_DAYS]:
        for sym in symbols:
            w = float(targets.at[dt, sym])
            if w > 1e-6:
                rows.append({
                    "signal_date": pd.Timestamp(dt),
                    "stock_code": str(sym),
                    "target_weight": w,
                    "score": w,
                    "side": "long",
                })
    if not rows:
        return pd.DataFrame(), pd.DataFrame()
    sig_df = pd.DataFrame(rows)
    sig_df["trade_date"] = pd.to_datetime(sig_df["signal_date"])
    signals, obs = emit_signals(
        sig_df[["trade_date", "stock_code", "score"]],
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="",
        beta_tag="cross_asset_3sleeve",
        alpha_tag="invvol_60d_ma60_treasury_park",
        provider=data_provider,
        datasets=["etf_daily"],
    )
    if not signals.empty:
        w_map = sig_df.set_index(["signal_date", "stock_code"])["target_weight"]
        idx = pd.MultiIndex.from_arrays([pd.to_datetime(signals["signal_date"]), signals["stock_code"].astype(str)])
        signals = signals.copy()
        signals["target_weight"] = w_map.reindex(idx).to_numpy()
    return signals, obs
