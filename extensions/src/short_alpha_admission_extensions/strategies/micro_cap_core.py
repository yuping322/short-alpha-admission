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
  "listed < ~1 year"; see docstring on ``_has_min_listing_history``)

=== v2: fundamental screen (``build_micro_cap_core_v2``) ===

v1 explicitly left the national-nine-articles-style fundamental/audit
screen pending. v2 adds one using this project's existing
``fina_indicator`` contract (via ``quality_factors.merge_quality_into_panel``,
the same PIT-safe quarterly-to-daily merge already used by
``gdhs_quality_fusion.py`` and ``c7_regime_adaptive.py``):

    require roe_waa > 0        (profitable, proxy for the national-nine-
                                 articles profitability requirement)
    require ocf_to_profit > 0  (cash-backed earnings, not accounting-only)

A stock with missing fundamental data for the screen is **excluded**,
not silently passed through -- v2 is fail-closed on data availability,
matching this project's general convention (see ``block_st`` etc. in
execution config) rather than treating "unknown" as "eligible". True
audit-opinion and dividend-history checks are still not available from
this project's data contract and remain out of scope even in v2.

=== Overlay separation ===

JQ-original risk-control overlays (quarter-end cash months, joint
stop-loss) are intentionally **not** implemented here. They are registered
as research candidates in
``resources/config/regime/micro_cap_overlay_candidates.yaml`` for the activation
gate to evaluate independently, so this strategy body stays a clean,
attributable size-factor exposure.

Selection: CSI1000, market-cap ascending, Top 75, equal weight, weekly
rebalance (first trading day of each ISO week), D5 rolling accounting.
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
from .strategy_utils import weekly_rebalance_mask
from .tradable_universe import attach_pit_st_flags


STRATEGY_VERSION = "v1"
STRATEGY_VERSION_V2 = "v2"

DEFAULT_TOP_N = 75
DEFAULT_HOLD_DAYS = 5
MAX_PRICE_CNY = 50.0
MIN_AMOUNT_20D_CNY = 20_000_000.0
AMOUNT_MA_WINDOW = 20
MIN_HISTORY_TRADING_DAYS = 240
MIN_ROE_WAA = 0.0
MIN_OCF_TO_PROFIT = 0.0


def _has_min_listing_history(panel: pd.DataFrame, min_days: int = MIN_HISTORY_TRADING_DAYS) -> pd.Series:
    """PIT listing-age filter preferring ``stock_basic.list_date`` over window length.

    When ``list_date`` is present and valid, checks whether the stock has been
    listed for at least ``round(min_days * 365 / 240)`` calendar days as of
    ``trade_date`` (strictly PIT: listing date is known on IPO day). Falls back
    to observed trading-day count in the read window when ``list_date`` is
    unavailable (e.g. minimal unit-test fixtures).
    """
    order = panel.groupby("stock_code").cumcount() + 1
    by_obs = order >= min_days
    if "list_date" not in panel.columns or "trade_date" not in panel.columns:
        return by_obs
    raw_list = panel["list_date"].astype(str).str.strip()
    list_dt = pd.to_datetime(raw_list, format="%Y%m%d", errors="coerce")
    fallback_dt = pd.to_datetime(panel["list_date"], errors="coerce")
    list_dt = list_dt.fillna(fallback_dt)
    trade_dt = pd.to_datetime(panel["trade_date"], errors="coerce")
    min_calendar_days = int(round(min_days * 365.0 / 240.0))
    by_list = (trade_dt - list_dt).dt.days >= min_calendar_days
    return by_list.where(list_dt.notna(), by_obs).astype(bool)


def build_micro_cap_core(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    apply_fundamental_screen: bool = False,
    strategy_id: str = "micro_cap_core_v1",
    strategy_version: str = STRATEGY_VERSION,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the micro-cap core (size-factor) signal.

    Parameters
    ----------
    apply_fundamental_screen : bool
        If True, additionally requires roe_waa > 0 and ocf_to_profit > 0
        (v2 behaviour, see module docstring). Missing fundamental data
        excludes a stock rather than passing it through.
    strategy_id, strategy_version : str
        Overridden by ``build_micro_cap_core_v2`` so the two variants
        register distinct signal identities from this one implementation.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(MIN_HISTORY_TRADING_DAYS * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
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
    panel["amount_ma20"] = panel.groupby("stock_code", group_keys=False)["amount_cny"].transform(
        lambda x: x.rolling(AMOUNT_MA_WINDOW, min_periods=5).mean(),
    )
    panel["has_min_history"] = _has_min_listing_history(panel)
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["circ_mv_cny"], dataset_id="daily_basic",
    )

    limits = data_provider.read("stk_limit", request)
    panel = merge_required_features(
        panel, limits, ["up_limit", "down_limit"], dataset_id="stk_limit",
    )
    panel = attach_pit_st_flags(panel, data_provider, request)

    # merge_quality_into_panel rebuilds the frame via a per-stock groupby +
    # concat(ignore_index=True), producing a fresh index. It must run
    # BEFORE any eligibility mask is computed, so every mask below is
    # derived from -- and stays aligned with -- the same panel/index that
    # is ultimately filtered, rather than risking a silent index mismatch
    # from combining pre- and post-merge boolean Series.
    if apply_fundamental_screen:
        panel = merge_quality_into_panel(
            panel,
            data_provider,
            request,
            required_columns=("roe_waa", "ocf_to_profit"),
        )

    suspended = panel["volume_shares"].fillna(0).le(0) | panel["amount_cny"].fillna(0).le(0)
    limit_locked = panel["close"].sub(panel["up_limit"]).abs().lt(1e-6)
    too_expensive = panel["close"] > MAX_PRICE_CNY
    illiquid = panel["amount_ma20"].fillna(0) < MIN_AMOUNT_20D_CNY
    is_st = panel["is_st_pit"].astype(bool)
    thin_history = ~panel["has_min_history"].fillna(False)

    eligible = ~(suspended | limit_locked | too_expensive | illiquid | is_st | thin_history)

    if apply_fundamental_screen:
        roe_ok = pd.to_numeric(panel["roe_waa"], errors="coerce") > MIN_ROE_WAA
        ocf_ok = pd.to_numeric(panel["ocf_to_profit"], errors="coerce") > MIN_OCF_TO_PROFIT
        # Fail-closed: missing fundamental data excludes a stock rather
        # than passing it through -- roe_ok/ocf_ok are False (not True)
        # for NaN comparisons, so this falls out of the comparison itself.
        eligible = eligible & roe_ok & ocf_ok

    panel = panel[eligible].copy()

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    rebalance_mask = weekly_rebalance_mask(panel["trade_date"])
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
        strategy_id, strategy_version, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", "local_tushare:micro_cap_core",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "micro_cap_size"
    signals["alpha_tag"] = "micro_cap_core"
    signals["capacity_tag"] = "large"
    defect_tags = ["csi1000_domain_not_all_a", "listing_age_proxy_only", "size_drawdown_regime_sensitive"]
    defect_tags.append("fundamental_screen_v2_roe_ocf_only" if apply_fundamental_screen else "fundamental_screen_pending")
    signals["defect_tags"] = ";".join(defect_tags)

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = strategy_version
    daily["source_quality"] = "research_derived"
    return signals, daily


def build_micro_cap_core_v2(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Micro-cap core with the v2 fundamental screen (roe_waa>0, ocf_to_profit>0).

    Thin wrapper around ``build_micro_cap_core`` -- see its docstring and
    the module docstring's "v2: fundamental screen" section for the
    screen definition and its fail-closed-on-missing-data behaviour.
    """
    return build_micro_cap_core(
        root, start, end, pool, top_n,
        data_provider=data_provider,
        apply_fundamental_screen=True,
        strategy_id="micro_cap_core_v2",
        strategy_version=STRATEGY_VERSION_V2,
    )


STRATEGY_VERSION_V3 = "v3"
DEFAULT_V3_BUY_N = 40
DEFAULT_V3_HOLD_N = 60


def build_micro_cap_core_v3(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    buy_n: int = DEFAULT_V3_BUY_N,
    hold_n: int = DEFAULT_V3_HOLD_N,
    *,
    data_provider: MarketDataProvider,
    use_calendar_cash: bool = True,
    use_acute_breaker: bool = True,
    use_diffusion_scaler: bool = True,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Micro-cap core v3: unified fail-closed funnel + rank buffer (40/60) + 3-layer anti-stampede guards.

    Weekly rebalance (ISO week first session + idempotent Feb/May post-cash re-entry),
    D5 holding period, next_vwap entry, sparse-safe scaled equal weight.
    """
    del root, kwargs
    from .micro_cap_guards import combine_micro_cap_guards
    from .small_cap_funnel import apply_rank_buffer, apply_small_cap_funnel

    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(MIN_HISTORY_TRADING_DAYS * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    raw_panel = data_provider.read("stock_daily", request)
    if raw_panel is None or raw_panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    raw_panel = raw_panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    raw_panel["trade_date"] = pd.to_datetime(raw_panel["trade_date"], errors="coerce").astype("datetime64[ns]")

    basic = data_provider.read("daily_basic", request)
    if basic is None or basic.empty or "circ_mv_cny" not in basic.columns:
        raise ValueError("daily_basic.circ_mv_cny is required for micro_cap_core_v3")
    basic = basic.copy()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce").astype("datetime64[ns]")
    keep_b = [c for c in ("stock_code", "trade_date", "circ_mv_cny", "total_mv_cny", "pe_ttm", "ps_ttm") if c in basic.columns]
    raw_panel = raw_panel.merge(
        basic[keep_b].drop_duplicates(["stock_code", "trade_date"], keep="last"),
        on=["stock_code", "trade_date"],
        how="left",
    )
    raw_panel = apply_universe_history(raw_panel, universe_history)
    if raw_panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Compute guards on the full PIT universe before filtering so breadth & bottom-20 selloff are unbiased.
    guards = combine_micro_cap_guards(
        raw_panel,
        use_calendar_cash=use_calendar_cash,
        use_acute_breaker=use_acute_breaker,
        use_diffusion_scaler=use_diffusion_scaler,
    )

    eligible = apply_small_cap_funnel(
        raw_panel,
        data_provider=data_provider,
        start=lookback_start,
        end=end,
        require_fundamentals=True,
    )
    if eligible.empty:
        return pd.DataFrame(), guards.reset_index()

    # Weekly rebalance + idempotent post-cash-month first trading day re-entry
    # (enforce minimum DEFAULT_HOLD_DAYS session spacing after a post-cash re-entry
    # so mid-week Feb/May re-entries never double-overlap the next Monday tranche).
    all_dates = pd.Series(sorted(raw_panel["trade_date"].dropna().unique()))
    date_to_pos = {pd.Timestamp(d): i for i, d in enumerate(all_dates)}
    weekly_dates = set(all_dates.loc[weekly_rebalance_mask(all_dates)])
    reentry_dates = set(guards.index[guards["is_post_cash_reentry"]])
    raw_reb = sorted(weekly_dates | reentry_dates)
    rebalance_dates: set[pd.Timestamp] = set()
    last_reentry_pos: int | None = None
    for d in raw_reb:
        ts = pd.Timestamp(d)
        pos = date_to_pos.get(ts)
        if ts in reentry_dates:
            rebalance_dates.add(ts)
            last_reentry_pos = pos
        elif last_reentry_pos is not None and pos is not None and (pos - last_reentry_pos) < DEFAULT_HOLD_DAYS:
            continue
        else:
            rebalance_dates.add(ts)

    eval_start = pd.Timestamp(start)
    eligible = eligible.loc[
        eligible["trade_date"].ge(eval_start) & eligible["trade_date"].isin(rebalance_dates)
    ].copy()
    if eligible.empty:
        return pd.DataFrame(), guards.reset_index()

    eligible["exposure_scale"] = eligible["trade_date"].map(guards["exposure_scale"]).fillna(0.0).astype(float)
    eligible = eligible.loc[eligible["exposure_scale"].gt(0.0)].copy()
    if eligible.empty:
        return pd.DataFrame(), guards.reset_index()

    eligible["score"] = -pd.to_numeric(eligible["circ_mv_cny"], errors="coerce")
    eligible = eligible.dropna(subset=["score"]).copy()
    if eligible.empty:
        return pd.DataFrame(), guards.reset_index()

    # Reset rank-buffer incumbents whenever the strategy went 100% cash/halted between rebalances.
    zero_dates = set(guards.index[guards["exposure_scale"].le(0.0)])
    active_reb_dates = sorted(eligible["trade_date"].dropna().unique())
    reset_dates: set[pd.Timestamp] = set()
    prev_reb: pd.Timestamp | None = None
    for d in active_reb_dates:
        ts = pd.Timestamp(d)
        if ts in reentry_dates or (
            prev_reb is not None and any(prev_reb < z < ts for z in zero_dates)
        ):
            reset_dates.add(ts)
        prev_reb = ts
    selected = apply_rank_buffer(
        eligible, buy_n=int(buy_n), hold_n=int(hold_n), reset_dates=reset_dates,
    )
    if selected.empty:
        return pd.DataFrame(), guards.reset_index()

    day_counts = selected.groupby("trade_date")["stock_code"].transform("count").clip(lower=int(buy_n)).astype(float)
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = selected["exposure_scale"] / day_counts
    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "daily_basic", "fina_indicator"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "micro_cap_core_v3", STRATEGY_VERSION_V3, DEFAULT_HOLD_DAYS, "window",
        "local_contract_v1", "local_tushare:micro_cap_core_v3",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "micro_cap_size_guarded"
    signals["alpha_tag"] = "micro_cap_core_v3_rank_buffer"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "csi1000_domain_not_all_a;size_drawdown_regime_sensitive"

    daily = selected.groupby("trade_date", as_index=False).agg(
        n_names=("stock_code", "nunique"),
        exposure_scale=("exposure_scale", "first"),
    )
    daily["strategy_id"] = "micro_cap_core_v3"
    daily["strategy_version"] = STRATEGY_VERSION_V3
    daily["source_quality"] = "local_contract_v1"
    return signals, daily
