"""Same-day board-touch-and-reject rebound strategy (D-13).

Ported from `jk2bt-main/strategies/50 昨日炸板股策略.txt` (WiseFurther).
Fourth member of the ``limit_up_ecology`` family. **Distinct from
``broken_board_reversal.py``**: that strategy requires the name to have
actually *closed* locked at limit-up on a prior day before losing the
lock (a multi-day, already-established board breaking). This strategy
only requires that yesterday's *intraday high* touched the limit-up
price and the close ended below it -- the board was touched and
rejected the same day, without ever closing locked. A name can satisfy
both strategies' conditions on the same signal date (e.g. a name that
closed locked yesterday-but-one, touched-and-failed yesterday, and is
not locked today) -- this project does not claim strict mutual
exclusivity between the two, only that they encode genuinely different
economic bets (multi-day break vs. same-day rejection) and are not
duplicate implementations of the same signal.

=== Formula (frozen) ===

Eligible on trade date t, using ``stock_daily`` + ``stk_limit`` shifted
to reference trade date ``t-1`` (yesterday's session, decided pre-open
on t, per the source):

    high_{t-1} >= up_limit_{t-1}                      (touched the board)
    close_{t-1} < up_limit_{t-1}                       (but did not hold it)
    open_{t-1} < close_{t-1}                            (closed green)
    (high_{t-1} - close_{t-1}) / (high_{t-1} - low_{t-1}) < 0.3
                                                          (not a long upper
                                                           shadow -- source
                                                           excludes heavy
                                                           late-day selling)

Market gate (substituted -- see below):

    close_index > ma5_index    AND    macd_hist not falling day-over-day

Score: ``-upper_shadow_ratio`` (cleanest close-near-high preferred), Top
3 (source's explicit position cap), equal weight, hold 3 days.

=== Substitution disclosed ===

The source's market gate requires >=2 of {SSE, SZSE, ChiNext-composite}
above their 5-day MA plus a non-falling SSE MACD histogram. This
project's data catalog has one broad-market index (``benchmark_csi1000``,
close + daily_return only), so the gate here is computed on that single
index: CSI1000 close above its 5-day MA, and a MACD histogram (12/26/9
EMA, standard formula, built from ``close`` only) not falling
day-over-day. This is a labeled proxy, not the multi-index breadth
check the source implements.

=== What is NOT modeled ===

The source's intraday buy trigger (price reclaims yesterday's high
before 10:00, via minute data) and its path-dependent exits are not
modeled -- this port uses the project-standard T+1 VWAP entry and a
fixed 3-day hold.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 3
DEFAULT_HOLD_DAYS = 3
UPPER_SHADOW_MAX = 0.3
INDEX_MA_WINDOW = 5
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9


def _macd_histogram(close: pd.Series) -> pd.Series:
    ema_fast = close.ewm(span=MACD_FAST, adjust=False).mean()
    ema_slow = close.ewm(span=MACD_SLOW, adjust=False).mean()
    dif = ema_fast - ema_slow
    dea = dif.ewm(span=MACD_SIGNAL, adjust=False).mean()
    return dif - dea


def build_board_reject_rebound(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the same-day board-touch-and-reject rebound signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    limits = data_provider.read("stk_limit", request)
    if limits.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.merge(
        limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
        on=["stock_code", "trade_date"], how="left",
    )

    benchmark = data_provider.read("benchmark_csi1000", request)
    if benchmark.empty:
        return pd.DataFrame(), pd.DataFrame()
    benchmark = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    idx_close = pd.to_numeric(benchmark["close"], errors="coerce")
    benchmark["idx_ma5"] = idx_close.rolling(INDEX_MA_WINDOW, min_periods=INDEX_MA_WINDOW).mean()
    benchmark["idx_macd_hist"] = _macd_histogram(idx_close)
    benchmark["idx_gate_ok"] = (idx_close > benchmark["idx_ma5"]) & (
        benchmark["idx_macd_hist"] >= benchmark["idx_macd_hist"].shift(1)
    )
    gate_dates = set(benchmark.loc[benchmark["idx_gate_ok"].fillna(False), "trade_date"])

    grp = panel.groupby("stock_code", group_keys=False)
    high_y = grp["high"].shift(1)
    low_y = grp["low"].shift(1)
    close_y = grp["close"].shift(1)
    open_y = grp["open"].shift(1)
    up_limit_y = grp["up_limit"].shift(1)

    touched_and_failed = (high_y >= up_limit_y) & (close_y < up_limit_y)
    closed_green = open_y < close_y
    upper_shadow_ratio = (high_y - close_y) / (high_y - low_y).replace(0.0, np.nan)
    shadow_ok = upper_shadow_ratio < UPPER_SHADOW_MAX

    panel["upper_shadow_ratio"] = upper_shadow_ratio
    panel["market_gate_ok"] = panel["trade_date"].isin(gate_dates)
    eligible_precap = touched_and_failed.fillna(False) & closed_green.fillna(False) & shadow_ok.fillna(False)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    eligible = eligible_precap.reindex(panel.index).fillna(False) & panel["market_gate_ok"]
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = -selected["upper_shadow_ratio"]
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
        ["stock_daily", "stk_limit", "benchmark_csi1000"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "board_reject_rebound_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:board_reject_rebound",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "limit_up_ecology"
    signals["alpha_tag"] = "board_reject_rebound"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "single_index_gate_proxy;intraday_reclaim_trigger_not_modeled;overlap_with_broken_board_reversal_not_excluded;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "board_reject_rebound_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
