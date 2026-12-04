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
