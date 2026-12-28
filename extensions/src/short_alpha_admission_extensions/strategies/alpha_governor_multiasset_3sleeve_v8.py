"""Alpha-Governor v8.0 Unlevered 3-Sleeve Orthogonal Multi-Asset + MA60->Treasury Strategy.

Production SAA implementation of the red-team-verified v8.0 multi-asset strategy:

- **3 Orthogonal Risky Sleeves** (unlevered, sum of weights = 1.0):
  1. **A-Share Alpha Sleeve**: ``alpha_governor_fortress_v8`` (``Eq_Blend``) or supplied
     A-share equity NAV / proxy ETF (e.g., ``510300.SH`` / ``510500.SH``).
  2. **Overseas Equal Basket**: ``513100.SH`` (Nasdaq 100), ``513500.SH`` (S&P 500),
     ``510900.SH`` (H-Share / HSCEI).
  3. **Gold**: ``518880.SH``.

- **Strictly Causal Allocation & Risk-Off Parking**:
  - Rebalanced on monthly (or 20-trading-day) checkpoints using trailing 60-day realized
    volatility inverse-weighting (``w_j = (1 / vol_j) / sum(1 / vol_k)``) across the 3 sleeves.
  - Per-sleeve causal ``MA60`` trend gate: any sleeve whose closing NAV on signal date ``T``
    is below its own trailing 60-day simple moving average parks its entire allocation into
    the Treasury Bond safe sleeve (``511260.SH`` 10Y Treasury, optionally 50/50 with
    ``511090.SH`` 30Y Treasury; falls back to ``CASH`` if no bond ETF is available).
  - Zero leverage (gross exposure <= 1.0), zero random seeds, zero lookahead.

Provides both:
1. ``build_three_sleeve_ma60_targets(...)`` & ``simulate_three_sleeve_ma60(...)`` for
   direct ``CrossMarket`` / ETF backtesting and live target-weight generation.
2. ``build_alpha_governor_multiasset_3sleeve_v8(...)`` adhering to SAA's
   ``StrategyBuilder`` registry protocol.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from ..research.cross_asset import CASH, CrossMarket
from .alpha_governor_fortress_v8 import build_alpha_governor_fortress_v8
from .jq_complement_common import attach_known_at, lookback_start, read_dataset, rebalance_dates

STRATEGY_ID = "alpha_governor_multiasset_3sleeve_v8"
STRATEGY_VERSION = "v8"
FAMILY = "alpha_governor_multiasset_v8"
HOLD_DAYS = 20

A_SHARE_SLEEVE_CODE = "A_SHARE_ALPHA"
DEFAULT_OVERSEAS_ETFS: tuple[str, ...] = ("513100.SH", "513500.SH", "510900.SH")
DEFAULT_GOLD_ETF: str = "518880.SH"
DEFAULT_BOND_ETFS: tuple[str, ...] = ("511260.SH", "511090.SH")
DEFAULT_A_SHARE_PROXY_ETFS: tuple[str, ...] = ("510300.SH", "510500.SH")

DEFAULT_VOL_WINDOW = 60
DEFAULT_MA_WINDOW = 60
DEFAULT_REBAL_STEP = 20


@dataclass(frozen=True)
class ThreeSleeveConfig:
    """Immutable configuration for the unlevered 3-sleeve InvVol + MA60->Treasury engine."""

    overseas_etfs: tuple[str, ...] = DEFAULT_OVERSEAS_ETFS
    gold_etf: str = DEFAULT_GOLD_ETF
    bond_etfs: tuple[str, ...] = DEFAULT_BOND_ETFS
    vol_window: int = DEFAULT_VOL_WINDOW
    ma_window: int = DEFAULT_MA_WINDOW
    rebal_step: int = DEFAULT_REBAL_STEP
    weight_mode: str = "inv_vol"  # "inv_vol" or "equal"
    etf_cost_bps: float = 10.0
    qdii_extra_cost_bps: float = 0.0


def _sleeve_returns_from_closes(closes: pd.DataFrame, codes: tuple[str, ...]) -> pd.Series:
    avail = [c for c in codes if c in closes.columns]
    if not avail:
        return pd.Series(np.nan, index=closes.index, dtype=float)
    rets = closes[avail].ffill().pct_change(fill_method=None)
    return rets.mean(axis=1, skipna=True)


def compute_three_sleeve_weights_frame(
    a_share_ret: pd.Series,
    overseas_ret: pd.Series,
    gold_ret: pd.Series,
    *,
    vol_window: int = DEFAULT_VOL_WINDOW,
    ma_window: int = DEFAULT_MA_WINDOW,
    rebal_step: int = DEFAULT_REBAL_STEP,
    rebalance_dates_index: set[pd.Timestamp] | None = None,
    weight_mode: str = "inv_vol",
) -> pd.DataFrame:
    """Compute strictly causal daily sleeve target weights (a_share, overseas, gold, treasury).

    At signal date ``t``, only returns up to and including ``t`` are used:
    - Realized vol uses ``[t - vol_window, t - 1]`` (excludes same-day return ``t``).
    - Trend gate compares ``nav[t]`` against ``mean(nav[t - ma_window + 1 : t + 1])``.
    """
    idx = a_share_ret.index.intersection(overseas_ret.index).intersection(gold_ret.index).sort_values()
    if idx.empty:
        return pd.DataFrame(columns=["a_share", "overseas", "gold", "treasury"])

    s3 = np.vstack([
        np.nan_to_num(a_share_ret.reindex(idx).to_numpy(dtype=np.float64), nan=0.0),
        np.nan_to_num(overseas_ret.reindex(idx).to_numpy(dtype=np.float64), nan=0.0),
        np.nan_to_num(gold_ret.reindex(idx).to_numpy(dtype=np.float64), nan=0.0),
    ])
    K, L = s3.shape
    px = np.cumprod(1.0 + s3, axis=1)
    min_t = max(int(ma_window), int(vol_window))

    w = np.ones(K, dtype=np.float64) / K
    w_safe = 0.0
    rows: list[tuple[float, float, float, float]] = []

    for t in range(L):
        day = idx[t]
        if rebalance_dates_index is not None:
            is_rebal = (day in rebalance_dates_index) and (t >= min_t - 1)
        else:
            is_rebal = (t >= min_t - 1) and ((t - (min_t - 1)) % max(1, int(rebal_step)) == 0)

        if is_rebal and t >= 2:
            vols = np.std(s3[:, max(0, t - vol_window) : t], axis=1) * np.sqrt(252.0) + 1e-4
            if weight_mode == "inv_vol":
                w_new = 1.0 / vols
                w_new /= float(w_new.sum())
            else:
                w_new = np.ones(K, dtype=np.float64) / K

            ws_new = 0.0
            if ma_window > 0:
                for j in range(K):
                    ma_val = float(np.mean(px[j, t - ma_window + 1 : t + 1]))
                    if float(px[j, t]) < ma_val:
                        ws_new += float(w_new[j])
                        w_new[j] = 0.0
            w, w_safe = w_new, ws_new

        rows.append((float(w[0]), float(w[1]), float(w[2]), float(w_safe)))

    out = pd.DataFrame(rows, index=idx, columns=["a_share", "overseas", "gold", "treasury"])
    return out


def build_three_sleeve_ma60_targets(
    market: CrossMarket,
    first: pd.Timestamp,
    last: pd.Timestamp,
    *,
    a_share_returns: pd.Series | None = None,
    a_share_code: str = A_SHARE_SLEEVE_CODE,
    a_share_proxy_etfs: tuple[str, ...] = DEFAULT_A_SHARE_PROXY_ETFS,
    config: ThreeSleeveConfig = ThreeSleeveConfig(),
    frequency: str | None = "monthly",
) -> pd.DataFrame:
    """Build SAA ``cross_asset.simulate``-compatible target snapshots for the 3-sleeve engine.

    Returns a DataFrame with columns ``[signal_date, effective_date, security_code, target_weight]``
    where weights on every ``effective_date`` are strictly non-negative and sum to ``1.0``.
    """
    closes = market.closes.sort_index()
    calendar = closes.index
    if len(calendar) < 2:
        return pd.DataFrame(columns=["signal_date", "effective_date", "security_code", "target_weight"])

    if a_share_returns is not None:
        r_a = a_share_returns.reindex(calendar).fillna(0.0)
        a_targets: tuple[str, ...] = (a_share_code,)
    else:
        avail_a = tuple(c for c in a_share_proxy_etfs if c in closes.columns)
        if not avail_a:
            raise ValueError("either a_share_returns or an A-share proxy ETF column in market.closes is required")
        r_a = _sleeve_returns_from_closes(closes, avail_a).fillna(0.0)
        a_targets = avail_a

    avail_ov = tuple(c for c in config.overseas_etfs if c in closes.columns)
    if not avail_ov:
        raise ValueError(f"none of overseas_etfs {config.overseas_etfs} found in market.closes")
    r_ov = _sleeve_returns_from_closes(closes, avail_ov).fillna(0.0)

    if config.gold_etf not in closes.columns:
        raise ValueError(f"gold_etf {config.gold_etf!r} not found in market.closes")
    r_gold = _sleeve_returns_from_closes(closes, (config.gold_etf,)).fillna(0.0)

    avail_bonds = tuple(c for c in config.bond_etfs if c in closes.columns)
    rebal_set: set[pd.Timestamp] | None = None
    if frequency == "monthly":
        month_ends = calendar.to_series().groupby(calendar.to_period("M")).tail(1)
        rebal_set = set(pd.DatetimeIndex(month_ends))
    elif frequency == "biweekly":
        rebal_set = set(calendar[9::10])
    elif frequency == "weekly":
        week_ends = calendar.to_series().groupby(calendar.to_period("W-FRI")).tail(1)
        rebal_set = set(pd.DatetimeIndex(week_ends))

    sleeve_w = compute_three_sleeve_weights_frame(
        r_a,
        r_ov,
        r_gold,
        vol_window=config.vol_window,
        ma_window=config.ma_window,
        rebal_step=config.rebal_step,
        rebalance_dates_index=rebal_set,
        weight_mode=config.weight_mode,
    )

    rows: list[tuple[pd.Timestamp, pd.Timestamp, str, float]] = []
    prev_snapshot: tuple[tuple[str, float], ...] | None = None

    for loc in range(len(calendar) - 1):
        sig = calendar[loc]
        eff = calendar[loc + 1]
        if not (first <= eff <= last):
            continue
        if sig not in sleeve_w.index:
            continue
        sw = sleeve_w.loc[sig]
        weights: dict[str, float] = {}

        wa = float(sw["a_share"])
        if wa > 1e-10:
            per_a = wa / float(len(a_targets))
            for code in a_targets:
                weights[code] = weights.get(code, 0.0) + per_a

        wov = float(sw["overseas"])
        if wov > 1e-10:
            per_ov = wov / float(len(avail_ov))
            for code in avail_ov:
                weights[code] = weights.get(code, 0.0) + per_ov

        wg = float(sw["gold"])
        if wg > 1e-10:
            weights[config.gold_etf] = weights.get(config.gold_etf, 0.0) + wg

        wb = float(sw["treasury"])
        if wb > 1e-10:
            if avail_bonds:
                per_b = wb / float(len(avail_bonds))
                for code in avail_bonds:
                    weights[code] = weights.get(code, 0.0) + per_b
            else:
                weights[CASH] = weights.get(CASH, 0.0) + wb

        if not weights:
            weights = {CASH: 1.0}
        total = float(sum(weights.values()))
        norm_items = tuple(sorted((k, v / total) for k, v in weights.items() if v > 1e-10))
        key = tuple((k, round(v, 8)) for k, v in norm_items)
        if key == prev_snapshot:
            continue
        prev_snapshot = key
        for code, wt in norm_items:
            rows.append((sig, eff, code, float(wt)))

    return pd.DataFrame(rows, columns=["signal_date", "effective_date", "security_code", "target_weight"])


def simulate_three_sleeve_ma60(
    a_share_ret: pd.Series,
    overseas_ret: pd.Series,
    gold_ret: pd.Series,
    treasury_ret: pd.Series,
    *,
    a_share_turnover: pd.Series | None = None,
    config: ThreeSleeveConfig = ThreeSleeveConfig(),
) -> pd.DataFrame:
    """Run strictly causal T+1 next-day simulation of the unlevered 3-sleeve + MA60->Treasury strategy."""
    idx = (
        a_share_ret.index
        .intersection(overseas_ret.index)
        .intersection(gold_ret.index)
        .intersection(treasury_ret.index)
        .sort_values()
    )
    if idx.empty:
        return pd.DataFrame(columns=[
            "nav", "net_return", "gross_turnover", "w_a_share", "w_overseas", "w_gold", "w_treasury",
        ])

    r_a = a_share_ret.reindex(idx).fillna(0.0).to_numpy(dtype=np.float64)
    r_ov = overseas_ret.reindex(idx).fillna(0.0).to_numpy(dtype=np.float64)
    r_g = gold_ret.reindex(idx).fillna(0.0).to_numpy(dtype=np.float64)
    r_b = treasury_ret.reindex(idx).fillna(0.0).to_numpy(dtype=np.float64)
    to_a = (
        a_share_turnover.reindex(idx).fillna(0.0).to_numpy(dtype=np.float64)
        if a_share_turnover is not None
        else np.zeros(len(idx), dtype=np.float64)
    )

    # Signal computed at T-1 close is applied to day T return (strict T+1 causality).
    weights_df = compute_three_sleeve_weights_frame(
        pd.Series(r_a, index=idx),
        pd.Series(r_ov, index=idx),
        pd.Series(r_g, index=idx),
        vol_window=config.vol_window,
        ma_window=config.ma_window,
        rebal_step=config.rebal_step,
        weight_mode=config.weight_mode,
    )
    w_exec = weights_df.shift(1).bfill().to_numpy(dtype=np.float64)
    etf_rate = float(config.etf_cost_bps) / 10_000.0
    qdii_rate = float(config.qdii_extra_cost_bps) / 10_000.0

    L = len(idx)
    net_ret = np.zeros(L, dtype=np.float64)
    gross_to = np.zeros(L, dtype=np.float64)
    prev_w = w_exec[0].copy()
    for t in range(L):
        wt = w_exec[t]
        dw = np.abs(wt - prev_w)
        to_sleeve = 0.5 * float(dw.sum())
        cost = to_sleeve * etf_rate + 0.5 * float(dw[1]) * qdii_rate
        net_ret[t] = (
            wt[0] * r_a[t] + wt[1] * r_ov[t] + wt[2] * r_g[t] + wt[3] * r_b[t] - cost
        )
        gross_to[t] = wt[0] * to_a[t] + to_sleeve
        prev_w = wt

    nav = np.cumprod(1.0 + net_ret)
    return pd.DataFrame(
        {
            "nav": nav,
            "net_return": net_ret,
            "gross_turnover": gross_to,
            "w_a_share": w_exec[:, 0],
            "w_overseas": w_exec[:, 1],
            "w_gold": w_exec[:, 2],
            "w_treasury": w_exec[:, 3],
        },
        index=idx,
    )


def _load_etf_closes(
    data_provider: MarketDataProvider,
    start: str,
    end: str | None,
    codes: tuple[str, ...],
    lookback_days: int = 180,
) -> pd.DataFrame:
    """Read ETF daily close panel from ``fund_daily``, ``etf_daily``, or ``stock_daily``."""
    req = DataRequest.build(
        start=lookback_start(start, lookback_days),
        end=end,
        stock_codes=codes,
    )
    for dataset in ("fund_daily", "etf_daily", "stock_daily"):
        frame = read_dataset(data_provider, dataset, req)
        if frame.empty:
            continue
        code_col = "stock_code" if "stock_code" in frame.columns else ("ts_code" if "ts_code" in frame.columns else None)
        if code_col is None or "trade_date" not in frame.columns or "close" not in frame.columns:
            continue
        sub = frame.copy()
        sub["trade_date"] = pd.to_datetime(sub["trade_date"])
        sub["_code"] = sub[code_col].astype(str)
        # Support both ts_code ("518880.SH") and baostock/SAA style ("sh.518880")
        canon_map: dict[str, str] = {}
        for c in codes:
            canon_map[c] = c
            if "." in c:
                num, exch = c.split(".", 1)
                canon_map[f"{exch.lower()}.{num}"] = c
        sub["_canon"] = sub["_code"].map(canon_map)
        sub = sub.loc[sub["_canon"].notna()]
        if sub.empty:
            continue
        if "adj_factor" in sub.columns:
            adj = pd.to_numeric(sub["adj_factor"], errors="coerce")
            sub["_close"] = pd.to_numeric(sub["close"], errors="coerce") * adj.where(adj.notna() & (adj > 0), 1.0)
        else:
            sub["_close"] = pd.to_numeric(sub["close"], errors="coerce")
        piv = (
            sub.pivot_table(index="trade_date", columns="_canon", values="_close", aggfunc="last")
            .sort_index()
        )
        if not piv.empty:
            return piv
    return pd.DataFrame()


def build_alpha_governor_multiasset_3sleeve_v8(
    root: Path,
    start: str,
    end: str | None = None,
    *,
    data_provider: MarketDataProvider,
    overseas_etfs: tuple[str, ...] = DEFAULT_OVERSEAS_ETFS,
    gold_etf: str = DEFAULT_GOLD_ETF,
    bond_etfs: tuple[str, ...] = DEFAULT_BOND_ETFS,
    a_share_proxy_etfs: tuple[str, ...] = DEFAULT_A_SHARE_PROXY_ETFS,
    vol_window: int = DEFAULT_VOL_WINDOW,
    ma_window: int = DEFAULT_MA_WINDOW,
    rebal_step: int = DEFAULT_REBAL_STEP,
    rebalance: str = "monthly",
    hold_days: int = HOLD_DAYS,
    use_a_share_alpha: bool = True,
    a_share_returns: pd.Series | None = None,
    emit_daily: bool = True,
    **kwargs: Any,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build SAA-compliant signals & observations for ``alpha_governor_multiasset_3sleeve_v8``."""
    all_etfs = tuple(dict.fromkeys((*overseas_etfs, gold_etf, *bond_etfs, *a_share_proxy_etfs)))
    etf_closes = _load_etf_closes(data_provider, start, end, all_etfs, lookback_days=max(220, ma_window * 3))
    if etf_closes.empty:
        return pd.DataFrame(), pd.DataFrame()

    avail_ov = tuple(c for c in overseas_etfs if c in etf_closes.columns)
    avail_bonds = tuple(c for c in bond_etfs if c in etf_closes.columns)
    if not avail_ov or gold_etf not in etf_closes.columns:
        return pd.DataFrame(), pd.DataFrame()

    dates = pd.DatetimeIndex(etf_closes.index.sort_values())
    r_ov = _sleeve_returns_from_closes(etf_closes, avail_ov).fillna(0.0)
    r_gold = _sleeve_returns_from_closes(etf_closes, (gold_etf,)).fillna(0.0)

    # Optionally build underlying A-share Alpha sleeve signals from Strategy 1
    eq_signals = pd.DataFrame()
    if use_a_share_alpha and a_share_returns is None:
        try:
            eq_signals, _ = build_alpha_governor_fortress_v8(
                root,
                lookback_start(start, max(160, ma_window * 2)),
                end,
                data_provider=data_provider,
                **kwargs,
            )
        except Exception:
            eq_signals = pd.DataFrame()

    if a_share_returns is not None:
        r_a = a_share_returns.reindex(dates).fillna(0.0)
    else:
        avail_proxy = tuple(c for c in a_share_proxy_etfs if c in etf_closes.columns)
        if avail_proxy:
            r_a = _sleeve_returns_from_closes(etf_closes, avail_proxy).fillna(0.0)
        else:
            r_a = pd.Series(0.0, index=dates, dtype=float)

    rebal_mask = rebalance_dates(pd.Series(dates), rebalance).to_numpy()
    rebal_set = set(dates[rebal_mask])
    sleeve_w = compute_three_sleeve_weights_frame(
        r_a,
        r_ov,
        r_gold,
        vol_window=vol_window,
        ma_window=ma_window,
        rebal_step=rebal_step,
        rebalance_dates_index=rebal_set,
    )

    eq_by_date: dict[pd.Timestamp, pd.DataFrame] = {}
    if not eq_signals.empty:
        eq_tmp = eq_signals.copy()
        eq_tmp["_dt"] = pd.to_datetime(eq_tmp["signal_date"])
        for dt, grp in eq_tmp.groupby("_dt", sort=True):
            eq_by_date[pd.Timestamp(dt)] = grp

    start_ts = pd.Timestamp(start)
    rows: list[dict[str, Any]] = []
    for day in dates:
        if day < start_ts:
            continue
        if not emit_daily and day not in rebal_set:
            continue
        sw = sleeve_w.loc[day]
        w_a = float(sw["a_share"])
        w_ov = float(sw["overseas"])
        w_g = float(sw["gold"])
        w_b = float(sw["treasury"])

        day_weights: dict[str, float] = {}
        if w_a > 1e-8:
            if day in eq_by_date:
                eq_grp = eq_by_date[day]
                ew_sum = float(eq_grp["target_weight"].sum())
                if ew_sum > 1e-9:
                    for _, r in eq_grp.iterrows():
                        sc = str(r["stock_code"])
                        day_weights[sc] = day_weights.get(sc, 0.0) + w_a * float(r["target_weight"]) / ew_sum
                else:
                    day_weights[A_SHARE_SLEEVE_CODE] = day_weights.get(A_SHARE_SLEEVE_CODE, 0.0) + w_a
            else:
                avail_proxy = tuple(c for c in a_share_proxy_etfs if c in etf_closes.columns)
                if avail_proxy:
                    for c in avail_proxy:
                        day_weights[c] = day_weights.get(c, 0.0) + w_a / float(len(avail_proxy))
                else:
                    day_weights[A_SHARE_SLEEVE_CODE] = day_weights.get(A_SHARE_SLEEVE_CODE, 0.0) + w_a

        if w_ov > 1e-8:
            for c in avail_ov:
                day_weights[c] = day_weights.get(c, 0.0) + w_ov / float(len(avail_ov))

        if w_g > 1e-8:
            day_weights[gold_etf] = day_weights.get(gold_etf, 0.0) + w_g

        if w_b > 1e-8:
            if avail_bonds:
                for c in avail_bonds:
                    day_weights[c] = day_weights.get(c, 0.0) + w_b / float(len(avail_bonds))
            else:
                day_weights[CASH] = day_weights.get(CASH, 0.0) + w_b

        total = float(sum(day_weights.values()))
        if total <= 1e-9:
            continue
        for code, wt in sorted(day_weights.items()):
            norm_w = wt / total
            rows.append({
                "trade_date": day,
                "stock_code": code,
                "score": norm_w,
                "raw_weight": norm_w,
                "w_a_share": w_a,
                "w_overseas": w_ov,
                "w_gold": w_g,
                "w_treasury": w_b,
            })

    if not rows:
        return pd.DataFrame(), pd.DataFrame()

    selected = pd.DataFrame(rows)
    frame = attach_known_at(selected, data_provider, ["fund_daily", "stock_daily"])
    frame["target_weight"] = frame["raw_weight"].astype(float)
    frame["score_raw"] = frame["score"].astype(float)
    frame["rank_pct"] = frame.groupby("trade_date")["score"].rank(pct=True, method="average")

    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}),
        STRATEGY_ID,
        STRATEGY_VERSION,
        hold_days,
        "window",
        "local_contract_v1",
        STRATEGY_ID,
        entry_model="next_open",
    )
    signals["beta_tag"] = "multi_asset_3sleeve"
    signals["alpha_tag"] = "invvol_ma60_treasury_park"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "none"

    # Preserve exact unlevered target weights per signal_date
    w_df = selected[["trade_date", "stock_code", "raw_weight"]].copy()
    w_df["signal_date"] = pd.to_datetime(w_df["trade_date"]).dt.strftime("%Y-%m-%d")
    sig_key = pd.to_datetime(signals["signal_date"]).dt.strftime("%Y-%m-%d")
    w_lookup = w_df.set_index(["signal_date", "stock_code"])["raw_weight"]
    mapped = pd.Series(
        [w_lookup.get((d, s), np.nan) for d, s in zip(sig_key, signals["stock_code"])],
        index=signals.index,
        dtype=float,
    )
    valid_m = mapped.notna() & (mapped > 0)
    if valid_m.any():
        signals.loc[valid_m, "target_weight"] = mapped.loc[valid_m]
        denom = signals.groupby("signal_date")["target_weight"].transform("sum").replace(0.0, np.nan)
        signals["target_weight"] = (signals["target_weight"] / denom).fillna(signals["target_weight"])

    daily = (
        selected.groupby("trade_date")
        .agg(
            n_names=("stock_code", "nunique"),
            w_a_share=("w_a_share", "first"),
            w_overseas=("w_overseas", "first"),
            w_gold=("w_gold", "first"),
            w_treasury=("w_treasury", "first"),
        )
        .reset_index()
    )
    daily["strategy_id"] = STRATEGY_ID
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "local_contract_v1"
    return signals, daily


__all__ = [
    "A_SHARE_SLEEVE_CODE",
    "DEFAULT_A_SHARE_PROXY_ETFS",
    "DEFAULT_BOND_ETFS",
    "DEFAULT_GOLD_ETF",
    "DEFAULT_OVERSEAS_ETFS",
    "FAMILY",
    "HOLD_DAYS",
    "STRATEGY_ID",
    "STRATEGY_VERSION",
    "ThreeSleeveConfig",
    "build_alpha_governor_multiasset_3sleeve_v8",
    "build_three_sleeve_ma60_targets",
    "compute_three_sleeve_weights_frame",
    "simulate_three_sleeve_ma60",
]
