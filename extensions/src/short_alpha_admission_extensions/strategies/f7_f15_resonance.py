"""F7+F15 resonance strategy builder for the admission system.

Strategy logic (from F7_F15_共振策略 research package):

  F7  = zscore(close / ts_max(high, 252))              — 52-week high proximity
  F15 = zscore(buy_lg_vol / (buy_lg_vol + sell_lg_vol)) — large-order buy ratio
  (v8 adds 60d rolling beta filter vs CSI1000: bull beta_max=1.5, bear beta_max=0.9)

  Resonance condition: F7 zscore > 0 AND F15 zscore > 0
  Combined score: F7 + F15
  Selection: Top N (default 10) by combined score
  Hold: 5 trading days
  Entry: next_vwap

References:
  - joinquant/f7_f15_resonance_joinquant.py
  - factor_definitions/F7_high_pct_52w_v2.json
  - factor_definitions/F15_mf_vol_ratio_v2.json
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features
from .strategy_utils import calendar_lookback_date


_WARMUP_LOOKBACK = 365  # calendar days (~252 trading days) for factor warmup

STRATEGY_VERSION = "v1_pure_resonance"
V8_VERSION = "v8_improved"


def build_f7_f15_resonance(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 10,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build pure F7+F15 resonance signals.

    Parameters
    ----------
    root : Path
        Project root required by the strategy builder protocol.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool (default "csi1000").
    top_n : int
        Number of stocks to select per trade date (default 10).
    data_provider : MarketDataProvider
        Local Tushare data provider.

    Returns
    -------
    signals : pd.DataFrame
        Normalised signal rows.
    daily : pd.DataFrame
        Per-date summary (n_names, strategy_id, etc.).
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lb_start = calendar_lookback_date(start, _WARMUP_LOOKBACK)
    request = DataRequest.build(start=lb_start, end=end, stock_codes=codes)

    # ── Load stock_daily for F7 (close, high) ──
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = panel.sort_values(["stock_code", "trade_date"])
    g = panel.groupby("stock_code", group_keys=False)

    # ── F7: zscore(close / ts_max(high, 252)) ──
    # Rolling max of high over 252 trading days, min period 100
    panel["high_252"] = g["high"].transform(lambda s: s.rolling(252, min_periods=100).max())
    panel["high_252"] = panel["high_252"].replace(0, np.nan)
    panel["f7_raw"] = panel["close"] / panel["high_252"]
    panel["f7"] = panel.groupby("trade_date", group_keys=False)["f7_raw"].transform(zscore)

    # Discard warmup data before signal period
    panel = panel[panel["trade_date"] >= start].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # ── Load moneyflow for F15 (buy_lg_vol, sell_lg_vol) ──
    mf = data_provider.read("moneyflow", request)
    panel = merge_required_features(
        panel,
        mf,
        ["buy_lg_vol", "sell_lg_vol"],
        dataset_id="moneyflow",
        coverage="available",
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    buy = pd.to_numeric(panel["buy_lg_vol"], errors="coerce")
    sell = pd.to_numeric(panel["sell_lg_vol"], errors="coerce")
    total = buy + sell
    panel["f15_raw"] = np.where(total > 0, buy / total, 0.5)

    # ── F15 cross-sectional zscore ──
    panel["f15"] = panel.groupby("trade_date", group_keys=False)["f15_raw"].transform(zscore)

    # ── Resonance: F7 > 0 AND F15 > 0, combined score = F7 + F15 ──
    panel["resonance"] = (panel["f7"] > 0) & (panel["f15"] > 0)
    panel["combined_score"] = np.where(panel["resonance"], panel["f7"] + panel["f15"], -999.0)

    # ── Selection: top N per day by combined_score ──
    resonance_pool = panel[panel["resonance"]]
    if resonance_pool.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = (
        resonance_pool
        .sort_values(["trade_date", "combined_score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    selected["rank_pct"] = selected.groupby("trade_date")["combined_score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    # ── Normalise signals ──
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "moneyflow"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "f7_f15_resonance",
        STRATEGY_VERSION,
        5,
        "window",
        "local_contract_v1",
        "local_tushare:stock_daily+moneyflow",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "momentum_flow_resonance"
    signals["alpha_tag"] = "f7_high_proximity_f15_large_buy_ratio"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = (
        "moneyflow_short_history;"
        "ma200_timing_not_applied;"
        "f7_stale_in_trendless_market"
    )


    # ── Daily summary ──
    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "f7_f15_resonance"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "external_research"

    return signals, daily


def build_f7_f15_resonance_v8(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 10,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build v8 improved variant with MA200 timing filter.

    v8 improvements implemented:
    1. CSI1000 MA200 timing: skip signal dates where CSI1000 close <= MA200
        (prevents trading in bear markets, same approach as research v8)

    v8 improvements implemented:
    1. CSI1000 MA200 timing: skip signal dates where CSI1000 close <= MA200
        (prevents trading in bear markets, same approach as research v8)
    2. Low-beta filter per stock: 60d rolling OLS beta vs CSI1000
        (bull beta_max=1.5, bear beta_max=0.9)

    v8 improvements NOT implemented (future):
    - IM futures hedge for Beta neutralisation
    - Volatility-weighted position sizing
    - Concentration risk management (single industry <= 25%)

    Research reference from F7_F15_共振策略_实盘验证包:
      strategies/f7_f15_v8_improved.py — 5-dimensional timing scoring engine
      Key finding: pure baseline IS Sharpe 1.01, but -24% in 2026 bear market.
      MA200 timing prevents trading in extended bear markets at cost of
      reduced signal density (~70% skip rate in 2026 bear).
    """
    # 1. Generate baseline signals first
    signals, daily = build_f7_f15_resonance(
        root, start, end, pool=pool, top_n=top_n,
        data_provider=data_provider, **kwargs,
    )
    if signals.empty:
        # Override strategy_id for v8
        signals["strategy_id"] = "f7_f15_resonance_v8"
        signals["strategy_version"] = V8_VERSION
        daily["strategy_id"] = "f7_f15_resonance_v8"
        daily["strategy_version"] = V8_VERSION
        return signals, daily

    # 2. Load benchmark CSI1000 data for MA200 computation
    lb_start = calendar_lookback_date(start, 420)  # ~2 years warmup
    bm_request = DataRequest.build(start=lb_start, end=end)
    bm = data_provider.read("benchmark_csi1000", bm_request)
    if bm.empty:
        raise ValueError("benchmark_csi1000 is required for f7_f15_resonance_v8")
    missing_benchmark_columns = sorted({"trade_date", "close"}.difference(bm.columns))
    if missing_benchmark_columns:
        raise ValueError(
            "benchmark_csi1000 is missing required columns: "
            f"{missing_benchmark_columns}"
        )

    bm = bm.sort_values("trade_date").copy()
    if "daily_return" not in bm.columns:
        bm["daily_return"] = pd.to_numeric(bm["close"], errors="coerce").pct_change()
    bm["ma200"] = bm["close"].rolling(200, min_periods=60).mean()

    # 3. Flag dates where CSI1000 close > MA200 (tradable)
    bm_good = bm[bm["close"] > bm["ma200"]][["trade_date"]].copy()
    bm_good["ma200_ok"] = True

    # 4. Filter signals: only keep dates where CSI1000 > MA200
    signals = signals.merge(
        bm_good[["trade_date", "ma200_ok"]],
        left_on="signal_date",
        right_on="trade_date",
        how="left",
        validate="many_to_one",
    )
    ma200_mask = signals["ma200_ok"].fillna(False).astype(bool)
    signals_filtered = signals[ma200_mask].drop(
        columns=["trade_date", "ma200_ok"]
    ).copy()

    if signals_filtered.empty:
        total_dates = daily["trade_date"].nunique()
        return pd.DataFrame(), pd.DataFrame({
            "strategy_id": ["f7_f15_resonance_v8"],
            "strategy_version": [V8_VERSION],
            "trade_date": [pd.NaT],
            "n_names": [0],
            "skipped_by_ma200": [total_dates],
            "notes": ["all dates filtered out by MA200 timing"],
        })

    # 5. Renormalise weights per date (skipped dates change count)
    counts = signals_filtered.groupby("signal_date")["stock_code"].transform("count")
    signals_filtered["target_weight"] = 1.0 / counts.replace(0, 1)
    signals_filtered["strategy_version"] = V8_VERSION
    signals_filtered["strategy_id"] = "f7_f15_resonance_v8"
    signals_filtered.loc[counts == 0, "target_weight"] = 0.0

    # ════════════════════════════════════════════════════════════════
    # Step 6: Low-Beta filter per stock
    # Research reference: f7_f15_v8_improved.py, function add_beta()
    #   - 60d OLS rolling beta, min_periods=30
    #   - CSI1000 > MA200 → bull (beta_max=1.5)
    #   - CSI1000 <= MA200 → bear (beta_max=0.9)
    # ════════════════════════════════════════════════════════════════
    if not signals_filtered.empty:
        # 6a. Determine beta_max per signal_date from the already-loaded bm
        bm_regime = bm[["trade_date", "close", "ma200"]].copy()
        bm_regime["beta_max"] = np.where(
            bm_regime["close"] > bm_regime["ma200"],
            1.5,   # bull — allow moderately high beta
            0.9,   # bear — restrict to low-beta stocks
        )

        # 6b. Load stock_daily with pct_change for beta computation
        earliest_signal = signals_filtered["signal_date"].min().strftime("%Y-%m-%d")
        latest_signal = signals_filtered["signal_date"].max().strftime("%Y-%m-%d")
        # Extra lookback of ~90 calendar days (~60 trading days) for beta warmup
        beta_lb_start = calendar_lookback_date(earliest_signal, 90)

        codes = list(signals_filtered["stock_code"].unique())
        beta_req = DataRequest.build(start=beta_lb_start, end=latest_signal, stock_codes=codes)
        beta_panel = data_provider.read("stock_daily", beta_req)

        required_beta_columns = {"stock_code", "trade_date", "close"}
        missing_beta_columns = sorted(required_beta_columns.difference(beta_panel.columns))
        if beta_panel.empty or missing_beta_columns:
            raise ValueError(
                "stock_daily is required for the v8 beta filter"
                + (f"; missing columns={missing_beta_columns}" if missing_beta_columns else "")
            )

        beta_panel = beta_panel.sort_values(["stock_code", "trade_date"]).copy()
        if "pct_change" not in beta_panel.columns:
            beta_panel["pct_change"] = beta_panel.groupby("stock_code")["close"].pct_change() * 100.0

        # 6c. Merge benchmark daily_return for beta computation
        bm_ret = bm[["trade_date", "daily_return"]].rename(
            columns={"daily_return": "bm_ret"}
        )
        beta_panel = beta_panel.merge(bm_ret, on="trade_date", how="left", validate="many_to_one")
        missing_benchmark_returns = beta_panel["bm_ret"].isna() & beta_panel["pct_change"].notna()
        if missing_benchmark_returns.any():
            raise ValueError("benchmark_csi1000 return coverage is incomplete for the v8 beta window")
        beta_panel["ret"] = pd.to_numeric(beta_panel["pct_change"], errors="coerce") / 100.0

        # 6d. Compute 60d rolling OLS beta per stock
        W, MP = 60, 30  # window and min_periods

        def _roll_beta(g: pd.DataFrame) -> pd.Series:
            """Compute 60d rolling beta using OLS formula.

            beta = (n*sum(xy) - sum(x)*sum(y)) / (n*sum(y^2) - sum(y)^2)
            where x=stock_ret, y=bm_ret.
            """
            n = g["ret"].rolling(W, min_periods=MP).count()
            sx = g["ret"].rolling(W, min_periods=MP).sum()
            sy = g["bm_ret"].rolling(W, min_periods=MP).sum()
            sxy = (g["ret"] * g["bm_ret"]).rolling(W, min_periods=MP).sum()
            syy = (g["bm_ret"] ** 2).rolling(W, min_periods=MP).sum()
            b = (n * sxy - sx * sy) / ((n * syy - sy * sy) + 1e-10)
            return b

        beta_panel["beta_60d"] = (
            beta_panel.groupby("stock_code", sort=False)
            .apply(_roll_beta)
            .reset_index(level=0, drop=True)
        )
        beta_panel["beta_60d"] = beta_panel["beta_60d"].clip(-2.0, 5.0)

        # 6e. Merge beta values onto signals_filtered by stock+date
        beta_map = beta_panel[beta_panel["trade_date"].isin(
            signals_filtered["signal_date"]
        )][["stock_code", "trade_date", "beta_60d"]]

        signals_filtered = signals_filtered.merge(
            beta_map,
            left_on=["stock_code", "signal_date"],
            right_on=["stock_code", "trade_date"],
            how="left",
            validate="many_to_one",
        ).drop(columns=["trade_date"])

        # 6f. Apply regime-based beta_max
        signals_filtered = signals_filtered.merge(
            bm_regime[["trade_date", "beta_max"]],
            left_on="signal_date",
            right_on="trade_date",
            how="left",
            validate="many_to_one",
        ).drop(columns=["trade_date"])

        # 6g. Missing beta/regime evidence is ineligible, never neutral.
        signals_filtered = signals_filtered.dropna(subset=["beta_60d", "beta_max"])
        signals_filtered = signals_filtered[
            (signals_filtered["beta_60d"] <= signals_filtered["beta_max"]) &
            (signals_filtered["beta_60d"] >= 0.0)
        ].copy()

        # 6h. Re-normalize weights after filtering high-beta stocks
        if not signals_filtered.empty:
            counts = signals_filtered.groupby("signal_date")["stock_code"].transform("count")
            signals_filtered["target_weight"] = 1.0 / counts.replace(0, 1)
            signals_filtered.loc[counts == 0, "target_weight"] = 0.0

    # 6. Update daily summary
    signal_dates = set(signals_filtered["signal_date"].unique())
    all_dates = set(daily["trade_date"].unique())
    skipped = all_dates - signal_dates

    daily_filtered = daily[daily["trade_date"].isin(signal_dates)].copy()
    daily_filtered["strategy_version"] = V8_VERSION
    daily_filtered["strategy_id"] = "f7_f15_resonance_v8"
    daily_filtered["source_quality"] = "v8_ma200_timed"
    daily_filtered["notes"] = f"v8 MA200 timing active; skipped {len(skipped)}/{len(all_dates)} dates"

    # 7. Override defect_tags — v8 resolves MA200 timing challenge
    signals_filtered["defect_tags"] = (
        "moneyflow_short_history;"
        "f7_stale_in_trendless_market"
    )

    return signals_filtered, daily_filtered
