"""Unified fail-closed PIT filter funnel & rank-buffer selector for Track-C small/micro-cap strategies.

Centralizes all China A-share small/micro-cap tradability, national-nine-articles
profitability/revenue screens, and turnover-saving sticky rank hysteresis so
``micro_cap_core_v3`` and ``small_cap_pv_gdhs_v2`` share identical, strictly
causal eligibility rules.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .quality_factors import merge_quality_into_panel
from .tradable_universe import attach_pit_st_flags


DEFAULT_MAX_PRICE_CNY = 50.0
DEFAULT_MIN_AMOUNT_20D_CNY = 20_000_000.0
DEFAULT_MIN_LISTING_CALENDAR_DAYS = 250
DEFAULT_MIN_REVENUE_CNY = 200_000_000.0
DEFAULT_MAX_PE_TTM = 100.0


def chronic_loss_risk_mask(panel: pd.DataFrame) -> pd.Series:
    """Flag stocks with chronic-loss / delisting-style fundamental risk (True = risky/exclude).

    Panel-level chronic-loss proxy mask. See also ``st_risk_filter.chronic_loss_risk_mask``
    for PIT filing rules.

    A row is flagged risky when any available profitability check fails:
      - ``pe_ttm <= 0`` or missing (when ``pe_ttm`` column exists)
      - ``roe_waa <= 0`` or missing (when ``roe_waa`` column exists)
      - ``ocf_to_profit <= 0`` or missing (when ``ocf_to_profit`` column exists)
      - ``dt_eps <= 0`` (when ``dt_eps`` column exists and is finite)
    """
    risky = pd.Series(False, index=panel.index, dtype=bool)
    if "pe_ttm" in panel.columns:
        pe = pd.to_numeric(panel["pe_ttm"], errors="coerce")
        risky = risky | (~pe.gt(0.0))
    if "roe_waa" in panel.columns:
        roe = pd.to_numeric(panel["roe_waa"], errors="coerce")
        risky = risky | (~roe.gt(0.0))
    if "ocf_to_profit" in panel.columns:
        ocf = pd.to_numeric(panel["ocf_to_profit"], errors="coerce")
        risky = risky | (~ocf.gt(0.0))
    if "dt_eps" in panel.columns:
        dt_eps = pd.to_numeric(panel["dt_eps"], errors="coerce")
        risky = risky | (dt_eps.notna() & (~dt_eps.gt(0.0)))
    return risky


def _listing_age_ok(
    panel: pd.DataFrame,
    min_calendar_days: int = DEFAULT_MIN_LISTING_CALENDAR_DAYS,
) -> pd.Series:
    """PIT listing-age check using ``list_date`` when present, else observed bar count."""
    obs_bars = panel.groupby("stock_code").cumcount() + 1
    min_bars = max(1, int(round(min_calendar_days * 240.0 / 365.0)))
    by_obs = obs_bars >= min_bars
    if "list_date" not in panel.columns:
        return by_obs
    raw_list = panel["list_date"].astype(str).str.strip()
    list_dt = pd.to_datetime(raw_list, format="%Y%m%d", errors="coerce").fillna(
        pd.to_datetime(panel["list_date"], errors="coerce")
    )
    trade_dt = pd.to_datetime(panel["trade_date"], errors="coerce")
    by_list = (trade_dt - list_dt).dt.days >= int(min_calendar_days)
    return by_list.where(list_dt.notna(), by_obs).astype(bool)


def _not_delisted(panel: pd.DataFrame) -> pd.Series:
    if "delist_date" not in panel.columns:
        return pd.Series(True, index=panel.index, dtype=bool)
    raw = panel["delist_date"].astype(str).str.strip()
    delist_dt = pd.to_datetime(raw, format="%Y%m%d", errors="coerce").fillna(
        pd.to_datetime(panel["delist_date"], errors="coerce")
    )
    trade_dt = pd.to_datetime(panel["trade_date"], errors="coerce")
    return delist_dt.isna() | (trade_dt < delist_dt)


def apply_small_cap_funnel(
    panel: pd.DataFrame,
    *,
    data_provider: MarketDataProvider,
    start: str,
    end: str | None,
    require_fundamentals: bool = True,
    max_price_cny: float = DEFAULT_MAX_PRICE_CNY,
    min_amount_20d_cny: float = DEFAULT_MIN_AMOUNT_20D_CNY,
    min_listing_calendar_days: int = DEFAULT_MIN_LISTING_CALENDAR_DAYS,
    min_revenue_cny: float = DEFAULT_MIN_REVENUE_CNY,
    max_pe_ttm: float = DEFAULT_MAX_PE_TTM,
    exclude_limit_up: bool = True,
) -> pd.DataFrame:
    """Apply the unified fail-closed small/micro-cap PIT funnel to a daily stock panel.

    Expects ``panel`` to contain ``stock_code``, ``trade_date``, ``close``,
    ``amount_cny`` (and optionally ``volume_shares`` / ``volume``). Automatically
    enriches ``stock_basic``, ``st_flags_pit``, ``stk_limit``, ``daily_basic``,
    and ``fina_indicator`` when not already attached.
    """
    if panel.empty:
        return panel.copy()

    work = panel.copy()
    work["trade_date"] = pd.to_datetime(work["trade_date"], errors="coerce").astype("datetime64[ns]")
    work = work.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    codes = sorted(work["stock_code"].dropna().astype(str).unique())

    # 1. Board / share-class exclusions (STAR, BSE, B-shares)
    sc = work["stock_code"].fillna("").astype(str)
    board_ok = (
        ~sc.str.startswith("sh.68")
        & ~sc.str.startswith("bj.")
        & ~sc.str.startswith("sh.900")
        & ~sc.str.startswith("sz.200")
    )

    # 2. Listing age & delist date from stock_basic
    if "list_date" not in work.columns or "delist_date" not in work.columns:
        try:
            sb = data_provider.read("stock_basic", DataRequest.build(stock_codes=codes))
        except (KeyError, NotImplementedError):
            sb = pd.DataFrame()
        if sb is not None and not sb.empty and "stock_code" in sb.columns:
            cols = [c for c in ("stock_code", "list_date", "delist_date") if (c in sb.columns and c not in work.columns) or c == "stock_code"]
            if len(cols) > 1:
                work = work.merge(sb[cols].drop_duplicates("stock_code", keep="last"), on="stock_code", how="left")

    listing_ok = _listing_age_ok(work, min_listing_calendar_days)
    delist_ok = _not_delisted(work)

    # 3. PIT ST exclusion
    if "is_st_pit" not in work.columns:
        work = attach_pit_st_flags(work, data_provider, DataRequest.build(start=start, end=end, stock_codes=codes))
    st_ok = ~work["is_st_pit"].fillna(True).astype(bool)

    # 4. Liquidity, price ceiling, and suspension
    close = pd.to_numeric(work["close"], errors="coerce")
    amt = pd.to_numeric(work["amount_cny"], errors="coerce")
    if "amount_ma20" not in work.columns:
        work["amount_ma20"] = (
            amt.groupby(work["stock_code"], group_keys=False)
            .transform(lambda s: s.rolling(20, min_periods=10).mean())
        )
    vol_col = "volume_shares" if "volume_shares" in work.columns else ("volume" if "volume" in work.columns else None)
    not_suspended = (
        pd.to_numeric(work[vol_col], errors="coerce").gt(0.0) & amt.gt(0.0)
        if vol_col is not None else amt.gt(0.0)
    )
    price_ok = close.gt(0.0) & close.le(float(max_price_cny))
    liq_ok = work["amount_ma20"].ge(float(min_amount_20d_cny))

    # 5. Limit-up / limit-down exclusion for new entries
    if "up_limit" not in work.columns or "down_limit" not in work.columns:
        try:
            lim = data_provider.read("stk_limit", DataRequest.build(start=start, end=end, stock_codes=codes))
        except (KeyError, NotImplementedError):
            lim = pd.DataFrame()
        if lim is not None and not lim.empty:
            lim = lim.copy()
            lim["trade_date"] = pd.to_datetime(lim["trade_date"], errors="coerce").astype("datetime64[ns]")
            keep_lim = [c for c in ("stock_code", "trade_date", "up_limit", "down_limit") if c in lim.columns]
            lim = lim[keep_lim].drop_duplicates(["stock_code", "trade_date"], keep="last")
            drop_overlap = [c for c in ("up_limit", "down_limit") if c in work.columns and c in lim.columns]
            if drop_overlap:
                work = work.drop(columns=drop_overlap)
            work = work.merge(lim, on=["stock_code", "trade_date"], how="left")

    limit_ok = pd.Series(True, index=work.index, dtype=bool)
    if exclude_limit_up and "up_limit" in work.columns:
        up_lim = pd.to_numeric(work["up_limit"], errors="coerce")
        limit_ok = limit_ok & ~(up_lim.notna() & (close >= up_lim * 0.995))
    if "down_limit" in work.columns:
        dn_lim = pd.to_numeric(work["down_limit"], errors="coerce")
        limit_ok = limit_ok & ~(dn_lim.notna() & (close <= dn_lim * 1.005))

    mask = board_ok & listing_ok & delist_ok & st_ok & not_suspended & price_ok & liq_ok & limit_ok

    # 6. National-nine-articles fundamental & revenue screen (fail-closed)
    if require_fundamentals:
        need_basic = [c for c in ("pe_ttm", "ps_ttm", "total_mv_cny", "circ_mv_cny") if c not in work.columns]
        if need_basic:
            basic = data_provider.read("daily_basic", DataRequest.build(start=start, end=end, stock_codes=codes))
            if basic is None or basic.empty:
                raise ValueError("daily_basic is required for small_cap_funnel fundamental screen")
            basic = basic.copy()
            basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce").astype("datetime64[ns]")
            avail = [c for c in need_basic if c in basic.columns]
            if avail:
                basic = basic[["stock_code", "trade_date", *avail]].drop_duplicates(
                    ["stock_code", "trade_date"], keep="last"
                )
                work = work.merge(basic, on=["stock_code", "trade_date"], how="left")

        if "roe_waa" not in work.columns or "ocf_to_profit" not in work.columns:
            fina_start = (pd.Timestamp(start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
            work = merge_quality_into_panel(
                work,
                data_provider,
                DataRequest.build(start=fina_start, end=end, stock_codes=codes),
                required_columns=("roe_waa", "ocf_to_profit"),
            )

        pe_ttm = pd.to_numeric(work.get("pe_ttm"), errors="coerce")
        pe_ok = pe_ttm.gt(0.0) & pe_ttm.lt(float(max_pe_ttm))
        not_chronic_loss = ~chronic_loss_risk_mask(work)

        # Revenue proxy: total_mv_cny / ps_ttm > min_revenue_cny (when both are available)
        rev_ok = pd.Series(True, index=work.index, dtype=bool)
        if "total_mv_cny" in work.columns and "ps_ttm" in work.columns:
            tmv = pd.to_numeric(work["total_mv_cny"], errors="coerce")
            ps = pd.to_numeric(work["ps_ttm"], errors="coerce")
            has_rev_inputs = tmv.gt(0.0) & ps.gt(0.0)
            implied_rev = tmv / ps.replace(0.0, np.nan)
            rev_ok = (~has_rev_inputs) | implied_rev.gt(float(min_revenue_cny))

        mask = mask & pe_ok.fillna(False) & not_chronic_loss & rev_ok.fillna(False)

    return work.loc[mask].copy().reset_index(drop=True)


def apply_rank_buffer(
    scores_df: pd.DataFrame,
    *,
    buy_n: int = 40,
    hold_n: int = 60,
    date_col: str = "trade_date",
    code_col: str = "stock_code",
    score_col: str = "score",
    ascending: bool = False,
    reset_dates: set[pd.Timestamp] | None = None,
) -> pd.DataFrame:
    """Apply sticky rank-buffer hysteresis across rebalance dates.

    On each rebalance date (sorted chronologically):
      1. Rank all eligible stocks by ``score_col`` (descending by default;
         tie-broken deterministically by ``stock_code`` ascending).
      2. Keep currently held stocks whose current rank is ``<= hold_n``
         (up to ``buy_n`` seats, keeping best-ranked incumbents first).
      3. Fill any remaining seats up to ``buy_n`` from top-ranked non-held stocks.
    """
    if scores_df.empty:
        return scores_df.copy()
    if buy_n <= 0:
        raise ValueError("buy_n must be positive")
    if hold_n < buy_n:
        raise ValueError("hold_n must be >= buy_n")

    held: set[str] = set()
    selected_parts: list[pd.DataFrame] = []

    reset_set = {pd.Timestamp(d) for d in reset_dates} if reset_dates else set()
    for day, grp in scores_df.groupby(date_col, sort=True):
        if reset_set and pd.Timestamp(day) in reset_set:
            held = set()
        ranked = grp.sort_values(
            [score_col, code_col], ascending=[ascending, True]
        ).reset_index(drop=True)
        ranked["rank"] = np.arange(1, len(ranked) + 1, dtype=int)

        incumbents = ranked.loc[
            ranked[code_col].astype(str).isin(held) & ranked["rank"].le(int(hold_n))
        ].head(int(buy_n))
        kept_codes = set(incumbents[code_col].astype(str))
        remaining = int(buy_n) - len(kept_codes)

        if remaining > 0:
            new_entries = ranked.loc[~ranked[code_col].astype(str).isin(kept_codes)].head(remaining)
            chosen = pd.concat([incumbents, new_entries], ignore_index=True)
        else:
            chosen = incumbents.copy()

        chosen = chosen.sort_values(["rank", code_col], ascending=[True, True]).reset_index(drop=True)
        chosen["is_incumbent_hold"] = chosen[code_col].astype(str).isin(held)
        held = set(chosen[code_col].astype(str))
        selected_parts.append(chosen)

    if not selected_parts:
        return scores_df.iloc[0:0].copy()
    return pd.concat(selected_parts, ignore_index=True)
