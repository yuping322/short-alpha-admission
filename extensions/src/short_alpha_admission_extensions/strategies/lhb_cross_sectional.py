"""LHB cross-sectional smart-money strategy.

Distinct from the existing `lhb_overlay` / `lhb_*` family in this
registry, which all follow a single-day event-entry semantics (appear
on the board -> D1/D3 hold) and are already `PAUSE_CANDIDATE` per
`RESEARCH_EVIDENCE_MEMO_20260718.md` (unified-cost annual -58.9%,
negative even at 0bp). This strategy instead builds a rolling
cross-sectional score from accumulated net institutional buying --
closer to the "P3: DT Alpha cross-section, IC=0.13, IR=10.5" signal
noted in analysis_v2's research findings than to event-following.

=== Formula (frozen) ===

    daily_net_buy_t   = sum(net_buy_cny) across all lhb_detail_summary
                        events for a stock on day t (a stock can have
                        multiple board appearances/reasons same day)
    rolling_net_buy_t = sum(daily_net_buy) over the trailing 10 trading
                        days (T-1 and earlier only)
    eligible universe: stocks with at least one LHB event in the
                       trailing window (sparse by construction --
                       consistent with the ~173/893-day data density
                       noted in the research findings)
    score             = cross-sectional z-score of rolling_net_buy_t
                        among the eligible (sparse) universe only --
                        NOT among the full CSI1000 pool, since a zero
                        for a no-event stock is not economically
                        comparable to a zero for a stock with balanced
                        buy/sell events

Selection: Top 20 (or fewer if the eligible universe is smaller) by
score, equal weight, hold 5 days.

=== What is NOT claimed ===

- ``lhb_detail_summary``'s ``known_at_policy`` is ``T_AFTER_CLOSE_POLICY``
  with ``pit_quality: WARN`` in this project's data contract -- the
  same real-publication-timestamp uncertainty documented for every
  other LHB-derived strategy applies here.
- This is a new assembly, not a migration of a single external
  strategy; no independent backtest exists prior to this project's
  admission run.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 20
DEFAULT_HOLD_DAYS = 5
ROLLING_WINDOW = 10


def build_lhb_cross_sectional(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the LHB cross-sectional smart-money signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    events = data_provider.read("lhb_detail_summary", request)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()
    events = apply_universe_history(events, universe_history)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()

    daily = events.groupby(["stock_code", "trade_date"], as_index=False).agg(
        daily_net_buy=("net_buy_cny", "sum"),
    )
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])

    # Build a full stock x *exchange-trading-day* grid so the rolling window
    # sees zeros on quiet days.  Event dates alone made the strategy disappear
    # whenever the vendor did not report a new LHB row, even though its
    # trailing ten-session score should still be observable.
    end_date = pd.Timestamp(end) if end else daily["trade_date"].max()
    calendar = data_provider.read("trade_calendar", DataRequest.build(start=lookback_start, end=str(end_date.date())))
    required_calendar = {"trade_date", "is_open"}
    missing_calendar = sorted(required_calendar.difference(calendar.columns))
    if calendar.empty or missing_calendar:
        raise ValueError(
            "lhb_cross_sectional requires a non-empty trade_calendar with "
            f"columns {sorted(required_calendar)}; missing={missing_calendar}"
        )
    calendar_dates = pd.to_datetime(calendar.get("trade_date"), errors="coerce")
    open_mask = pd.to_numeric(calendar.get("is_open"), errors="coerce").eq(1)
    all_dates = sorted(calendar_dates.loc[open_mask].dropna().unique())
    if not all_dates:
        raise RuntimeError("LHB cross-sectional strategy requires an exchange trade calendar")
    all_stocks = sorted(daily["stock_code"].unique())
    grid = pd.MultiIndex.from_product([all_stocks, all_dates], names=["stock_code", "trade_date"]).to_frame(index=False)
    panel = grid.merge(daily, on=["stock_code", "trade_date"], how="left")
    panel["daily_net_buy"] = panel["daily_net_buy"].fillna(0.0)
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    # Rolling window uses t-1 and earlier only -- shift(1) before the
    # rolling sum so today's own event never leaks into today's score.
    panel["rolling_net_buy"] = panel.groupby("stock_code", group_keys=False)["daily_net_buy"].transform(
        lambda x: x.shift(1).rolling(ROLLING_WINDOW, min_periods=1).sum(),
    )
    panel["had_recent_event"] = panel.groupby("stock_code", group_keys=False)["daily_net_buy"].transform(
        lambda x: x.shift(1).rolling(ROLLING_WINDOW, min_periods=1).apply(lambda y: (y != 0).any(), raw=True),
    ).fillna(0.0).astype(bool)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    eligible = panel[panel["had_recent_event"]].copy()
    if eligible.empty:
        return pd.DataFrame(), pd.DataFrame()

    eligible["score"] = eligible.groupby("trade_date", group_keys=False)["rolling_net_buy"].transform(
        lambda x: (x - x.mean()) / (x.std(ddof=0) + 1e-10) if len(x) > 1 else 0.0,
    )

    selected = (
        eligible.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["lhb_detail_summary"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "lhb_cross_sectional_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:lhb_cross_sectional",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "lhb_smart_money_cross_sectional"
    signals["alpha_tag"] = "lhb_cross_sectional"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "sparse_signal_days;lhb_pit_timestamp_uncertain;vendor_data_pit_quality_warn;no_trial_census"

    daily_summary = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily_summary["strategy_id"] = "lhb_cross_sectional_v1"
    daily_summary["strategy_version"] = STRATEGY_VERSION
    daily_summary["source_quality"] = "research_derived"
    return signals, daily_summary
