"""Panic-sell rebound reversal strategy (R-01).

Ported from `jk2bt-main/strategies/30 错杀反弹，掌握人性规律，开启投资新纪元.txt`
(养家大哥). Disposition-adjacent theory, but distinct mechanism from
``cgo_disposition.py``: this bets on a *cross-sectional panic event*
(a broad, correlated sell-off within a small-cap pool) followed by a
mean-reversion bounce, rather than on any single stock's own holding-cost
overhang.

=== Source mechanism ===

The source strategy holds a fixed 5-name basket drawn from a
中小板(399101) bottom-market-cap pool, builds a *synthetic index* from
those 5 held names' own daily returns, and flags a panic day when
``fell_cnt >= n * 0.85`` of the currently-held basket is down both vs.
today's open and vs. yesterday's close. It buys when that synthetic
index is more than 22% below its trailing-10-day high
(``index < max(last_10) * 0.78``), and force-exits if the index breaks
``entry_price * 0.98`` intraday, or after ``hold_days > 10`` while still
declining.

=== Adaptation (frozen, disclosed) ===

The synthetic-index-of-currently-held-names construction is stateful
and path-dependent (it depends on what was bought previously), which
does not fit this project's stateless, cross-sectional-per-day builder
protocol (``validate_inputs`` / ``build_signals`` must not read the
strategy's own prior output). This port keeps the two real thresholds
(85% panic ratio, 22% drawdown-from-10-day-high) but redefines both at
the *pool* level instead of the *held-basket* level:

    pool_t          = bottom market-cap quartile of the CSI1000 universe
                       on trade date t (substituting 399101 -- see the
                       CSI1000-domain caveat shared with every other
                       strategy in this registry)
    panic_ratio_t    = fraction of pool_t with close_t < open_t AND
                        close_t < close_{t-1}
    panic_day_t      = panic_ratio_t >= 0.85
    drawdown_t       = close_t / rolling_max(close, 10) - 1

Eligible names on a panic day: pool_t AND drawdown_t <= -0.22. Score is
``-drawdown_t`` (deepest drawdown first), Top 5, equal weight.

The source's path-dependent trailing stop (``held_index < entry*0.98``)
and variable-length hold (``>10`` days while declining) are **not**
modeled -- this project's execution layer uses a fixed ``hold_days``
and T+1 VWAP entry for every window strategy, and this port follows
that same convention rather than inventing per-strategy exit logic.

=== What is NOT claimed ===

No independent backtest exists for this adapted (pool-level) panic
definition -- the source's own backtest was on the held-basket
construction, which this port does not reproduce exactly.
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

DEFAULT_TOP_N = 5
DEFAULT_HOLD_DAYS = 5
POOL_MCAP_QUANTILE = 0.25
PANIC_RATIO_THRESHOLD = 0.85
DRAWDOWN_WINDOW = 10
DRAWDOWN_THRESHOLD = -0.22


def build_panic_rebound(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the panic-sell rebound signal (see module docstring for adaptation notes)."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=40)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(panel, db, ["circ_mv_cny"], dataset_id="daily_basic")

    panel["prev_close"] = panel.groupby("stock_code", group_keys=False)["close"].shift(1)
    panel["rolling_max_10"] = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda x: x.rolling(DRAWDOWN_WINDOW, min_periods=DRAWDOWN_WINDOW).max(),
    )
    panel["drawdown"] = panel["close"] / panel["rolling_max_10"] - 1.0
    panel["down_vs_open"] = panel["close"] < panel["open"]
    panel["down_vs_prev_close"] = panel["close"] < panel["prev_close"]

    mcap_rank = panel.groupby("trade_date")["circ_mv_cny"].rank(pct=True, method="average")
    panel["in_pool"] = mcap_rank <= POOL_MCAP_QUANTILE

    pool_panel = panel[panel["in_pool"].fillna(False)].copy()
    panic_ratio = pool_panel.groupby("trade_date").apply(
        lambda g: (g["down_vs_open"].fillna(False) & g["down_vs_prev_close"].fillna(False)).mean(),
        include_groups=False,
    )
    panic_days = set(panic_ratio.index[panic_ratio >= PANIC_RATIO_THRESHOLD])

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    eligible = (
        panel["in_pool"].fillna(False)
        & panel["trade_date"].isin(panic_days)
        & (panel["drawdown"] <= DRAWDOWN_THRESHOLD)
    )
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = -selected["drawdown"]
    selected = (
        selected.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    counts = selected.groupby("trade_date")["stock_code"].transform("count")
    selected["target_weight"] = 1.0 / counts.clip(lower=max(int(top_n), 1))

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    from .factor_utils import filter_tradable_pit
    selected = filter_tradable_pit(selected, data_provider, start, end)
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "panic_rebound_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:panic_rebound",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "panic_rebound"
    signals["alpha_tag"] = "panic_rebound"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "pool_level_adaptation_not_held_basket;path_dependent_exit_not_modeled;csi1000_not_399101;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "panic_rebound_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
