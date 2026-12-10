"""CSI300 cold/warm/hot selection switch.

The index level is the circulating-cap-weighted return of CSI300 members.
There is no CSI300 close series in the local contract. The ROE-change filter
from the source note is omitted and recorded on the card. This module does
not read the existing regime-allocation strategy.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .jq_complement_common import (
    apply_pool,
    attach_fina,
    classify_temperature,
    emit_signals,
    load_price_panel,
    percent_cutoff,
    rebalance_dates,
    signal_window,
    universe_codes,
)

STRATEGY_ID = "hs300_temperature_switch_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 20
TOP_N = 5


def _member_index(panel: pd.DataFrame) -> pd.Series:
    frame = panel.sort_values(["stock_code", "trade_date"]).copy()
    frame["ret"] = frame.groupby("stock_code")["close"].pct_change()
    weights = pd.to_numeric(frame.get("circ_mv_cny"), errors="coerce")
    frame["_weight"] = weights.where(weights.gt(0))
    if frame["_weight"].notna().sum() == 0:
        frame["_weight"] = 1.0
    frame["_weight"] = frame["_weight"].fillna(0.0)
    frame["_weighted"] = frame["_weight"] * frame["ret"]
    daily = frame.dropna(subset=["ret"]).groupby("trade_date").agg(
        weighted=("_weighted", "sum"),
        weight=("_weight", "sum"),
    )
    daily_ret = daily["weighted"] / daily["weight"].replace(0, np.nan)
    level = (1.0 + daily_ret.fillna(0.0)).cumprod()
    # A missing member return must not be treated as a flat index day inside
    # the temperature window. Those dates stay NaN and classify_temperature
    # skips them.
    level = level.where(daily_ret.notna())
    return level.sort_index()


def build_hs300_temperature_switch(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    top_n: int = TOP_N,
    pool: str = "csi300",
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    codes, history = universe_codes(data_provider, pool, start, end)
    panel, _request = load_price_panel(
        data_provider, start, end, stock_codes=codes, lookback_days=420, require_basics=True,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_pool(panel, history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    for column in ("pb", "circ_mv_cny", "close"):
        if column not in panel.columns:
            raise ValueError(f"daily_basic/stock_daily column {column} is required")
    panel = attach_fina(
        panel,
        data_provider,
        end,
        ("roa", "ocf_to_profit", "netprofit_yoy"),
        sorted(panel["stock_code"].unique()),
    )
    level = _member_index(panel)
    temperature = classify_temperature(level).rename("temperature")
    panel = panel.merge(temperature.reset_index(), on="trade_date", how="left")
    panel = signal_window(panel, start)
    panel = panel.loc[panel["temperature"].isin(["cold", "warm", "hot"])].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    pb = pd.to_numeric(panel["pb"], errors="coerce")
    ocf = pd.to_numeric(panel["ocf_to_profit"], errors="coerce")
    roa = pd.to_numeric(panel["roa"], errors="coerce")
    growth = pd.to_numeric(panel["netprofit_yoy"], errors="coerce")
    growth_floor = percent_cutoff(growth, 20.0)
    cold = panel["temperature"].eq("cold") & pb.gt(0) & pb.lt(1) & ocf.gt(2.0) & growth.gt(0)
    warm = panel["temperature"].eq("warm") & pb.gt(0) & pb.lt(1) & ocf.gt(1.0) & growth.gt(0)
    hot = panel["temperature"].eq("hot") & pb.gt(3) & ocf.gt(0.5) & growth.gt(growth_floor)
    panel = panel.loc[cold | warm | hot].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    pb = pd.to_numeric(panel["pb"], errors="coerce")
    roa = pd.to_numeric(panel["roa"], errors="coerce")
    value_score = roa / pb.where(pb.gt(0))
    panel["score"] = np.where(panel["temperature"].eq("hot"), roa, value_score)
    panel = panel.loc[rebalance_dates(panel["trade_date"], "monthly")].copy()
    panel = panel.dropna(subset=["score"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    selected = (
        panel.sort_values(["trade_date", "score", "stock_code"], ascending=[True, False, True])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
    )
    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact="local_tushare:hs300_temperature_switch",
        defect_tags="synthetic_csi300_index;inc_return_omitted;external_unverified",
        beta_tag="hs300_temperature",
        alpha_tag="temperature_quality_switch",
        provider=data_provider,
        datasets=["stock_daily", "daily_basic", "fina_indicator", "universe_csi300_pit"],
        daily_columns={"temperature": "temperature"},
    )
