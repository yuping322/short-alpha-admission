"""Independent fund-disclosure, salience and open-flush research portfolios."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from ..research.fund_disclosures import FUND_DATASET, fund_changes, fund_disclosure_scores
from ..research.open_flush import open_flush_observations
from .factor_utils import merge_pit_roe
from .low_turnover_core import _select_with_industry_cap
from .rfscore7_pb10 import salience_str
from .small_cap_universe import apply_universe_history, load_universe

FUND_ID = "fund_disclosure_consensus_csi500_v1"
STR_ID = "standalone_salience_str_csi1000_v1"
FLUSH_ID = "idiosyncratic_open_flush_7d_v1"
VERSION = "v1"
KEY = ["stock_code", "trade_date"]

# Strategy ID, hold period, universe, seats, industry seats, role.
STRATEGIES = {
    "fund_disclosure": (FUND_ID, 20, "csi500", 30, 6, "Core"),
    "standalone_str": (STR_ID, 10, "csi1000", 30, 6, "Window"),
    "open_flush": (FLUSH_ID, 7, "all_a", 10, None, "Window"),
}


def _sessions(provider: MarketDataProvider, start: str, end: str | None) -> pd.DatetimeIndex:
    calendar = provider.read("trade_calendar", DataRequest.build(start, end))
    dates = calendar.loc[calendar.is_open.astype(int).eq(1), "trade_date"]
    sessions = pd.DatetimeIndex(pd.to_datetime(dates)).sort_values().unique()
    if len(sessions) < 60:
        raise ValueError("candidate replay needs at least 60 verified trading sessions including warmup")
    return sessions


def _price_reference(prices: pd.DataFrame, limits: pd.DataFrame) -> pd.Series:
    reference = prices.get("pre_close", pd.Series(float("nan"), index=prices.index))
    if "pre_close" in limits:
        from_limit = prices[KEY].merge(limits[KEY + ["pre_close"]], on=KEY, how="left", validate="one_to_one")
        reference = reference.fillna(from_limit.pre_close.set_axis(prices.index))
    return pd.to_numeric(reference, errors="coerce").where(lambda s: s.gt(0))


def market_salience(
    prices: pd.DataFrame, sessions: pd.DatetimeIndex,
) -> pd.DataFrame:
    """Calculate salience only across complete per-stock exchange-session windows."""
    close = prices.pivot(index="trade_date", columns="stock_code", values="close").reindex(sessions)
    reference = prices.pivot(index="trade_date", columns="stock_code", values="reference").reindex(sessions)
    # When the exchange reference is missing, use actual closes on consecutive sessions.
    returns = close.div(reference.fillna(close.shift()).where(lambda x: x.gt(0))).sub(1)
    factor = salience_str(returns).rename_axis(index="trade_date", columns="stock_code").stack().dropna()
    return factor.rename("str_value").reset_index().assign(score=lambda x: -x.str_value)


def build_research_candidate(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    kind: str,
    require_profitable: bool = True,
    max_single_weight: float = 0.05,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    sid, hold, pool, seats, industry_seats, role = STRATEGIES[kind]
    warm = str((pd.Timestamp(start) - pd.Timedelta(days=140)).date())
    sessions = _sessions(data_provider, warm, end)
    history = None
    codes = None
    if pool != "all_a":
        codes, history = load_universe(data_provider, pool, warm, end)
        history = history.assign(snapshot_date=pd.to_datetime(history.snapshot_date) + pd.Timedelta(days=1))
    request = DataRequest.build(warm, end, codes)
    prices = data_provider.read("stock_daily", request)
    if prices.empty:
        raise ValueError(f"{sid} requires daily stock bars")
    prices = prices.loc[prices.stock_code.str.startswith(("sh.60", "sh.688", "sz.00", "sz.30"))].copy()
    prices["trade_date"] = pd.to_datetime(prices.trade_date).astype("datetime64[ns]")
    prices = prices.loc[prices.volume_shares.gt(0) & prices.trade_date.isin(sessions)]
    limits = data_provider.read("stk_limit", request)
    reference = _price_reference(prices, limits)
    # Reject days where a vendor filled nearly every reference with today's close.
    substituted = reference.notna() & reference.eq(prices.close)
    substituted_share = substituted.groupby(prices.trade_date).transform("sum").div(
        reference.notna().groupby(prices.trade_date).transform("sum").clip(lower=1),
    )
    prices["reference"] = reference.where(substituted_share.lt(.80))
    if kind == "open_flush":
        merged = prices.drop(columns="pre_close", errors="ignore").rename(columns={"reference": "pre_close"})
        market = merged.merge(limits[KEY + ["up_limit", "down_limit"]], on=KEY, how="left", validate="one_to_one")
        share = market.pre_close.notna().groupby(market.trade_date).mean()
        covered = share.index[share.ge(.90)]
        if not covered.intersection(sessions[sessions >= pd.Timestamp(start)]).size:
            raise ValueError("open-flush research needs >=90% exchange reference-close coverage")
        observations = open_flush_observations(market, sessions)
        observations = observations.loc[observations.trade_date.isin(covered)]
    else:
        # Market-relative statistics and liquidity use their historical constituents.
        member_prices = apply_universe_history(prices, history)
        if kind == "fund_disclosure":
            fund = data_provider.read(FUND_DATASET, DataRequest.build(end=end, stock_codes=codes))
            if fund.empty:
                raise ValueError("fund consensus requires point-in-time active-fund position disclosures")
            observations = fund_disclosure_scores(fund_changes(fund), sessions)
        else:
            observations = market_salience(member_prices, sessions)
        amounts = prices.pivot(index="trade_date", columns="stock_code", values="amount_cny").reindex(sessions)
        liquid = amounts.shift().rolling(20, min_periods=15).median().ge(30_000_000)
        liquid = liquid.rename_axis(index="trade_date", columns="stock_code").stack().rename("liquid").reset_index()
        eligible = member_prices[KEY + ["close"]].merge(liquid, on=KEY, validate="one_to_one")
        eligible = eligible.loc[eligible.close.ge(3) & eligible.liquid]
        observations = observations.merge(eligible[KEY], on=KEY, validate="one_to_one")

    candidates = observations.loc[
        observations.trade_date.ge(pd.Timestamp(start)) & ~observations.stock_code.str.startswith("sh.688")
    ].copy()
    if candidates.empty:
        return pd.DataFrame(), observations
    stocks = sorted(candidates.stock_code.unique())
    st = data_provider.read("st_flags_pit", DataRequest.build(start, end, stocks))
    if st.empty:
        raise ValueError(f"{sid} needs PIT ST history for its candidate securities")
    candidates = candidates.merge(st[KEY + ["is_st_pit"]], on=KEY, validate="one_to_one")
    candidates = candidates.loc[candidates.is_st_pit.eq(False)].copy()
    if kind == "open_flush" and require_profitable and not candidates.empty:
        basic = data_provider.read("daily_basic", DataRequest.build(start, end, sorted(candidates.stock_code.unique())))
        if basic is None or basic.empty or "pe_ttm" not in basic.columns:
            raise ValueError(f"{sid} requires daily_basic.pe_ttm when require_profitable=True")
        basic = basic[KEY + ["pe_ttm"]].copy()
        basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce").astype("datetime64[ns]")
        basic["pe_ttm"] = pd.to_numeric(basic["pe_ttm"], errors="coerce")
        basic = basic.drop_duplicates(KEY, keep="last")
        candidates = candidates.merge(basic, on=KEY, how="left", validate="one_to_one")
        candidates = merge_pit_roe(candidates, data_provider, warm, end, strategy_id=sid)
        ep_ok = candidates["pe_ttm"].gt(0) & candidates["pe_ttm"].lt(300)
        roe_ok = candidates["roe_pit"].gt(0)
        candidates = candidates.loc[(ep_ok & roe_ok).fillna(False)].copy()
    if industry_seats is not None:
        industry = data_provider.read("industry_pit", DataRequest.build(start, end, stocks))
        candidates = candidates.merge(industry[KEY + ["industry_l2"]], on=KEY, validate="one_to_one")
        candidates = candidates.loc[candidates.industry_l2.notna()].rename(columns={"industry_l2": "industry_tag"})
    if candidates.empty:
        return pd.DataFrame(), observations
    candidates = candidates.sort_values(["trade_date", "score", "stock_code"], ascending=[True, False, True])
    if industry_seats is None:
        selected = candidates.groupby("trade_date", sort=False).head(seats).copy()
    else:
        selected = pd.concat([
            _select_with_industry_cap(group, top_n=seats, max_per_industry=industry_seats)
            for _, group in candidates.groupby("trade_date", sort=False)
        ]).copy()

    if kind != "open_flush":
        selected["target_weight"] = 1.0 / seats
    else:
        day_counts = selected.groupby("trade_date")["stock_code"].transform("count")
        denom = day_counts.clip(lower=seats).astype(float)
        selected["target_weight"] = (1.0 / denom).clip(upper=float(max_single_weight))
    selected["rank_pct"] = selected.groupby("trade_date").score.rank(pct=True)
    selected["score_raw"] = selected.score
    selected["alpha_tag"] = sid
    selected["beta_tag"] = pool
    known_deps = ["stock_daily", "st_flags_pit"]
    if kind == "open_flush" and require_profitable:
        known_deps.extend(["daily_basic", "fina_indicator"])
    selected["known_at"] = data_provider.known_at(known_deps, selected.trade_date)
    return normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}), sid, VERSION, hold, role.lower(),
        "local_contract_v1", sid, entry_model="next_open",
    ), observations.assign(strategy_id=sid, strategy_version=VERSION)
