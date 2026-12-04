"""Right-side-confirmed oversold rebound strategy (R-02).

Ported from `jk2bt-main/strategies/93 【超跌反弹v1.0】3年2.3倍的超跌反弹小牛股.txt`
(_查尔斯葱_). Distinct from ``panic_rebound.py`` (R-01, which buys *into*
an ongoing panic drawdown): this strategy waits for a right-side
confirmation -- a fresh upcross of the 55-day moving average after a
losing streak -- before entering, trading a lower hit-rate-of-catching-
the-bottom for a lower chance of buying into continued decline.

=== Formula (frozen) ===

Universe: CSI1000 domain (substituting the source's unconstrained
all-A universe, per this registry's standing CSI1000-domain caveat),
excluding ST, STAR-board (688xxx), and names with fewer than 250
trading days of history in the read window (proxy for "listed <250
days", same caveat as ``micro_cap_core.py``'s ``_has_min_listing_history``).
Additional floor: ``circ_mv_cny > 50e8`` (source says "circulating_cap
>50", unit not made explicit in the community code; 50亿 CNY is the
disclosed reading used here) and ``roe_waa > 0`` (fail-closed on
missing fundamental data, via ``quality_factors.merge_quality_into_panel``).

Buy condition (all must hold on trade date t):

    ma55_t = close.rolling(55).mean()
    upcross_t = (close_t > ma55_t) & (close_{t-1} <= ma55_{t-1})
    crossings_40d = count of upcross events in the trailing 40 days
    1 <= crossings_40d <= 3
    AND at least one upcross in the trailing 3 days
    AND close_t > ma55_t                     (currently above)
    AND min(close, 10d) == min(close, 60d)    (10-day low == 60-day low;
                                                 "right side" -- no new
                                                 low made outside the
                                                 last 10 days)

Score: ``roe_waa`` descending (source: "top-10 by ROE, buy top 5" --
this port ranks all buy-signal names by ROE and takes the top 5
directly, since a fixed-size prefilter pool of exactly 10 is not a
separable step here). Top 5, equal weight, hold 5 days.

=== What is NOT modeled ===

The source's path-dependent exit (MA5 break / -5% day / -5% off
intraday high / -5% cumulative loss / price < ma55*0.98) is not
modeled -- this project's window strategies use a fixed hold_days and
T+1 VWAP entry, consistent with every other strategy in this registry.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features
from .quality_factors import merge_quality_into_panel
from .tradable_universe import attach_pit_st_flags


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 5
DEFAULT_HOLD_DAYS = 5
MA_WINDOW = 55
CROSS_LOOKBACK = 40
RECENT_CROSS_WINDOW = 3
MIN_CROSSINGS = 1
MAX_CROSSINGS = 3
SHORT_LOW_WINDOW = 10
LONG_LOW_WINDOW = 60
MIN_CIRC_MV_CNY = 50e8
MIN_HISTORY_TRADING_DAYS = 250


def _has_oversold_history(panel: pd.DataFrame, min_days: int = MIN_HISTORY_TRADING_DAYS) -> pd.Series:
    order = panel.groupby("stock_code").cumcount() + 1
    by_obs = order >= min_days
    if "list_date" not in panel.columns or "trade_date" not in panel.columns:
        return by_obs
    raw_list = panel["list_date"].astype(str).str.strip()
    list_dt = pd.to_datetime(raw_list, format="%Y%m%d", errors="coerce").fillna(
        pd.to_datetime(panel["list_date"], errors="coerce"),
    )
    trade_dt = pd.to_datetime(panel["trade_date"], errors="coerce")
    min_calendar_days = int(round(min_days * 365.0 / 250.0))
    by_list = (trade_dt - list_dt).dt.days >= min_calendar_days
    return by_list.where(list_dt.notna(), by_obs).astype(bool)


def build_oversold_rebound(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the right-side-confirmed oversold rebound signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(MIN_HISTORY_TRADING_DAYS * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = panel[~panel["stock_code"].astype(str).str.contains(r"(?:^|\.)688", regex=True)].copy()
    stock_basic = data_provider.read("stock_basic", DataRequest.build(stock_codes=codes))
    if (
        isinstance(stock_basic, pd.DataFrame)
        and not stock_basic.empty
        and {"stock_code", "list_date"}.issubset(stock_basic.columns)
    ):
        panel = panel.merge(
            stock_basic[["stock_code", "list_date"]].drop_duplicates("stock_code", keep="last"),
            on="stock_code",
            how="left",
        )

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(panel, db, ["circ_mv_cny"], dataset_id="daily_basic")

    panel = attach_pit_st_flags(panel, data_provider, request)

    panel["has_min_history"] = _has_oversold_history(panel)

    panel["ma55"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(MA_WINDOW, min_periods=MA_WINDOW).mean(),
    )
    above = panel["close"] > panel["ma55"]
    # NOTE: shifting a bool Series upcasts it to float64 (NaN needs a float
    # slot for the leading row), so `.fillna(False)` alone leaves the
    # non-null entries as 1.0/0.0 rather than True/False -- `~` on that
    # would silently invert the wrong thing. Force back to bool explicitly
    # before inverting.
    above_prev = panel.groupby("stock_code", group_keys=False).apply(
        lambda g: (g["close"] > g["ma55"]).shift(1), include_groups=False,
    ).reset_index(level=0, drop=True)
    above_prev_bool = above_prev.fillna(False).astype(bool)
    upcross = above & ~above_prev_bool
    panel["upcross"] = upcross
    panel["crossings_40d"] = panel.groupby("stock_code", group_keys=False)["upcross"].transform(
        lambda x: x.rolling(CROSS_LOOKBACK, min_periods=1).sum(),
    )
    panel["recent_cross"] = panel.groupby("stock_code", group_keys=False)["upcross"].transform(
        lambda x: x.rolling(RECENT_CROSS_WINDOW, min_periods=1).max(),
    ).astype(bool)

    panel["low_10"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(SHORT_LOW_WINDOW, min_periods=SHORT_LOW_WINDOW).min(),
    )
    panel["low_60"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(LONG_LOW_WINDOW, min_periods=LONG_LOW_WINDOW).min(),
    )
    panel["right_side_confirmed"] = (panel["low_10"] - panel["low_60"]).abs().lt(1e-9)

    panel = merge_quality_into_panel(
        panel, data_provider, request, required_columns=("roe_waa",),
    )

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    roe_ok = pd.to_numeric(panel["roe_waa"], errors="coerce") > 0.0
    eligible = (
        ~panel["is_st_pit"].astype(bool)
        & panel["has_min_history"].fillna(False)
        & (panel["circ_mv_cny"].fillna(0) > MIN_CIRC_MV_CNY)
        & roe_ok
        & panel["crossings_40d"].between(MIN_CROSSINGS, MAX_CROSSINGS)
        & panel["recent_cross"]
        & above.reindex(panel.index).fillna(False)
        & panel["right_side_confirmed"].fillna(False)
    )
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = pd.to_numeric(selected["roe_waa"], errors="coerce")
    selected = (
        selected.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "fina_indicator"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "oversold_rebound_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:oversold_rebound",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "oversold_rebound"
    signals["alpha_tag"] = "oversold_rebound"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "path_dependent_exit_not_modeled;csi1000_not_all_a;circ_mv_unit_assumed;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "oversold_rebound_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
