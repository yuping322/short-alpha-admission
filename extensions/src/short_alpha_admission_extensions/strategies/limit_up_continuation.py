"""Limit-up-board continuation strategy.

Representative of the "涨停生态延续" half of the P0 candidate family
flagged in `NEXT_STAGE_BLUEPRINT.md` §2.2. The sibling strategy
`broken_board_reversal.py` implements the opposite bet (post-break
rebound); the two share `limit_up_ecology.py`'s streak arithmetic but
select disjoint, economically opposite universes.

=== Formula (frozen) ===

Using only ``stock_daily`` + ``stk_limit``:

    board_height_incl_today_t = 0                              if not locked at close on day t
                                board_height_as_of_yesterday_t + 1  if locked at close on day t

Eligible universe on day t: **currently locked** at limit-up
(``board_height_incl_today_t >= 1``) AND ``board_height_incl_today_t
<= 2``. This is a genuine continuation bet -- you can only "continue"
a board you are actually still on. The `RESEARCH_EVIDENCE_MEMO_20260718.md`
LHB findings show tradeability degrades sharply at higher board
heights (tradeability=C tier), so this project does not bet on
extended streaks (>=3) without further evidence.

Score is the board height itself (2 preferred over 1 -- a name that
has *proven* one day of follow-through is scored higher than a fresh
single-day board), equal weight, hold 3 days.

=== What is NOT claimed ===

- Entry is next-day T+1 VWAP into a name that closed locked at
  limit-up. Whether that VWAP is realistically achievable (the stock
  may gap up further, or open locked again with no fill at all) is
  unverified without auction/intraday data -- this project's existing
  LHB fill-rate findings (~89% average fill on can_enter=True names,
  but negative net PnL) are the closest available evidence and this
  strategy inherits the same caveat.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .limit_up_ecology import consecutive_limit_up_including_today, is_limit_locked


STRATEGY_VERSION = "v1"

DEFAULT_HOLD_DAYS = 3
MIN_STREAK = 1
MAX_STREAK = 2


def build_limit_up_continuation(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the limit-up-board continuation signal."""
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

    panel["board_height"] = consecutive_limit_up_including_today(panel)
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    locked_today = is_limit_locked(panel)
    eligible = locked_today & panel["board_height"].between(MIN_STREAK, MAX_STREAK)
    selected = panel[eligible].copy()
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["score"] = selected["board_height"].astype(float)
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "stk_limit"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "limit_up_continuation_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:limit_up_continuation",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "limit_up_ecology"
    signals["alpha_tag"] = "limit_up_continuation"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = "no_auction_or_minute_data;fill_quality_unverified;entering_a_locked_limit_name;no_trial_census"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "limit_up_continuation_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
