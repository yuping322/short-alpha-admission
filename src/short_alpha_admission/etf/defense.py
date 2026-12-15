"""Point-in-time ETF selection and next-open target-weight research accounting."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from short_alpha_admission.etf.sources import FIELDS, UNIVERSE
from short_alpha_admission.infrastructure.files import sha256_file

VERSION = "1.0.0"
STRATEGIES = ("etf_defense_risk_parity", "etf_defense_momentum")
CAPS = {"gold": .25, "duration": .45, "china": .20, "overseas": .15}
CASH = "CASH"


@dataclass(frozen=True)
class Market:
    opens: pd.DataFrame
    closes: pd.DataFrame
    amount: pd.DataFrame
    premium: pd.DataFrame
    benchmarks: pd.DataFrame


def _wide(frame: pd.DataFrame, field: str, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    return frame.pivot(index="trade_date", columns="ts_code", values=field).reindex(calendar)


def _premium(
    nav: pd.DataFrame, raw: pd.DataFrame, factor: pd.DataFrame,
) -> pd.DataFrame:
    result = pd.DataFrame(index=raw.index, columns=raw.columns, dtype=float)
    for code in nav["ts_code"].unique():
        if code not in raw.columns:
            continue
        observations = nav.loc[nav["ts_code"].eq(code)].copy()
        observations["unit_nav"] = observations["unit_nav"].where(observations["unit_nav"].gt(0))
        observations = observations.dropna(subset=["unit_nav", "ann_date", "nav_date"])
        observations = observations.loc[observations["ann_date"].ge(observations["nav_date"])]
        observations = observations.sort_values(["ann_date", "nav_date", "update_flag"])
        # A late correction to an older NAV must not replace a newer valuation.
        observations = observations.loc[observations["nav_date"].eq(observations["nav_date"].cummax())]
        known = pd.merge_asof(
            raw.index.to_frame(index=False, name="signal_date"),
            observations[["ann_date", "nav_date", "unit_nav"]],
            left_on="signal_date", right_on="ann_date", allow_exact_matches=False,
        ).set_index("signal_date")
        valuation_date = pd.DatetimeIndex(known["nav_date"])
        location = raw.index.get_indexer(valuation_date)
        age = np.arange(len(raw)) - location
        reference_factor = factor[code].reindex(valuation_date).set_axis(raw.index)
        matched_close = raw[code].reindex(valuation_date).set_axis(raw.index)
        unit_nav = known["unit_nav"]
        result[code] = pd.concat([
            matched_close.div(unit_nav).sub(1),
            raw[code].div(unit_nav).sub(1),
        ], axis=1).max(axis=1, skipna=False).where(
            (location >= 0) & (age <= 5) & factor[code].eq(reference_factor),
        )
    return result


def load_market(source: Path) -> Market:
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != "etf_defense_data/1.0":
        raise ValueError("unsupported ETF research data schema")
    tables = {}
    for name in FIELDS:
        filename = f"{name}.parquet"
        path = source / filename
        if sha256_file(path) != manifest["sha256"][filename]:
            raise ValueError(f"snapshot hash mismatch: {filename}")
        frame = pd.read_parquet(path).drop_duplicates()
        for column in ("cal_date", "trade_date", "nav_date", "ann_date"):
            if column in frame:
                frame[column] = pd.to_datetime(frame[column], format="%Y%m%d", errors="raise")
        tables[name] = frame
    exchange = tables["trade_cal"]
    calendar = pd.DatetimeIndex(exchange.loc[exchange["is_open"].astype(int).eq(1), "cal_date"]).sort_values()
    if calendar.empty or calendar.has_duplicates:
        raise ValueError("invalid SSE calendar")
    daily = tables["fund_daily"]
    for column in ("open", "close", "amount"):
        daily[column] = pd.to_numeric(daily[column], errors="raise")
    # Failed or absent bars never become signal observations.
    daily = daily.loc[daily["close"].gt(0) & daily["open"].gt(0) & daily["amount"].gt(0)]
    raw = _wide(daily, "close", calendar).reindex(columns=list(UNIVERSE))
    factor = _wide(tables["fund_adj"], "adj_factor", calendar).reindex(columns=raw.columns)
    if ((~np.isfinite(factor) | factor.le(0)) & raw.notna()).any().any():
        raise ValueError("positive fund_adj is required for every observed fund_daily bar")
    benchmark = _wide(tables["index_daily"], "close", calendar)
    if not np.isfinite(benchmark).all().all() or not benchmark.gt(0).all().all():
        raise ValueError("benchmark coverage incomplete on the official trading calendar")
    return Market(
        opens=_wide(daily, "open", calendar).mul(factor),
        closes=raw.mul(factor),
        amount=_wide(daily, "amount", calendar).mul(1_000).reindex(columns=raw.columns),
        premium=_premium(tables["fund_nav"], raw, factor),
        benchmarks=benchmark,
    )


def _risk_parity(returns: pd.DataFrame) -> pd.Series:
    """Solve the strictly convex risk-budgeting objective for equal contributions."""
    n = len(returns.columns)
    if n == 0:
        return pd.Series(dtype=float)
    if n == 1:
        return pd.Series([1.0], index=returns.columns, dtype=float)
    covariance = returns.cov().to_numpy(dtype=float, copy=True)
    covariance = np.where(np.isfinite(covariance), covariance, 0.0)
    raw_diag = np.maximum(np.diag(covariance), 0.0)
    max_var = float(raw_diag.max()) if raw_diag.size else 0.0
    if not np.isfinite(max_var) or max_var <= 1e-18:
        return pd.Series(np.full(n, 1.0 / n), index=returns.columns)
    diag_floor = max(max_var * 1e-6, 1e-12)
    np.fill_diagonal(covariance, np.maximum(raw_diag, diag_floor))
    covariance = 0.9 * covariance + 0.1 * np.diag(np.diag(covariance))
    covariance /= np.diag(covariance).max()
    budget = np.full(n, 1.0 / n)

    diagonal = np.diag(covariance)
    weights = np.sqrt(budget / diagonal)
    # Each update is the positive root of the coordinate's first-order equation.
    for _ in range(1_000):
        for i in range(len(weights)):
            cross = covariance[i] @ weights - diagonal[i] * weights[i]
            weights[i] = (np.sqrt(cross ** 2 + 4 * diagonal[i] * budget[i]) - cross) / (2 * diagonal[i])
        if np.max(np.abs(weights * (covariance @ weights) - budget)) < 1e-9:
            return pd.Series(weights / weights.sum(), index=returns.columns)
    inv_vol = 1.0 / np.sqrt(np.maximum(diagonal, 1e-12))
    return pd.Series(inv_vol / inv_vol.sum(), index=returns.columns)


def _cap_weights(weights: pd.Series) -> pd.Series:
    for group, cap in CAPS.items():
        members = [code for code in weights.index if UNIVERSE[code] == group]
        total = weights.loc[members].sum()
        if total > cap:
            weights.loc[members] *= cap / total
    if weights.get("511090.SH", 0.0) > .20:
        weights.loc["511090.SH"] = .20
    equity = [code for code in weights.index if UNIVERSE[code] in ("china", "overseas")]
    if weights.loc[equity].sum() > .30:
        weights.loc[equity] *= .30 / weights.loc[equity].sum()
    return weights


def build_targets(
    market: Market, strategy: str, frequency: str, first: pd.Timestamp, last: pd.Timestamp,
    *, defense_only: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if strategy not in STRATEGIES or frequency not in {"monthly", "biweekly"}:
        raise ValueError("unsupported ETF strategy or cadence")
    close = market.closes
    calendar = close.index
    if frequency == "monthly":
        periods = calendar.to_period("M")
    else:
        periods = (calendar - pd.Timestamp("1970-01-05")).days // 14
    returns = close.pct_change(fill_method=None)
    adv = market.amount.rolling(20).mean()
    trend = close.gt(close.rolling(120).mean())
    absolute = close.pct_change(63, fill_method=None)
    momentum = (absolute + close.pct_change(126, fill_method=None)) / 2
    vol = returns.rolling(60).std()
    history_ok = close.rolling(127).count().eq(127)
    overseas = [code for code, group in UNIVERSE.items() if group == "overseas"]
    allowed = pd.Series({code: not defense_only or group not in {"china", "overseas"}
                         for code, group in UNIVERSE.items()})
    rows, screen = [], []
    for i, (signal, effective) in enumerate(zip(calendar[:-1], calendar[1:])):
        if periods[i] == periods[i + 1] or not first <= effective <= last:
            continue
        liquid = adv.loc[signal].ge(50_000_000)
        available = liquid & history_ok.loc[signal]
        premium_ok = market.premium.loc[signal, overseas].le(.03)
        available.loc[overseas] &= premium_ok
        domestic = [c for c in available.index if c not in overseas and c in market.premium.columns]
        if domestic:
            dom_prem = market.premium.loc[signal, domestic]
            available.loc[domestic] &= dom_prem.isna() | dom_prem.le(.03)
        reserves = [c for c, g in UNIVERSE.items() if g == "reserve" and available[c]]
        reserve = max(reserves, key=adv.loc[signal].get, default=CASH)
        qualifies = trend.loc[signal] if strategy == STRATEGIES[0] else (
            absolute.loc[signal].gt(max(0.0, absolute.loc[signal].get(reserve, 0.0)))
            & momentum.loc[signal].gt(0)
        )
        eligible = [
            c for c, g in UNIVERSE.items()
            if g != "reserve" and allowed[c] and available[c] and qualifies[c] and vol.at[signal, c] > 1e-8
        ]
        inverse = 1 / vol.loc[signal, eligible]
        if inverse.empty:
            weights = pd.Series(dtype=float)
        elif strategy == STRATEGIES[0]:
            # Use one representative per economic sleeve to avoid duplicate equity risk.
            names = []
            for group in CAPS:
                peers = [c for c in eligible if UNIVERSE[c] == group]
                if peers:
                    representative = max(peers, key=adv.loc[signal].get)
                    names.append(representative)
            weights = _risk_parity(returns.loc[:signal, names].tail(60))
        else:
            ranked = momentum.loc[signal, eligible].sort_values(ascending=False, kind="stable")
            names = ranked.groupby(ranked.index.map(UNIVERSE), sort=False).head(1).head(3).index
            weights = inverse.loc[names] / inverse.loc[names].sum()
        weights = _cap_weights(weights)
        weights[reserve] = 1.0 - weights.sum()
        for code, weight in weights.items():
            if weight > 0:
                rows.append((signal, effective, code, weight))
        for code in UNIVERSE:
            screen.append((
                signal, code, adv.at[signal, code], market.premium.at[signal, code],
                bool(history_ok.at[signal, code]), bool(liquid[code]), bool(available[code]),
                bool(allowed[code]), bool(qualifies[code]), weights.get(code, 0.0),
            ))
    return (
        pd.DataFrame(rows, columns=["signal_date", "effective_date", "security_code", "target_weight"]),
        pd.DataFrame(screen, columns=[
            "signal_date", "security_code", "adv_cny", "premium_guard", "history_ok",
            "liquidity_ok", "available", "policy_allowed", "trend_or_momentum_ok", "target_weight",
        ]),
    )


def backtest(
    market: Market, targets: pd.DataFrame, first: pd.Timestamp, last: pd.Timestamp, cost_bps: int,
    *, require_lagged_adv: bool = False, trade_limit_from_adv: float | None = None,
) -> pd.DataFrame:
    if not 0 <= cost_bps <= 100:
        raise ValueError("cost_bps outside supported range")
    if trade_limit_from_adv is not None and not (np.isfinite(trade_limit_from_adv) and trade_limit_from_adv > 0):
        raise ValueError("trade limit per yuan of lagged ADV must be positive and finite")
    sessions = market.closes.loc[first:last].index
    if sessions.empty:
        raise ValueError("no sessions in the backtest interval")
    if (
        targets.duplicated(["effective_date", "security_code"]).any()
        or not targets["security_code"].isin([*market.closes.columns, CASH]).all()
        or not np.isfinite(pd.to_numeric(targets["target_weight"])).all()
        or targets["target_weight"].lt(0).any()
        or not np.allclose(targets.groupby("effective_date")["target_weight"].sum(), 1, atol=1e-10)
    ):
        raise ValueError("ETF targets must be complete, unique long-only weight snapshots")
    allocation = {
        day: rows.set_index("security_code")["target_weight"]
        for day, rows in targets.groupby("effective_date")
    }
    holdings = pd.Series(0.0, index=market.closes.columns)
    equity_names = [code for code in holdings.index if UNIVERSE[code] in {"china", "overseas"}]
    cash, nav = 1.0, 1.0
    marks = market.closes.ffill()
    previous_close = marks.shift()
    adv = market.amount.rolling(20).mean().shift()
    rate = cost_bps / 10_000
    rows = []
    for day in sessions:
        open_price = market.opens.loc[day]
        value = holdings * open_price.div(previous_close.loc[day]).fillna(1)
        nav_open = cash + value.sum()
        turnover = fee = max_adv_per_million = 0.0
        if day in allocation:
            target = allocation[day].reindex(holdings.index, fill_value=0.0)
            if ((target.gt(0) | value.gt(0)) & open_price.isna()).any():
                raise ValueError(f"cannot execute full ETF target with missing opens on {day.date()}")
            post_cost = brentq(
                lambda principal: principal + rate * (target * principal - value).abs().sum() - nav_open,
                nav_open * (1 - 2 * rate - 1e-12), nav_open,
                xtol=1e-14,
            )
            delta = target * post_cost - value
            liquidity = adv.loc[day]
            if ((require_lagged_adv or trade_limit_from_adv is not None)
                    and (delta.abs().gt(1e-12) & ~liquidity.gt(0)).any()):
                raise ValueError(f"cannot verify ETF participation without lagged ADV on {day.date()}")
            if trade_limit_from_adv is None:
                traded = delta.abs()
                fee = nav_open - post_cost
                value = target * post_cost
                cash = post_cost - value.sum()
            else:
                # The sleeve holds the residual securities or cash when capacity
                # prevents execution. Settlement never reuses unfilled sell proceeds.
                limit = liquidity.fillna(0.) * trade_limit_from_adv
                sell = (-delta).clip(lower=0.).clip(upper=limit)
                buy = delta.clip(lower=0.).clip(upper=limit)
                buy_notional = buy.sum()
                cash += sell.sum() * (1 - rate)
                if buy_notional > 0:
                    buy *= min(1., max(0., cash) / (buy_notional * (1 + rate)))
                cash -= buy.sum() * (1 + rate)
                value = value - sell + buy
                traded = sell + buy
                fee = traded.sum() * rate
            turnover = traded.sum() / nav_open
            max_adv_per_million = (traded.div(liquidity) * 1_000_000).fillna(0.).max()
        holdings = value * marks.loc[day].div(open_price).fillna(1)
        nav_close = cash + holdings.sum()
        rows.append((
            day, nav_close, nav_close / nav - 1, fee / nav, turnover, cash / nav_close,
            holdings.loc[equity_names].sum() / nav_close, max_adv_per_million,
        ))
        nav = nav_close
    return pd.DataFrame(rows, columns=[
        "trade_date", "nav", "net_return", "cost_return", "gross_turnover", "cash_weight",
        "equity_weight", "max_adv_per_million",
    ])
