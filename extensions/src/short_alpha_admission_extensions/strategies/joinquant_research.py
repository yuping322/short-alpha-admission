"""Three long-only JoinQuant candidates isolated from their incumbent sleeves."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .csi500_ind_pv_val import _score_csi500_day, _select_industry_neutral_targets
from .independent_research import _sessions
from .industry_signals import attach_industry, industry_reversal_factor
from .small_cap_universe import apply_universe_history, load_universe

PROFILE = "joinquant_daily_research_v1"
AH_PROFILE = "joinquant_ah_research_v1"
BREADTH_ID = "industry_net_high_reversal_v1"
TURNOVER_ID = "csi500_turnover_conditional_pv_val_v1"
AH_ID = "ah_relative_value_v1"
AH_DATASET = "ah_share_comparison"
KEY = ["stock_code", "trade_date"]
HOLD = 20


def _active_equity(prices: pd.DataFrame) -> pd.DataFrame:
    return prices.loc[prices["close"].gt(0) & prices["volume_shares"].gt(0)].copy()


def _st_filter(panel: pd.DataFrame, provider: MarketDataProvider, start: str, end: str | None) -> pd.DataFrame:
    if panel.empty:
        return panel
    flags = provider.read("st_flags_pit", DataRequest.build(start, end, sorted(panel.stock_code.unique())))
    panel = panel.merge(flags[KEY + ["is_st_pit"]], on=KEY, how="left", validate="one_to_one")
    if panel.is_st_pit.isna().any():
        raise ValueError("research candidates require complete point-in-time ST flags")
    return panel.loc[~panel.is_st_pit].copy()


def _signals(
    selected: pd.DataFrame, strategy_id: str, pool: str, data: list[str], provider: MarketDataProvider,
) -> pd.DataFrame:
    if selected.empty:
        return pd.DataFrame()
    selected = selected.copy()
    selected["rank_pct"] = selected.groupby("trade_date").score.rank(pct=True)
    selected["known_at"] = provider.known_at(data, selected.trade_date)
    selected["alpha_tag"] = strategy_id
    selected["beta_tag"] = pool
    return normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}), strategy_id, "v1", HOLD, "window",
        "local_contract_v1", strategy_id, entry_model="next_vwap",
    )


def _trailing_extremes(
    prices: pd.DataFrame, reference: pd.DataFrame, sessions: pd.DatetimeIndex,
) -> pd.DataFrame:
    close = prices.pivot(index="trade_date", columns="stock_code", values="close").reindex(sessions)
    prior = reference.pivot(index="trade_date", columns="stock_code", values="pre_close").reindex(sessions)
    # Exchange reference prices put the adjacent closes on the same corporate-action basis.
    log_returns = np.log(close.div(prior.where(prior.gt(0)))).where(lambda values: np.isfinite(values))
    path = log_returns.fillna(0).cumsum().where(log_returns.notna())
    window = path.shift(5).rolling(248, min_periods=230)
    high, low = window.max(), window.min()
    indicator = path.gt(high).astype(float).sub(path.lt(low).astype(float))
    indicator = indicator.where(path.notna() & high.notna() & low.notna())
    return indicator.rename_axis(index="trade_date", columns="stock_code").stack().rename("extreme").reset_index()


def _breadth_recovery(panel: pd.DataFrame, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    grouped = panel.groupby(["trade_date", "industry_l2"]).extreme.agg(["count", "mean"])
    broad = grouped["mean"].unstack().reindex(sessions)
    sizes = grouped["count"].unstack().reindex(sessions)
    broad = broad.where(sizes.ge(8))
    # The source uses the fear threshold, one band deeper than pessimism.
    threshold = pd.DataFrame(-0.40, index=sizes.index, columns=sizes.columns).where(sizes.lt(40), -0.30)
    fear = broad.le(threshold)
    recovered = fear.shift(1, fill_value=False) & broad.gt(threshold) & broad.shift(1).notna()
    active = recovered.rolling(HOLD, min_periods=1).max().eq(1) & broad.notna()
    return active.rename_axis(index="trade_date", columns="industry_l2").stack().rename("confirmed").reset_index()


def build_industry_net_high(
    root: Path, start: str, end: str | None, *, data_provider: MarketDataProvider, **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    pool = "csi1000"
    warm = str((pd.Timestamp(start) - pd.Timedelta(days=430)).date())
    codes, history = load_universe(data_provider, pool, warm, end)
    sessions = _sessions(data_provider, warm, end)
    request = DataRequest.build(warm, end, codes)
    prices = _active_equity(data_provider.read("stock_daily", request))
    limits = data_provider.read("stk_limit", request)
    extremes = _trailing_extremes(prices, limits, sessions)
    panel = apply_universe_history(prices, history)
    # The industry reversal lookback only needs the most recent 60 sessions.
    # Older prices provide each stock's extreme bounds before applying index membership.
    usable_start = pd.Timestamp(start) - pd.Timedelta(days=135)
    panel = panel.loc[panel.trade_date.ge(usable_start)].sort_values(KEY)
    panel = attach_industry(panel, data_provider, DataRequest.build(str(usable_start.date()), end, codes))
    reversal = industry_reversal_factor(panel, 60)
    eligible = panel.merge(reversal, on=["trade_date", "industry_l2"], validate="many_to_one")
    eligible = eligible.loc[eligible.trade_date.ge(pd.Timestamp(start)) & eligible.ind_reversal.notna()]
    eligible = _st_filter(eligible, data_provider, start, end)
    breadth_input = panel[KEY + ["industry_l2"]].merge(extremes, on=KEY, validate="one_to_one")
    recovery = _breadth_recovery(breadth_input, sessions)
    eligible = eligible.merge(recovery, on=["trade_date", "industry_l2"], how="left", validate="many_to_one")
    eligible["confirmed"] = eligible.confirmed.eq(True)
    # Prioritize recovered industries. Fill the remaining equity seats in reversal order.
    eligible["score"] = eligible.ind_reversal + eligible.confirmed.astype(float) * 2
    selected = eligible.sort_values(
        ["trade_date", "confirmed", "ind_reversal", "stock_code"], ascending=[True, False, False, True],
    ).groupby("trade_date").head(60).copy()
    selected["target_weight"] = 1 / selected.groupby("trade_date").stock_code.transform("size")
    signals = _signals(selected, BREADTH_ID, pool, ["stock_daily", "industry_pit", "stk_limit", "st_flags_pit"], data_provider)
    return signals, selected[KEY + ["industry_l2", "ind_reversal", "confirmed"]]


def _turnover_conditioned_momentum(
    panel: pd.DataFrame, member_rows: pd.DataFrame, sessions: pd.DatetimeIndex, *, plain: bool = False,
) -> pd.Series:
    turnover = panel.pivot(index="trade_date", columns="stock_code", values="turnover_rate_f_pct").reindex(sessions)
    change = turnover.diff()
    member = member_rows.assign(member=True).pivot(index="trade_date", columns="stock_code", values="member")
    mean = change.where(member.reindex_like(change).eq(True)).mean(axis=1)
    daily = panel.pivot(index="trade_date", columns="stock_code", values="daily_ret").reindex_like(change)
    signed = daily if plain else daily.where(change.le(mean, axis=0), -daily)
    signed = signed.where(change.notna() & mean.notna().to_numpy()[:, None])
    return signed.rolling(HOLD, min_periods=HOLD).sum().rename_axis(
        index="trade_date", columns="stock_code",
    ).stack().rename("conditional_momentum")


def build_turnover_conditional_pv_val(
    root: Path, start: str, end: str | None, *, data_provider: MarketDataProvider,
    plain_momentum_control: bool = False, **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    pool = "csi500"
    warm = str((pd.Timestamp(start) - pd.Timedelta(days=160)).date())
    sessions = _sessions(data_provider, warm, end)
    codes, history = load_universe(data_provider, pool, warm, end)
    request = DataRequest.build(warm, end, codes)
    prices = _active_equity(data_provider.read("stock_daily", request))
    basic = data_provider.read("daily_basic", request)
    limits = data_provider.read("stk_limit", request)
    panel = prices.merge(
        basic[KEY + ["pe_ttm", "pb", "turnover_rate_f_pct"]], on=KEY, how="left", validate="one_to_one",
    ).drop(columns="pre_close", errors="ignore").merge(
        limits[KEY + ["pre_close"]], on=KEY, how="left", validate="one_to_one",
    ).sort_values(KEY)
    panel["daily_ret"] = panel.close.div(panel.pre_close.where(panel.pre_close.gt(0))).sub(1)
    for window in (5, 20):
        panel[f"amt{window}_med"] = panel.groupby("stock_code").amount_cny.transform(
            lambda values: values.rolling(window).median(),
        )
    members = apply_universe_history(panel, history)
    conditional = _turnover_conditioned_momentum(panel, members[KEY], sessions, plain=plain_momentum_control)
    eligible = members.loc[members.trade_date.ge(pd.Timestamp(start))]
    eligible = attach_industry(eligible, data_provider, DataRequest.build(start, end, codes))
    eligible = _st_filter(eligible, data_provider, start, end)
    eligible = eligible.merge(
        conditional, on=KEY, how="left", validate="one_to_one",
    ).rename(columns={"industry_l2": "industry_tag", "conditional_momentum": "ret60_skip5"})
    held: set[str] = set()
    parts = []
    for position, (_, rows) in enumerate(eligible.groupby("trade_date", sort=True)):
        scored = _score_csi500_day(rows)
        targets = _select_industry_neutral_targets(scored, rows, held)
        if targets.empty:
            continue
        if position % HOLD == 0:
            held = set(targets.stock_code)
        parts.append(targets)
    if not parts:
        return pd.DataFrame(), eligible
    selected = pd.concat(parts, ignore_index=True)
    signals = _signals(
        selected, TURNOVER_ID, pool, ["stock_daily", "daily_basic", "industry_pit", "stk_limit", "st_flags_pit"],
        data_provider,
    )
    return signals, selected[KEY + ["industry_tag", "ret60_skip5"]].rename(columns={"ret60_skip5": "conditional_momentum"})


def build_ah_relative_value(
    root: Path, start: str, end: str | None, *, data_provider: MarketDataProvider, variant: str = "discount", **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root, kwargs
    if variant not in {"discount", "own_history", "equal_weight"}:
        raise ValueError(f"unknown A/H scoring variant: {variant}")
    warm = str((pd.Timestamp(start) - pd.Timedelta(days=210)).date())
    rows = data_provider.read(AH_DATASET, DataRequest.build(warm, end))
    if rows.empty:
        raise ValueError("A/H research requires historical A/H quotes with a validated same-currency price ratio")
    rows = rows.loc[rows.ah_ratio.gt(0) & rows.a_close.gt(0) & rows.h_close.gt(0)].sort_values(
        ["stock_code", "hk_code", "trade_date"],
    ).copy()
    rows["score"] = -np.log(rows.ah_ratio)
    if variant == "own_history":
        baseline = rows.groupby(["stock_code", "hk_code"]).score.transform(
            lambda values: values.shift().rolling(120, min_periods=60).median(),
        )
        rows["score"] = rows.score - baseline
    if variant == "equal_weight":
        rows["score"] = 0.0
    rows = rows.loc[rows.trade_date.ge(pd.Timestamp(start)) & rows.score.notna()]
    rows = _st_filter(rows, data_provider, start, end)
    selected = rows.sort_values(["trade_date", "score", "stock_code"], ascending=[True, False, True])
    if variant != "equal_weight":
        selected = selected.groupby("trade_date").head(20)
    selected = selected.copy()
    selected["target_weight"] = 1 / selected.groupby("trade_date").stock_code.transform("size")
    return _signals(selected, AH_ID, "ah_a_shares", [AH_DATASET, "st_flags_pit"], data_provider), rows


CANDIDATES = {
    BREADTH_ID: ("industry_reversal", build_industry_net_high),
    TURNOVER_ID: ("csi500_pv_value", build_turnover_conditional_pv_val),
    AH_ID: ("ah_relative_value", build_ah_relative_value),
}
