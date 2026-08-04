"""Small-cap price-volume divergence and low-volatility strategy."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals
from .small_cap_universe import apply_universe_history, load_universe


STRATEGY_VERSION = "v1"


def _rolling_price_volume_corr(panel: pd.DataFrame, window: int = 20) -> pd.Series:
    pieces = []
    for _, group in panel.groupby("stock_code", sort=False):
        corr = group["close"].rolling(window, min_periods=10).corr(group["volume_shares"])
        pieces.append(corr)
    return pd.concat(pieces).reindex(panel.index) if pieces else pd.Series(index=panel.index, dtype=float)


def build_small_cap_div_lowvol(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 30,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the 30% size + 50% divergence + 20% low-vol candidate."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    basic = data_provider.read("daily_basic", request)
    panel = panel.merge(
        basic[["stock_code", "trade_date", "circ_mv_cny"]],
        on=["stock_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    stock_groups = panel.groupby("stock_code", group_keys=False)
    panel["ret_1d"] = stock_groups["close"].pct_change(fill_method=None)
    panel["price_volume_divergence"] = -_rolling_price_volume_corr(panel)
    panel["lowvol_20d"] = -stock_groups["ret_1d"].transform(
        lambda series: series.rolling(20, min_periods=10).std()
    )

    components = {
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
        "price_volume_divergence": panel["price_volume_divergence"],
        "lowvol": panel["lowvol_20d"],
    }
    for name, values in components.items():
        panel[name] = values.groupby(panel["trade_date"], group_keys=False).transform(zscore)
    panel["score"] = (
        0.30 * panel["small"]
        + 0.50 * panel["price_volume_divergence"]
        + 0.20 * panel["lowvol"]
    )
    panel = apply_universe_history(panel, universe_history)

    selected = (
        panel.dropna(subset=["score"])
        .sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "small_cap_div_lowvol",
        STRATEGY_VERSION,
        5,
        "window",
        "local_contract_v1",
        "local_tushare:small_cap_div_lowvol",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_div_lowvol"
    signals["alpha_tag"] = "size_30_divergence_50_lowvol_20"
    signals["capacity_tag"] = "small_medium"
    signals["defect_tags"] = "capacity_small;regime_sensitive;lowvol_lag;price_volume_instability"

    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        mean_score=("score", "mean"),
    ).reset_index()
    daily["strategy_id"] = "small_cap_div_lowvol"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived_full_metric_path"
    return signals, daily
