"""Frozen six-sleeve research replay. Run with --help for input and output paths."""
from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

START = "20240301"
ANCHOR = "20240229"
WARMUP = "20230901"
POOLS = {"000300.SH": ("H00300.CSI", 300), "000905.SH": ("H00905.CSI", 500)}
SMALL = "H00852.CSI"
DIRECTIONS = ("dividend_fcf_lowvol", "earnings_quality", "sw1_pv_value")
RESIDUAL_MODES = {
    "sw1_residual_momentum_value": "residual_momentum",
    "sw1_residual_reversal_value": "residual_reversal",
}
SECTOR_SCORE_MODES = {"sw1_pv_value", "sw1_value_lowvol", "sw1_profitability_investment", *RESIDUAL_MODES}
REVIEW_SESSIONS = 20
MAX_HOLD_SESSIONS = 40
ONE_WAY_COST = 0.002  # Includes brokerage, tax and a slippage allowance
PARTICIPATION = 0.02
INITIAL_CASH = 10_000_000.0
EXCLUDED_FINANCIAL = {"801780.SI", "801790.SI"}
DAY = ["trade_date", "ts_code"]
# Stable instrument key for a 1:1 ticker change, confirmed by the issuer and SZSE.
CODE_CHANGE = ("300114.SZ", "302132.SZ", "20250217")

FIN_FIELDS = {
    "income_vip": ("total_revenue", "n_income", "n_income_attr_p"),
    "cashflow_vip": ("n_cashflow_act", "c_pay_acq_const_fiolta"),
    "balancesheet_vip": ("total_assets", "total_hldr_eqy_exc_min_int"),
}


def stable_code(code: str) -> str:
    old, current, _ = CODE_CHANGE
    return current if code == old else code

def load_sessions(
    root: Path, end: str, *, start: str = START, warmup: str = WARMUP,
    scopes: tuple[str, ...] = tuple(POOLS), calendar_file: str = "sse.parquet",
) -> tuple[list[str], pd.DataFrame]:
    calendar = pd.read_parquet(root / "trade_cal" / calendar_file)
    sessions = sorted(calendar.loc[calendar.cal_date.between(warmup, end), "cal_date"])
    if not any(day >= start for day in sessions):
        raise ValueError("Research window must include at least one trading day")
    benchmarks = load_benchmark_returns(root, scopes=scopes)
    needed = [day for day in sessions if day >= start]
    if benchmarks.reindex(needed).isna().any().any():
        raise ValueError("Full total-return benchmark coverage is required")
    return sessions, benchmarks.loc[needed]


def load_benchmark_returns(root: Path, *, scopes: tuple[str, ...] = tuple(POOLS)) -> pd.DataFrame:
    levels = {}
    for code in (*[POOLS[scope][0] for scope in scopes], SMALL):
        source = pd.concat(
            [pd.read_parquet(p, columns=["trade_date", "close"]) for p in sorted((root / "index_daily").glob(f"{code}*.parquet"))]
        ).drop_duplicates(["trade_date", "close"])
        levels[code] = source.set_index("trade_date", verify_integrity=True).close
    return pd.DataFrame(levels).sort_index().pct_change(fill_method=None)


def constituent_history(
    root: Path, events_path: Path, sessions: list[str], *, start: str = START,
    anchor: str = ANCHOR, scopes: tuple[str, ...] | None = None,
) -> pd.DataFrame:
    events = pd.read_csv(events_path, dtype=str)
    events = events.loc[events.effective_date.between(start, sessions[-1])]
    if not events.effective_date.isin(sessions).all() or not (
        events.announced_date < events.effective_date
    ).all():
        raise ValueError("Unexpected index event date")
    if not events.index_code.isin(POOLS).all():
        raise ValueError("Unexpected index")
    result = []
    for code in scopes or POOLS:
        _, size = POOLS[code]
        snapshots = pd.concat([
            pd.read_parquet(p) for p in sorted((root / "index_weight").glob(f"{code}*.parquet"))
        ])
        checks = {date: set(g.con_code.map(stable_code)) for date, g in snapshots.groupby("trade_date")}
        members = checks[anchor].copy()
        for day in (date for date in sessions if date >= start):
            for row in events.loc[(events.index_code == code) & (events.effective_date == day)].itertuples():
                removed = set(map(stable_code, row.removed.split()))
                added = set(map(stable_code, row.added.split()))
                if not removed <= members or added & members or len(removed) != len(added):
                    raise ValueError(f"Invalid {code} constituent transition on {day}")
                members = (members - removed) | added
            if len(members) != size or day in checks and members != checks[day]:
                raise ValueError(f"{code} fails membership reconciliation on {day}")
            result.extend((day, symbol, code) for symbol in sorted(members))
    out = pd.DataFrame(result, columns=[*DAY, "index_code"])
    if out.duplicated(DAY).any():
        raise ValueError("Index membership overlaps")
    return out


def daily_panel(root: Path, symbols: set[str], sessions: list[str]) -> pd.DataFrame:
    sources = {}
    old, current, effective = CODE_CHANGE
    for table in ("daily", "daily_basic", "stk_limit", "stock_st", "suspend_d"):
        shards = []
        for day in sessions:
            rows = pd.read_parquet(root / table / f"{day}.parquet")
            if len(rows) and not rows.trade_date.eq(day).all():
                raise ValueError(f"Invalid session in {table} {day}")
            if day < effective and current in symbols:
                # Some vendor files retroactively duplicate the current symbol.
                # Read the original quote, limit and status from its live ticker.
                rows = rows.loc[~rows.ts_code.eq(current)].copy()
                rows["ts_code"] = rows.ts_code.replace(old, current)
            shards.append(rows.loc[rows.ts_code.isin(symbols)])
        frame = pd.concat(shards, ignore_index=True).drop_duplicates()
        if table == "suspend_d":
            frame = frame.loc[frame.suspend_type.eq("S"), DAY].drop_duplicates()
        sources[table] = frame.set_index(DAY, verify_integrity=True)
    panel = sources["daily"].join(sources["daily_basic"], validate="one_to_one")
    panel = panel.join(sources["stk_limit"], validate="one_to_one")
    panel["st"] = panel.index.isin(sources["stock_st"].index)
    panel["suspended_today"] = panel.index.isin(sources["suspend_d"].index)
    panel = panel.reset_index().sort_values(["ts_code", "trade_date"])
    valid = panel[["up_limit", "down_limit", "close", "high", "low", "pre_close"]].notna().all(axis=1)
    valid &= panel.pre_close.gt(0) & panel.vol.gt(0) & ~panel.suspended_today
    flat = np.isclose(panel.high, panel.low, rtol=0, atol=0.0001)
    locked = flat & (panel.close.ge(panel.up_limit - 0.0001) | panel.close.le(panel.down_limit + 0.0001))
    panel["eligible"] = valid & ~panel.st & ~locked
    panel["can_buy"] = valid & ~locked & ~panel.st & panel.close.lt(panel.up_limit - 0.0001)
    panel["can_sell"] = valid & ~locked & panel.close.gt(panel.down_limit + 0.0001)
    open_valid = valid & panel.open.gt(0)
    panel["can_buy_open"] = open_valid & ~locked & ~panel.st & panel.open.lt(panel.up_limit - 0.0001)
    panel["can_sell_open"] = open_valid & ~locked & panel.open.gt(panel.down_limit + 0.0001)
    panel["overnight_factor"] = panel.open / panel.pre_close
    panel["intraday_factor"] = panel.close / panel.open.where(panel.open.gt(0))
    panel["price_factor"] = panel.close / panel.pre_close
    grouped = panel.groupby("ts_code", sort=False)
    panel["return_60_skip5"] = grouped.price_factor.transform(
        lambda x: np.expm1(np.log(x).shift(5).rolling(60).sum())
    )
    panel["vol_60"] = grouped.price_factor.transform(lambda x: (x - 1).rolling(60).std())
    panel["amount_20"] = grouped.amount.transform(lambda x: x.rolling(20).median()) * 1000
    panel["amount_5"] = grouped.amount.transform(lambda x: x.rolling(5).median()) * 1000
    panel["prev_amount_20"] = panel.groupby("ts_code", sort=False).amount_20.shift()
    panel["amount_ratio"] = panel.amount_5 / panel.amount_20
    return panel.set_index(DAY).sort_index()


def industry_intervals(root: Path, *, legacy: bool) -> pd.DataFrame:
    if not legacy:
        return pd.concat([
            pd.read_parquet(p, columns=["ts_code", "in_date", "out_date", "l1_code", "l1_name"])
            for p in sorted((root / "index_member_all").glob("*.parquet"))
        ]).drop_duplicates()
    classes = pd.read_parquet(root / "index_classify/SW2014_L1.parquet")
    history = pd.concat([
        pd.read_parquet(p, columns=["con_code", "index_code", "in_date", "out_date"])
        for p in sorted((root / "index_member").glob("*_SW2014_*.parquet"))
    ]).drop_duplicates()
    return history.merge(classes[["index_code", "industry_name"]], on="index_code", validate="many_to_one").rename(
        columns={"con_code": "ts_code", "index_code": "l1_code", "industry_name": "l1_name"}
    )


def add_industry(root: Path, panel: pd.DataFrame) -> pd.DataFrame:
    frame = panel.reset_index()
    historical = frame.trade_date.lt("20211213")
    assignments = []
    for legacy, part in frame[DAY].groupby(historical):
        intervals = industry_intervals(root, legacy=legacy)
        matches = part.merge(intervals, on="ts_code")
        active = matches.trade_date.ge(matches.in_date) & matches.trade_date.lt(
            matches.out_date.fillna("99999999")
        )
        matches = matches.loc[active, [*DAY, "l1_code", "l1_name"]].drop_duplicates()
        assignments.append(matches.loc[~matches.duplicated(DAY, keep=False)])
    return frame.merge(pd.concat(assignments), how="left", on=DAY, validate="one_to_one")


def financial_vintages(
    root: Path,
    symbols: set[str],
    fields_by_table: dict[str, tuple[str, ...]] | None = None,
) -> dict[str, pd.DataFrame]:
    result = {}
    for table, fields in (fields_by_table or FIN_FIELDS).items():
        raw = pd.concat([pd.read_parquet(p) for p in sorted((root / table).glob("*.parquet"))])
        raw = raw.loc[raw.ts_code.isin(symbols) & raw.report_type.eq("1")].copy()
        raw = raw.dropna(subset=["ann_date", "f_ann_date", "end_date"])
        raw["known_date"] = raw[["ann_date", "f_ann_date"]].max(axis=1)
        raw = raw.loc[raw.known_date.gt(raw.end_date), ["ts_code", "end_date", "known_date", *fields]]
        raw = raw.drop_duplicates()
        keys = ["ts_code", "end_date", "known_date"]
        # Conflicting values of one announcement date have unknown revision order.
        raw.loc[raw.duplicated(keys, keep=False), list(fields)] = np.nan
        result[table] = raw.drop_duplicates(keys).sort_values("known_date")
    return result


def fin_snapshot(vintages: dict[str, pd.DataFrame], day: str) -> pd.DataFrame:
    cut = {}
    for table, frame in vintages.items():
        visible = frame.loc[frame.known_date.lt(day)].drop_duplicates(["ts_code", "end_date"], keep="last")
        cut[table] = visible.set_index(["ts_code", "end_date"]).drop(columns="known_date")
    all_reports = pd.concat(cut.values(), axis=1).sort_index()
    all_reports.index = all_reports.index.set_levels(
        pd.PeriodIndex(pd.to_datetime(all_reports.index.levels[1], format="%Y%m%d"), freq="Q"),
        level=1,
    )
    out = []
    for symbol, reports in all_reports.groupby(level=0, sort=False):
        reports = reports.droplevel(0)
        recent = reports.index.max()
        if (pd.Timestamp(day) - recent.end_time).days > 180:
            continue
        block = reports.reindex(pd.period_range(recent - 9, recent, freq="Q"))

        def quarter_values(field: str) -> pd.Series:
            accumulated = block[field]
            return accumulated.diff().where(accumulated.index.quarter != 1, accumulated)

        def ttm(field: str, end: int) -> float:
            return quarter_values(field).iloc[10 + end - 4:10 + end].sum(min_count=4)

        cfo = ttm("n_cashflow_act", 0)
        ni = ttm("n_income", 0)
        assets = block.total_assets.iloc[[-1, -5]].mean(skipna=False)
        equity = block.total_hldr_eqy_exc_min_int
        avg_equity = equity.iloc[[-1, -5]].mean(skipna=False)
        prev_equity = equity.iloc[[-5, -9]].mean(skipna=False)
        rev = quarter_values("total_revenue")
        revenue_base, prev_revenue_base = rev.iloc[-5], rev.iloc[-6]
        acceleration = (
            rev.iloc[-1] / revenue_base - rev.iloc[-2] / prev_revenue_base
            if revenue_base > 0 and prev_revenue_base > 0 else np.nan
        )
        roe_change = (
            ttm("n_income_attr_p", 0) / avg_equity - ttm("n_income_attr_p", -4) / prev_equity
            if avg_equity > 0 and prev_equity > 0 else np.nan
        )
        out.append((
            symbol, cfo - ttm("c_pay_acq_const_fiolta", 0), roe_change, cfo / ni if ni > 0 else np.nan,
            acceleration, (cfo - ni) / assets if assets > 0 else np.nan,
        ))
    return pd.DataFrame(out, columns=[
        "ts_code", "fcf", "roe_change", "cash_conversion", "revenue_acceleration", "neg_accruals",
    ])


def profitability_snapshot(vintages: dict[str, pd.DataFrame], day: str) -> pd.DataFrame:
    """Use latest as-announced, consolidated earnings and asset values."""
    frames = {}
    for table, frame in vintages.items():
        cut = frame.loc[frame.known_date.lt(day)].drop_duplicates(["ts_code", "end_date"], keep="last").copy()
        cut["quarter"] = pd.PeriodIndex(pd.to_datetime(cut.end_date, format="%Y%m%d"), freq="Q")
        frames[table] = cut.set_index(["ts_code", "quarter"])
    asset = frames["balancesheet_vip"].total_assets
    earnings = frames["income_vip"].revenue - frames["income_vip"].oper_cost
    joint = asset.dropna().to_frame().join(earnings.dropna().rename("profit"), how="inner")
    freshest = joint.sort_index().groupby(level="ts_code").tail(1)
    rows = []
    for (symbol, quarter), current in freshest.iterrows():
        if (pd.Timestamp(day) - quarter.end_time).days > 180 or current.total_assets <= 0:
            continue
        prior_assets = asset.get((symbol, quarter - 4), np.nan)
        if not np.isfinite(prior_assets) or prior_assets <= 0:
            continue
        gross_profit = current.profit
        if quarter.quarter != 4:
            previous_q4 = quarter - quarter.quarter
            gross_profit += earnings.get((symbol, previous_q4), np.nan)
            gross_profit -= earnings.get((symbol, quarter - 4), np.nan)
        if np.isfinite(gross_profit):
            rows.append((symbol, gross_profit / current.total_assets, 1 - current.total_assets / prior_assets))
    return pd.DataFrame(rows, columns=["ts_code", "gross_profitability", "negative_asset_growth"])


def standardized(values: pd.Series) -> pd.Series:
    clipped = values.clip(values.quantile(0.02), values.quantile(0.98))
    scale = clipped.std(ddof=0)
    return (clipped - clipped.mean()) / scale if scale > 0 else clipped * 0


def score_candidates(pool: pd.DataFrame, mode: str) -> pd.DataFrame:
    data = pool.loc[pool.eligible.eq(True) & pool.amount_20.ge(20_000_000) & pool.l1_code.notna()].copy()
    if mode not in SECTOR_SCORE_MODES:
        data = data.loc[~data.l1_code.isin(EXCLUDED_FINANCIAL)].copy()
        if mode == "dividend_fcf_lowvol":
            data = data.loc[data.dv_ttm.gt(0) & data.fcf.gt(0) & data.total_mv.gt(0)].copy()
            data["fcf_yield"] = data.fcf / (10_000 * data.total_mv)
            data["low_vol"] = -data.vol_60
            factors = ["dv_ttm", "fcf_yield", "low_vol"]
        else:
            factors = ["roe_change", "cash_conversion", "revenue_acceleration", "neg_accruals"]
        data = data.dropna(subset=factors)
        data["score"] = data[factors].rank(pct=True).mean(axis=1)
    else:
        if mode == "sw1_profitability_investment":
            data = data.loc[~data.l1_code.isin(EXCLUDED_FINANCIAL)].copy()
            factors = ["gross_profitability", "negative_asset_growth"]
        else:
            data["earnings_yield"] = 1 / data.pe_ttm.where(data.pe_ttm.gt(0))
            data["book_yield"] = 1 / data.pb.where(data.pb.gt(0))
            factors = ["earnings_yield", "book_yield"]
            if mode == "sw1_pv_value":
                data["calm_volume"] = -np.log(data.amount_ratio.where(data.amount_ratio.gt(0)))
                factors = ["return_60_skip5", "calm_volume", *factors]
            elif mode in RESIDUAL_MODES:
                factors.append(RESIDUAL_MODES[mode])
            else:
                data["low_vol"] = -data.vol_60
                factors.append("low_vol")
        data = data.dropna(subset=factors)
        grouped = data.groupby("l1_code", observed=True)
        data = data.loc[grouped.ts_code.transform("size").ge(3)].copy()
        if data.empty:
            return data.assign(score=pd.Series(dtype=float))
        z = data.groupby("l1_code", observed=True)[factors].transform(standardized)
        if mode in RESIDUAL_MODES:
            valuation = z[["earnings_yield", "book_yield"]].mean(axis=1, skipna=False)
            data["score"] = (valuation + z[RESIDUAL_MODES[mode]]) / 2
        else:
            data["score"] = z.mean(axis=1, skipna=False)
    return data.dropna(subset=["score"]).sort_values(["score", "ts_code"], ascending=[False, True])


def targets_at_review(
    scored: pd.DataFrame, index_rows: pd.DataFrame, held: pd.Series, mode: str,
    *, sector_selection_share: float = .20,
) -> dict:
    def buffer(group: pd.DataFrame, count: int) -> list[str]:
        ranks = group.ts_code.to_list()
        keep = [symbol for symbol in ranks[:2 * count] if symbol in held.index][:count]
        kept = set(keep)
        return (keep + [symbol for symbol in ranks if symbol not in kept])[:count]

    if mode not in SECTOR_SCORE_MODES:
        count = int(np.ceil(0.10 * len(index_rows)))
        return dict.fromkeys(buffer(scored, count), 1 / count)
    counts = index_rows.l1_code.value_counts()
    result = {}
    for code, group in scored.groupby("l1_code", sort=True):
        sector_count = counts[code]
        count = int(np.ceil(sector_selection_share * sector_count))
        # Industry budget uses PIT equal-member index weights, capped at 15%.
        # Unrepresented or capped weight stays in cash.
        weight = min(sector_count / len(index_rows), 0.15) / count
        result.update(dict.fromkeys(buffer(group, count), weight))
    return result


@dataclass(frozen=True)
class PortfolioTarget:
    """An explicit index holding and realized gross-trading budget for a complete sleeve."""

    reference_etf: str | None
    equity_weight: float
    rolling_turnover_limit: float
    max_hold_sessions: int = MAX_HOLD_SESSIONS
    stagger_cohorts: bool = False

    def __post_init__(self) -> None:
        if not 0 < self.equity_weight <= 1 or self.rolling_turnover_limit <= 0:
            raise ValueError("Invalid target exposure or turnover budget")
        if self.reference_etf is not None and self.equity_weight == 1:
            raise ValueError("ETF requires a positive allocation")
        if self.max_hold_sessions < REVIEW_SESSIONS or self.max_hold_sessions % REVIEW_SESSIONS:
            raise ValueError("The holding limit must be a positive multiple of the review period")
        if self.stagger_cohorts and (
            self.max_hold_sessions != 2 * REVIEW_SESSIONS or self.reference_etf is not None
        ):
            raise ValueError("Staggered stock cohorts need a two-review holding period and no ETF target")


@dataclass(frozen=True)
class EventAllocations:
    by_signal_day: dict[str, dict[str, float]]
    max_industry_weight: float


def cap_event_buys(
    buy: pd.Series,
    retained: pd.Series,
    sectors: pd.Series,
    mark: float,
    equity_weight: float,
    industry_limit: float,
) -> pd.Series:
    """Fit positive event orders to live stock and sector headroom in score order."""
    current_sector = retained.groupby(sectors.reindex(retained.index)).sum().to_dict()
    remaining = max(0.0, equity_weight * mark - retained.sum())
    fits = buy.copy()
    for stock, requested in buy[buy.gt(0)].items():
        sector = sectors.get(stock)
        used = current_sector.get(sector, 0.0)
        headroom = max(0.0, industry_limit * mark - used)
        value = min(requested, remaining, headroom) if pd.notna(sector) else 0.0
        fits[stock] = value
        remaining -= value
        current_sector[sector] = used + value
    return fits


def replay(
    pool: pd.DataFrame, market: pd.DataFrame, sessions: list[str],
    mode: str, snapshots: dict[str, pd.DataFrame] | None, fee: float,
    portfolio: PortfolioTarget | None = None,
    *,
    entry_model: str = "next_close",
    review_offset: int = 0,
    event_allocations: EventAllocations | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if entry_model not in {"next_close", "next_open"}:
        raise ValueError(f"Unsupported research entry model: {entry_model}")
    if not 0 <= review_offset < REVIEW_SESSIONS:
        raise ValueError("Review offset must be within one review cycle")
    if event_allocations and (portfolio is None or portfolio.reference_etf or portfolio.stagger_cohorts):
        raise ValueError("Daily events need a standalone fixed holding budget")
    at_open = entry_model == "next_open"
    cash = INITIAL_CASH
    held = pd.Series(dtype=float)
    target = {}
    nav = cash
    trade_rows, daily_rows, position_rows = [], [], []
    pending_exits: set[str] = set()
    turnover_history: list[float] = []
    etf = portfolio.reference_etf if portfolio else None
    max_hold_sessions = portfolio.max_hold_sessions if portfolio else MAX_HOLD_SESSIONS
    stagger_cohorts = bool(portfolio and portfolio.stagger_cohorts)
    entries: dict[str, int] = {}
    for i, day in enumerate(sessions):
        review_day = i - review_offset
        session = market.loc[day]
        index_rows = pool.loc[[day]]
        members = set(index_rows.ts_code)
        prior = nav
        mark_factors = session.overnight_factor if at_open else session.price_factor
        factors = mark_factors.reindex(held.index).fillna(1)
        held = held * factors
        mark = cash + held.sum()

        pending_exits |= set(held.index) - members - {etf}
        pending_exits |= set(held.index).intersection(session.index[session.st])
        trade = pd.Series(dtype=float)
        if event_allocations is not None:
            pending_exits |= {symbol for symbol, entry in entries.items() if i - entry >= max_hold_sessions}
            orders = event_allocations.by_signal_day.get(sessions[i - 1], {}) if i else {}
            trade = pd.Series(
                {symbol: weight * mark for symbol, weight in orders.items() if symbol in members and symbol not in held.index},
                dtype=float,
            )
        elif review_day >= 0 and review_day % REVIEW_SESSIONS == 1:
            pending_exits |= {symbol for symbol, entry in entries.items() if symbol != etf and i - entry >= max_hold_sessions}
            desired = pd.Series(target, dtype=float) * mark
            if stagger_cohorts:
                # A new cohort has no intentional intersection with live security inventory.
                trade = desired.loc[~desired.index.isin(held.index)]
            else:
                pending_exits |= set(held.index) - target.keys()
                trade = desired.sub(held, fill_value=0)
            trade.loc[~trade.index.isin(members | {etf}) & trade.gt(0)] = 0
        if pending_exits:
            forced = held.reindex(sorted(pending_exits)).dropna()
            order_sort = False if event_allocations is not None else None
            trade = trade.reindex(trade.index.union(forced.index, sort=order_sort), fill_value=0)
            trade.loc[forced.index] = -forced
        trade = trade.loc[trade.abs().gt(0.001)]
        if not trade.empty:
            flags = session.reindex(trade.index)
            limit = flags.prev_amount_20.combine(flags.amount * 1000, np.minimum).fillna(0) * PARTICIPATION
            allowed_sell = flags.can_sell_open if at_open else flags.can_sell
            allowed_buy = flags.can_buy_open if at_open else flags.can_buy
            sell = (-trade).clip(lower=0).clip(upper=limit).where(allowed_sell.eq(True), 0)
            buy = trade.clip(lower=0).clip(upper=limit).where(allowed_buy.eq(True), 0)
            if portfolio:
                gross_budget = max(0.0, 2 * (portfolio.rolling_turnover_limit - sum(turnover_history[-251:]))) * mark
                # Expiry and risk exits take priority even when the budget is exhausted.
                mandatory = sell.where(sell.index.isin(pending_exits), 0.0)
                optional = sell - mandatory
                remaining = max(0.0, gross_budget - mandatory.sum())
                if optional.sum() > remaining:
                    optional *= remaining / optional.sum()
                sell = mandatory + optional
                remaining = max(0.0, gross_budget - sell.sum())
                if buy.sum() > remaining:
                    buy *= remaining / buy.sum()
            if event_allocations is not None:
                sectors = index_rows.set_index("ts_code").l1_code
                buy = cap_event_buys(
                    buy, held.sub(sell, fill_value=0), sectors, mark, portfolio.equity_weight,
                    event_allocations.max_industry_weight,
                )
            cash += float(sell.sum() * (1 - fee))
            buy *= min(1.0, cash / (buy.sum() * (1 + fee))) if buy.sum() else 1.0
            cash -= float(buy.sum() * (1 + fee))
            held = held.sub(sell, fill_value=0).add(buy, fill_value=0)
            held = held.loc[held.gt(0.001)]
            entries = {symbol: entries.get(symbol, i) for symbol in held.index}
            trade_rows.extend((day, symbol, buy[symbol], sell[symbol]) for symbol in trade.index)
            bought, sold = buy.sum(), sell.sum()
        else:
            bought = sold = 0
        turnover_history.append((bought + sold) / (2 * mark))
        pending_exits.intersection_update(held.index)
        if at_open:
            held = held * session.intraday_factor.reindex(held.index).fillna(1)
        nav = cash + held.sum()
        daily_rows.append((day, nav, nav / prior - 1, bought / mark, sold / mark, cash / nav, len(held)))

        attributes = index_rows.set_index("ts_code")[["l1_name", "total_mv"]].reindex(held.index)
        for symbol, row in attributes.iterrows():
            position_rows.append((day, symbol, held[symbol] / nav, row.l1_name, row.total_mv))
        if event_allocations is not None:
            count = len(event_allocations.by_signal_day.get(day, {}))
            daily_rows[-1] += (count, count)
        elif review_day >= 0 and review_day % REVIEW_SESSIONS == 0:
            score_input = (
                index_rows.merge(snapshots[day], on="ts_code", how="left", validate="one_to_one")
                if snapshots is not None else index_rows
            )
            scored = score_candidates(score_input, mode)
            expiring = {symbol for symbol, entry in entries.items() if i + 1 - entry >= max_hold_sessions}
            unavailable = (set(held.index) if stagger_cohorts else expiring) | pending_exits
            scored = scored.loc[~scored.ts_code.isin(unavailable)]
            target = targets_at_review(
                scored, index_rows, held, mode, sector_selection_share=.10 if stagger_cohorts else .20,
            )
            daily_rows[-1] += (len(scored), len(target))
            if portfolio:
                tranche_weight = portfolio.equity_weight / 2 if stagger_cohorts else portfolio.equity_weight
                target = {symbol: weight * tranche_weight for symbol, weight in target.items()}
                if etf:
                    target[etf] = 1 - portfolio.equity_weight
        else:
            daily_rows[-1] += (np.nan, np.nan)

    daily = pd.DataFrame(daily_rows, columns=[
        "trade_date", "nav", "net_return", "buy_turnover", "sell_turnover", "cash_weight",
        "positions", "scored_names", "target_names",
    ]).set_index("trade_date")
    trades = pd.DataFrame(trade_rows, columns=["trade_date", "ts_code", "bought", "sold"])
    positions = pd.DataFrame(position_rows, columns=["trade_date", "ts_code", "weight", "industry", "total_mv"])
    if portfolio:
        old, current, effective = CODE_CHANGE
        for frame in (trades, positions):
            frame["execution_ts_code"] = frame.ts_code.mask(
                frame.ts_code.eq(current) & frame.trade_date.lt(effective), old,
            )
    return daily, trades, positions


def cumulative(values: pd.Series) -> float:
    return (1 + values).prod() - 1


def drawdown(values: pd.Series) -> pd.Series:
    nav = (1 + values).cumprod()
    return nav / nav.cummax().clip(lower=1) - 1


def metrics(result: pd.DataFrame, benchmark: pd.DataFrame, own: str) -> dict:
    net = result.net_return
    scale = net.std(ddof=1)
    ret = cumulative(net)
    stress = drawdown(benchmark[own]).le(-0.10) & benchmark[own].lt(0)
    losses = benchmark.loc[stress, own].sum()
    return {
        "sessions": len(net), "total_return": ret, "cagr_252": (1 + ret) ** (252 / len(net)) - 1,
        "sharpe_rf0": np.sqrt(252) * net.mean() / scale if scale > 0 else np.nan,
        "max_drawdown": drawdown(net).min(),
        "own_total_return": cumulative(benchmark[own]), "csi1000_total_return": cumulative(benchmark[SMALL]),
        "own_excess_pp": ret - cumulative(benchmark[own]),
        "csi1000_excess_pp": ret - cumulative(benchmark[SMALL]),
        "annual_symmetric_turnover": 126 * (result.buy_turnover + result.sell_turnover).mean(),
        "annual_buy_turnover": 252 * result.buy_turnover.mean(),
        "mean_cash": result.cash_weight.mean(), "mean_names": result.positions.mean(),
        "benchmark_stress_days": int(stress.sum()),
        "stress_down_capture": net.loc[stress].sum() / losses if losses < 0 else np.nan,
    }


def residual_correlations(returns: pd.DataFrame, factors: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for i, a in enumerate(returns):
        for b in returns.columns[i + 1:]:
            paired = returns[[a, b]].join(factors).dropna()
            raw = residual = np.nan
            if len(paired) >= 60:
                common = paired[[a, b]].to_numpy()
                x = np.column_stack([np.ones(len(paired)), paired[factors.columns].to_numpy()])
                errors = common - x @ np.linalg.lstsq(x, common, rcond=None)[0]
                if np.std(errors, axis=0).min() > 1e-10:
                    residual = np.corrcoef(errors.T)[0, 1]
                if np.std(common, axis=0).min() > 1e-10:
                    raw = np.corrcoef(common.T)[0, 1]
            rows.append((a, b, len(paired), raw, residual))
    return pd.DataFrame(rows, columns=["a", "b", "overlap", "raw_corr", "residual_corr"])


def run(root: Path, events: Path, out: Path, end: str, incumbent: Path | None) -> None:
    sessions, benchmark = load_sessions(root, end)
    members = constituent_history(root, events, sessions)
    symbols = set(members.ts_code)
    market = daily_panel(root, symbols, sessions)
    merged = members.merge(market.reset_index(), on=DAY, how="left", validate="one_to_one")
    merged = add_industry(root, merged)
    replay_days = list(benchmark.index)
    shares = merged.groupby("index_code").agg(
        member_days=("ts_code", "size"), price_days=("close", "count"), industry_days=("l1_code", "count"),
    )
    out.mkdir(parents=True, exist_ok=True)
    shares.to_csv(out / "coverage.csv")
    vintage = financial_vintages(root, symbols)
    snapshots = {day: fin_snapshot(vintage, day) for day in replay_days[::REVIEW_SESSIONS]}
    daily, all_metrics, all_trades, all_positions = {}, [], [], []
    for code, (own, _) in POOLS.items():
        pool = merged.loc[merged.index_code.eq(code)].set_index("trade_date")
        for direction in DIRECTIONS:
            key = f"{code[:6]}_{direction}"
            results, trades, positions = replay(pool, market, replay_days, direction, snapshots, ONE_WAY_COST)
            daily[key] = results.net_return
            results.to_csv(out / f"{key}_daily.csv")
            all_trades.append(trades.assign(engine=key))
            all_positions.append(positions.assign(engine=key))
            years = pd.Series(results.index.str[:4], index=results.index)
            for period, group in [("all", results), *results.groupby(years)]:
                all_metrics.append(dict(engine=key, period=period, **metrics(group, benchmark.loc[group.index], own)))
            high_cost, _, _ = replay(pool, market, replay_days, direction, snapshots, 2 * ONE_WAY_COST)
            all_metrics.append(dict(engine=key, period="double_cost", **metrics(high_cost, benchmark, own)))
    returns = pd.DataFrame(daily)
    if incumbent:
        existing = pd.read_csv(incumbent, dtype={"trade_date": str}).set_index("trade_date", verify_integrity=True)
        returns = returns.join(existing, how="left")
    residual_correlations(returns, benchmark).to_csv(out / "correlations.csv", index=False)
    returns.join(benchmark).to_csv(out / "returns.csv")
    pd.DataFrame(all_metrics).to_csv(out / "metrics.csv", index=False)
    pd.concat(all_trades).to_parquet(out / "trades.parquet", index=False)
    pd.concat(all_positions).to_parquet(out / "positions.parquet", index=False)
    (out / "run.json").write_text(json.dumps({"start": START, "end": end, "fee": ONE_WAY_COST}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--end", required=True, help="Last fully observed trading date, YYYYMMDD")
    parser.add_argument("--incumbent", type=Path, help="Date-indexed CSV of exact-version standalone daily returns")
    args = parser.parse_args()
    run(args.data, args.events, args.output, args.end, args.incumbent)
