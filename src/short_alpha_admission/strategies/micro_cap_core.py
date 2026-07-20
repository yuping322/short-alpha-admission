"""Micro-cap core strategy — large-capacity representative of the size factor.

Digests ~60 JQ-community micro-cap variants (see
`AMMUNITION_SOURCING_PLAN_20260720.md` Tier-1 / factor-map notes) into a
single independent alpha source: cross-sectional market-cap ascending
rank. Community variants differ mostly in risk-control overlays
(quarter-end cash months, joint stop-loss, fundamental screens), not in
the underlying size factor itself -- so this project imports one large-
capacity representative rather than every variant.

=== Universe caveat ===

The current ``LocalTushareProvider.universe()`` only implements the
``csi1000`` pool (see ``market_data/local_tushare.py``). A true "all-A"
micro-cap universe (the JQ originals typically run unconstrained) is not
available yet; this is a data-engineering gap, not a strategy design
choice. This builder runs against CSI1000, the same domain as every
other strategy in this registry, and selects a **large** position count
(Top 75 of ~1000 names) to keep meaningful capacity headroom rather than
the 4-10 name concentration common in the JQ originals.

=== Filters (v1, daily-data only) ===

- ST (point-in-time, falls back to static flag if PIT coverage is empty)
- suspended (zero volume/amount on the day)
- limit-locked at close (unenterable next day)
- price > 50 CNY (retail-price ceiling used by several JQ originals)
- 20-day average amount < 20,000,000 CNY (liquidity floor)
- insufficient trading history in the read window (thin proxy for
  "listed < ~1 year"; see docstring on ``_has_min_history``)

National-nine-articles-style fundamental/audit screens are explicitly
**pending** -- they require a financial data pipeline this project does
not yet automate (see STRATEGY_ONBOARDING_PLAN_20260720.md Phase 3). This
v1 does not use any proxy data to fake that filter.

=== Overlay separation ===

JQ-original risk-control overlays (quarter-end cash months, joint
stop-loss) are intentionally **not** implemented here. They are registered
as research candidates in
``config/regime/micro_cap_overlay_candidates.yaml`` for the activation
gate to evaluate independently, so this strategy body stays a clean,
attributable size-factor exposure.

Selection: CSI1000, market-cap ascending, Top 75, equal weight, weekly
rebalance (first trading day of each ISO week), D5 rolling accounting.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from ..market_data import DataRequest
from ..market_data.provider import MarketDataProvider
from ..schema import normalise_signals


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 75
DEFAULT_HOLD_DAYS = 5
MAX_PRICE_CNY = 50.0
MIN_AMOUNT_20D_CNY = 20_000_000.0
AMOUNT_MA_WINDOW = 20
MIN_HISTORY_TRADING_DAYS = 240


def _has_min_history(panel: pd.DataFrame, min_days: int = MIN_HISTORY_TRADING_DAYS) -> pd.Series:
    """Proxy for a listing-age filter using only observed trading days in the read window.

    This undercounts true listing age when the read window itself is
    shorter than ``min_days`` worth of calendar time -- callers must
    extend the lookback window accordingly (see ``build_micro_cap_core``).
    """
    order = panel.groupby("stock_code").cumcount() + 1
    return order >= min_days


def _weekly_rebalance_mask(trade_dates: pd.Series) -> pd.Series:
    """True on the first trading day of each ISO calendar week."""
    dt = pd.to_datetime(trade_dates)
    iso = dt.dt.isocalendar()
    week_key = iso["year"].astype(str) + "-W" + iso["week"].astype(str)
    frame = pd.DataFrame({"trade_date": dt, "week_key": week_key})
    first_per_week = frame.groupby("week_key")["trade_date"].transform("min")
    return frame["trade_date"].eq(first_per_week)


def build_micro_cap_core(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the micro-cap core (size-factor) signal."""
    codes = data_provider.universe(pool, as_of=end or start)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(MIN_HISTORY_TRADING_DAYS * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    db = data_provider.read("daily_basic", request)
    if not db.empty:
        panel = panel.merge(
            db[["stock_code", "trade_date", "circ_mv_cny"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        panel["circ_mv_cny"] = np.nan

    limits = data_provider.read("stk_limit", request)
    if not limits.empty:
        panel = panel.merge(
            limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
            on=["stock_code", "trade_date"], how="left",
        )
    else:
        panel["up_limit"] = np.nan
        panel["down_limit"] = np.nan

    st_pit = data_provider.read("st_flags_pit", request)
    if not st_pit.empty:
        panel = panel.merge(
            st_pit[["stock_code", "trade_date", "is_st_pit"]],
            on=["stock_code", "trade_date"], how="left",
        )
    else:
        panel["is_st_pit"] = np.nan

    if panel["is_st_pit"].isna().all():
        static_st = data_provider.read("stock_basic", request)
        if not static_st.empty and "is_st_static" in static_st.columns:
            panel = panel.merge(
                static_st[["stock_code", "is_st_static"]], on="stock_code", how="left",
            )
            panel["is_st_pit"] = panel["is_st_static"].fillna(False)
        else:
            panel["is_st_pit"] = False
    else:
        panel["is_st_pit"] = panel["is_st_pit"].fillna(False)

    panel["amount_ma20"] = panel.groupby("stock_code", group_keys=False)["amount_cny"].transform(
        lambda x: x.rolling(AMOUNT_MA_WINDOW, min_periods=5).mean(),
    )
    panel["has_min_history"] = _has_min_history(panel)

    suspended = panel["volume_shares"].fillna(0).le(0) | panel["amount_cny"].fillna(0).le(0)
    limit_locked = panel["close"].sub(panel["up_limit"]).abs().lt(1e-6)
    too_expensive = panel["close"] > MAX_PRICE_CNY
    illiquid = panel["amount_ma20"].fillna(0) < MIN_AMOUNT_20D_CNY
    is_st = panel["is_st_pit"].astype(bool)
    thin_history = ~panel["has_min_history"].fillna(False)

    eligible = ~(suspended | limit_locked | too_expensive | illiquid | is_st | thin_history)
    panel = panel[eligible].copy()

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    rebalance_mask = _weekly_rebalance_mask(panel["trade_date"])
    panel = panel[rebalance_mask].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel["score"] = -pd.to_numeric(panel["circ_mv_cny"], errors="coerce")
    panel = panel.dropna(subset=["score"])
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
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "micro_cap_core_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", "local_tushare:micro_cap_core",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "micro_cap_size"
    signals["alpha_tag"] = "micro_cap_core"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "csi1000_domain_not_all_a;fundamental_screen_pending;listing_age_proxy_only;size_drawdown_regime_sensitive"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "micro_cap_core_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
