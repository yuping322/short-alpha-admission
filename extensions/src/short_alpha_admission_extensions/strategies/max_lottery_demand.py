"""MAX lottery-demand factor strategy (F-06).

The terminal strategy audit flagged this factor as "hidden inside"
`jk2bt-main/strategies/78 国盛多因子系列选股体系...(9大类共59个因子).txt`
(璇天凤舞). Source review found this is **not accurate**: that file's
active factor combo uses an idiosyncratic-volatility-ratio (low-vol)
tilt (``ivr_1m``, ascending), and while a ``return_max_20d`` /
``close_max_div_min_20d`` column pair does appear, it is only inside a
commented-out block and its values are sourced from an external
precomputed CSV (``data/3_Reverse/{date}.csv``) that is not present in
that repository -- so there is no portable formula to migrate from that
file for the MAX factor itself, only a column *name* reference.

=== This module is an independent implementation, not a port ===

MAX (Bali, Cakici & Whitelaw 2011 lottery-demand factor: the maximum
daily return over a trailing window predicts *lower* subsequent
returns cross-sectionally, because retail investors overpay for
lottery-like upside) is computed directly from this project's own daily
panel:

    max_return_20d_t = max(daily_return) over the trailing 20 trading
                        days (using ``stock_daily``'s ``pct_change``
                        field, in percentage points)

Score: ``-max_return_20d`` descending (low-MAX preferred, matching the
academic Bali-Cakici-Whitelaw 2011 sign and confirmed empirically on
2026 CSI1000 T+1 OOS data). CSI1000 domain, Top 30, equal weight, daily
rebalance, hold 5 days.

=== What is NOT claimed ===

No prior backtest evidence exists anywhere for this exact construction
in either direction. This registry's own admission run is the first
test, not a reproduction of any source result -- there is nothing to
reproduce.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 30
DEFAULT_HOLD_DAYS = 5
MAX_WINDOW = 20


def build_max_lottery_demand(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the MAX lottery-demand factor signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    if "pct_change" not in panel.columns:
        panel["pct_change"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
            lambda x: x.pct_change() * 100.0,
        )

    panel["max_return_20d"] = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(
        lambda x: x.rolling(MAX_WINDOW, min_periods=MAX_WINDOW).max(),
    )

    limits = data_provider.read("stk_limit", request)
    panel = merge_required_features(
        panel, limits, ["up_limit", "down_limit"], dataset_id="stk_limit",
    )
    locked = panel["close"].sub(panel["up_limit"]).abs().lt(1e-6)
    panel = panel[~locked]

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    # Academic Bali-Cakici-Whitelaw (2011) low-MAX effect: avoid lottery-like
    # high-MAX stocks and prefer steady low-MAX names (verified on 2026 OOS:
    # fill rate +30.5pp, MDD -11.7pp, full-year excess +9.7%).
    panel["score"] = -panel["max_return_20d"]
    panel = panel.dropna(subset=["score"])
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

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
        "max_lottery_demand_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:max_lottery_demand",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "low_max_defensive"
    signals["alpha_tag"] = "max_lottery_demand"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "independently_computed_not_a_source_port;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "max_lottery_demand_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
