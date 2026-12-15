"""Paired ETF cash-sleeve replay on a frozen unified stock paper ledger."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.etf.execution import is_t0_etf
from short_alpha_admission.etf.defense import CASH, STRATEGIES, VERSION, Market, backtest, build_targets, load_market
from short_alpha_admission.etf.evidence import write_json
from short_alpha_admission.etf.sources import UNIVERSE
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.evidence import session_artifact_issues

BOOK_ID = "unified_portfolio_v1"
FIXED_WEIGHTS = {"518880.SH": .25, "511010.SH": .25, "511090.SH": .15, "511880.SH": .35}
LEDGER_FIELDS = ["opening_equity_cny", "equity_cny", "cash_cny", "buy_notional_cny", "fees_cny", "net_return"]
COST_BPS = (10, 20)
PARTICIPATION = .02
ADJUSTED_DATA_SCHEMA = "saa_etf_adjusted_prices/1.0"
DEFENSE_CODES = {code for code, kind in UNIVERSE.items() if kind in {"duration", "gold", "reserve"}}


def load_comparison_market(source: Path) -> Market:
    """Accept the normal Tushare snapshot or a frozen adjusted defense-only panel."""
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema_version"] != ADJUSTED_DATA_SCHEMA:
        return load_market(source)
    tables = {}
    for name in ("adjusted_bars", "trade_calendar"):
        path = source / f"{name}.parquet"
        if sha256_file(path) != manifest["sha256"][path.name]:
            raise ValueError(f"adjusted ETF snapshot hash mismatch: {path.name}")
        tables[name] = pd.read_parquet(path)
        dates = pd.to_datetime(tables[name]["trade_date"], errors="raise")
        if dates.isna().any() or dates.dt.tz is not None or not dates.eq(dates.dt.normalize()).all():
            raise ValueError(f"invalid trading dates in {path.name}")
        tables[name]["trade_date"] = dates
    calendar = pd.DatetimeIndex(tables["trade_calendar"]["trade_date"]).sort_values()
    bars = tables["adjusted_bars"]
    values = bars[["open_adj", "close_adj", "amount_cny"]].to_numpy(dtype=float)
    if (calendar.empty or calendar.has_duplicates or set(bars["ts_code"]) != DEFENSE_CODES
            or not bars["trade_date"].isin(calendar).all() or not np.isfinite(values).all()
            or (values <= 0).any() or bars.duplicated(["ts_code", "trade_date"]).any()
            or not bars.groupby("trade_date").size().reindex(calendar, fill_value=0).gt(0).all()):
        raise ValueError("invalid adjusted ETF defense price or calendar coverage")
    wide = bars.pivot(index="trade_date", columns="ts_code").reindex(index=calendar)
    opens, closes, amount = (wide[col].reindex(columns=list(UNIVERSE)) for col in ("open_adj", "close_adj", "amount_cny"))
    premium = pd.DataFrame(np.nan, index=calendar, columns=closes.columns)
    return Market(opens, closes, amount, premium, pd.DataFrame(index=calendar))


def load_book_ledger(book: Path, keys: pd.DatetimeIndex) -> tuple[pd.DataFrame, dict[str, str]]:
    """Read the official, immutable one-row account ledger for each requested day."""
    expected = {day.date().isoformat() for day in keys}
    observed = {
        path.parent.name.removeprefix("trade_date=")
        for path in (book / "sessions").glob("trade_date=*/manifest.json")
    }
    extra = sorted(day for day in observed - expected if min(expected) <= day <= max(expected))
    if extra:
        raise ValueError(f"ETF calendar omits a committed stock session on {extra[0]}")
    frames, manifests = [], {}
    for day in keys:
        day_key = day.date().isoformat()
        session = book / f"sessions/trade_date={day_key}"
        manifest_path = session / "manifest.json"
        if not manifest_path.is_file():
            raise ValueError(f"unified paper ledger is missing the committed session for {day_key}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if (manifest.get("trade_date") != day_key or manifest.get("status") != "COMPLETE"
                or manifest.get("runtime_config_id") != BOOK_ID
                or manifest.get("book_kind") != "FORWARD"
                or not manifest.get("portfolio_release") or not manifest.get("portfolio_approval")):
            raise ValueError(f"session {day_key} is not a COMPLETE unified account session with an approved release")
        issues = session_artifact_issues(
            session, manifest, require_forward_context=True,
        )
        if issues:
            raise ValueError(f"unified paper session integrity failed on {day_key}: {issues}")
        frame = pd.read_parquet(session / "portfolio_daily_pnl.parquet", columns=["trade_date", *LEDGER_FIELDS])
        if len(frame) != 1 or pd.Timestamp(frame["trade_date"].iloc[0]) != day:
            raise ValueError(f"expected one unified account ledger row for {day_key}")
        frames.append(frame)
        manifests[day_key] = sha256_file(manifest_path)
    ledger = pd.concat(frames, ignore_index=True)
    ledger["trade_date"] = pd.to_datetime(ledger["trade_date"])
    return ledger.set_index("trade_date"), manifests


def _start_targets(targets: pd.DataFrame, first: pd.Timestamp) -> pd.DataFrame:
    # A mid-month comparison can initiate from the last already-known target.
    prior = targets.loc[targets["effective_date"].le(first)]
    if prior.empty:
        raise ValueError("missing a known monthly ETF target at the start of the replay")
    initial = prior.loc[prior["effective_date"].eq(prior["effective_date"].max())]
    return pd.concat([
        initial.assign(effective_date=first), targets.loc[targets["effective_date"].gt(first)],
    ], ignore_index=True)


def _target_sets(market: Market, first: pd.Timestamp, last: pd.Timestamp) -> dict[str, pd.DataFrame]:
    calendar = market.closes.index
    history = calendar[calendar < first]
    if len(history) < 127:
        raise ValueError("ETF market requires at least 127 warm-up sessions before the comparison")
    # Both active rules use the same frozen implementation as the ETF shadow.
    targets = {}
    for name, strategy in (("momentum", STRATEGIES[1]), ("risk_parity", STRATEGIES[0])):
        proposed, _ = build_targets(market, strategy, "monthly", history[-23], last, defense_only=True)
        targets[name] = _start_targets(proposed, first)
    # The allocation targets are fixed at inception. Failures stay in cash.
    schedule = targets["momentum"][["signal_date", "effective_date"]].drop_duplicates()
    funded = pd.Series(FIXED_WEIGHTS)
    history_ok = market.closes.rolling(127).count().eq(127)
    liquid = market.amount.rolling(20).mean().ge(50_000_000)
    fixed = []
    for signal, effective in schedule.itertuples(index=False, name=None):
        eligible = (history_ok.loc[signal] & liquid.loc[signal]).reindex(funded.index, fill_value=False)
        weights = funded.where(eligible, 0.)
        weights[CASH] = 1 - float(weights.sum())
        fixed.extend((signal, effective, code, weight) for code, weight in weights.items() if weight > 0)
    targets["fixed"] = pd.DataFrame(fixed, columns=["signal_date", "effective_date", "security_code", "target_weight"])
    return targets


def replay_book(
    ledger: pd.DataFrame, market: Market, sessions: pd.DatetimeIndex, reserve_weight: float,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Keep stock positions and stock transactions identical in yuan across scenarios."""
    calendar = market.closes.index
    if sessions.empty or not sessions.isin(calendar).all() or sessions[0] == calendar[0]:
        raise ValueError("comparison requires ETF trading sessions and a preceding stock account close")
    required_dates = calendar[calendar.get_loc(sessions[0]) - 1:calendar.get_loc(sessions[-1]) + 1]
    if len(required_dates) != len(sessions) + 1 or not required_dates[1:].equals(sessions):
        raise ValueError("comparison requires a continuous calendar and the preceding stock account close")
    if not ledger.index.equals(required_dates) or not np.isfinite(ledger[LEDGER_FIELDS]).all().all():
        raise ValueError("stock ledger must contain exactly the requested sessions and anchor")
    if (not ledger["equity_cny"].gt(0).all()
            or (ledger[["cash_cny", "buy_notional_cny", "fees_cny"]] < 0).any().any()
            or ledger["cash_cny"].gt(ledger["equity_cny"] + 1e-6).any()
            or not ledger["opening_equity_cny"].gt(0).all()
            or not np.allclose(ledger["equity_cny"] / ledger["opening_equity_cny"] - 1,
                               ledger["net_return"], atol=1e-10, rtol=0)):
        raise ValueError("stock ledger cash, NAV and returns do not reconcile")
    stock = ledger.loc[sessions]
    if not np.allclose(stock["opening_equity_cny"], ledger["equity_cny"].iloc[:-1], atol=1e-5, rtol=0):
        raise ValueError("stock opening equity is discontinuous across the replay")
    if not 0 < reserve_weight < 1:
        raise ValueError("reserve weight must be strictly between zero and one")
    start_equity = float(ledger["equity_cny"].iloc[0])
    reserve = start_equity * reserve_weight
    # Verify the original stock fills could be funded even if every stock buy
    # and fee were debited before the day's stock sale proceeds arrived.
    free_cash = ledger["cash_cny"].shift().loc[sessions] - stock["buy_notional_cny"] - stock["fees_cny"]
    unfunded = free_cash.lt(reserve - 1e-6) | stock["cash_cny"].lt(reserve - 1e-6)
    if unfunded.any():
        day = unfunded.index[unfunded][0].date()
        raise ValueError(f"stock funding cannot support the fixed ETF reserve on {day}; reserve={reserve:.2f}")

    cases = _target_sets(market, sessions[0], sessions[-1])
    reports = []
    for cost in COST_BPS:
        for label in ("cash", "fixed", "momentum", "risk_parity"):
            allocations = cases.get(label)
            if allocations is None:
                sleeve = pd.DataFrame({"nav": 1., "cost_return": 0., "gross_turnover": 0.,
                                       "cash_weight": 1., "max_adv_per_million": 0.}, index=sessions)
            else:
                sleeve = backtest(
                    market, allocations, sessions[0], sessions[-1], cost, trade_limit_from_adv=PARTICIPATION / reserve,
                ).set_index("trade_date")
            participation = sleeve["max_adv_per_million"] * reserve / 1_000_000
            if participation.gt(PARTICIPATION + 1e-12).any():
                raise ValueError(f"{label} exceeds 2% lagged ADV participation at this reserve size")
            etf_nav = sleeve["nav"] * reserve
            sleeve_open_nav = etf_nav.shift(fill_value=reserve)
            equity = stock["equity_cny"] - reserve + etf_nav
            combined_open = equity.shift(fill_value=start_equity)
            reports.append(pd.DataFrame({
                "trade_date": sessions, "case": label, "cost_bps": cost,
                "equity_cny": equity, "net_return": equity / combined_open - 1.,
                "stock_equity_cny": stock["equity_cny"], "stock_net_return": stock["net_return"],
                "stock_market_value_cny": stock["equity_cny"] - stock["cash_cny"],
                "cash_cny": stock["cash_cny"] - reserve + etf_nav * sleeve["cash_weight"],
                "etf_market_value_cny": etf_nav * (1. - sleeve["cash_weight"]),
                "reserve_cny": reserve, "etf_fee_cny": sleeve["cost_return"] * sleeve_open_nav,
                "etf_gross_turnover": sleeve["gross_turnover"], "etf_max_adv_fraction": participation,
            }))
    daily = pd.concat(reports, ignore_index=True)
    rows = []
    for (case, cost), frame in daily.groupby(["case", "cost_bps"], sort=False):
        period_total = (1 + frame["net_return"]).cumprod()
        down = frame["stock_net_return"].lt(0)
        rows.append({
            "case": case, "cost_bps": cost, "sessions": len(frame), "stock_down_sessions": int(down.sum()),
            "total_return": float(period_total.iloc[-1] - 1),
            "max_drawdown": float((period_total / period_total.cummax().clip(lower=1) - 1).min()),
            "stock_down_session_return": float((1 + frame.loc[down, "net_return"]).prod() - 1) if down.any() else np.nan,
            "etf_fees_cny": float(frame["etf_fee_cny"].sum()),
            "etf_gross_turnover": float(frame["etf_gross_turnover"].sum()),
            "etf_max_adv_fraction": float(frame["etf_max_adv_fraction"].max()),
        })
    summaries = pd.DataFrame(rows)
    targets = pd.concat([target.assign(case=label) for label, target in cases.items()], ignore_index=True)
    return daily, summaries, targets


def run_book_comparison(book: Path, source: Path, output: Path, start: str, end: str, reserve_weight: float) -> None:
    if not (book / "sessions").is_dir():
        raise ValueError("missing unified_portfolio_v1 committed session directory")
    if output.resolve().is_relative_to(book.resolve()):
        raise ValueError("comparison output must be outside the source book")
    market = load_comparison_market(source)
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    calendar = market.closes.index
    if first not in calendar or last not in calendar or first > last or first == calendar[0]:
        raise ValueError("requested endpoints must be ETF trading sessions with a preceding close")
    sessions = calendar[(calendar >= first) & (calendar <= last)]
    dates = calendar[calendar.get_loc(first) - 1:calendar.get_loc(last) + 1]
    ledger, manifests = load_book_ledger(book, dates)
    daily, metrics, targets = replay_book(ledger, market, sessions, reserve_weight)
    output.mkdir(parents=True, exist_ok=False)
    daily.to_parquet(output / "daily.parquet", index=False)
    metrics.to_csv(output / "metrics.csv", index=False)
    targets.to_parquet(output / "targets.parquet", index=False)
    write_json(output / "manifest.json", {
        "schema_version": "saa_etf_book_comparison/1.0", "state": "RESEARCH_ONLY", "stock_book_id": BOOK_ID,
        "start": start, "end": end, "stock_session_manifest_sha256": manifests,
        "etf_source_sha256": sha256_file(source / "manifest.json"), "etf_strategy_version": VERSION,
        "reserve_weight_at_start": reserve_weight, "reserve_cny": float(daily["reserve_cny"].iloc[0]),
        "one_way_cost_bps": COST_BPS, "max_lagged_adv_participation": PARTICIPATION, "fixed_weights": FIXED_WEIGHTS,
        "execution": "next_open_adjusted_mark_continuous_shares_all_in_costs",
        "funding": "fixed_initial_cash_reserve_without_stock_trades_or_cross_sleeve_transfers",
        "sha256": {path.name: sha256_file(path) for path in sorted(output.iterdir())},
    })


def replay_dynamic_cash_sweep(
    ledger: pd.DataFrame,
    market: Market,
    sessions: pd.DatetimeIndex,
    *,
    sweep_codes: tuple[str, ...] = ("511880.SH", "511010.SH", "511360.SH"),
    min_cash_buffer_ratio: float = 0.02,
    one_way_cost_bps: float = 2.0,
) -> pd.DataFrame:
    """Dynamically sweep idle cash from sparse stock sleeves into a liquid reserve ETF.

    Unlike ``replay_book`` (which locks a fixed initial reserve), this routine
    sweeps excess cash above ``min_cash_buffer_ratio * opening_equity`` each
    session into the first available reserve ETF in ``sweep_codes`` and redeems
    only when stock fills need liquidity. All prices and yields are strictly
    causal (next-open entry/exit, close-to-close carry).
    """
    calendar = market.closes.index
    if sessions.empty or not sessions.isin(calendar).all():
        raise ValueError("dynamic cash sweep requires valid ETF trading sessions")
    sweep_code = next(
        (code for code in sweep_codes if code in market.closes.columns and market.closes[code].reindex(sessions).notna().all()),
        None,
    )
    if sweep_code is None:
        raise ValueError(f"none of sweep_codes={sweep_codes} has complete close coverage on sessions")
    if not is_t0_etf(sweep_code):
        raise ValueError(f"dynamic cash sweep requires a T+0 eligible ETF, got {sweep_code!r}")

    stock = ledger.reindex(sessions)
    if stock[LEDGER_FIELDS].isna().any().any():
        raise ValueError("stock ledger has missing rows for dynamic cash sweep sessions")

    close_s = market.closes[sweep_code].reindex(sessions).astype(float)
    cost_rate = float(one_way_cost_bps) / 10_000.0
    etf_nav = 0.0
    cum_extra_pnl = 0.0
    prev_close = float(close_s.iloc[0])
    rows: list[dict[str, object]] = []

    for idx, day in enumerate(sessions):
        cur_close = float(close_s.iloc[idx])
        etf_ret = (cur_close / prev_close - 1.0) if (idx > 0 and prev_close > 0.0) else 0.0
        carry_pnl = etf_nav * etf_ret
        etf_nav += carry_pnl
        cum_extra_pnl += carry_pnl

        open_eq = float(stock.at[day, "opening_equity_cny"])
        raw_cash = float(stock.at[day, "cash_cny"])
        prev_day_cash = float(stock.at[sessions[idx - 1], "cash_cny"]) if idx > 0 else raw_cash
        intraday_free_cash = prev_day_cash - float(stock.at[day, "buy_notional_cny"]) - float(stock.at[day, "fees_cny"])
        usable_cash = min(raw_cash, max(0.0, intraday_free_cash))
        buffer_cny = max(0.0, open_eq * float(min_cash_buffer_ratio))
        target_sweep = max(0.0, usable_cash - buffer_cny)
        trade_delta = target_sweep - etf_nav
        fee = abs(trade_delta) * cost_rate
        etf_nav = max(0.0, target_sweep - fee)
        cum_extra_pnl -= fee

        combined_equity = float(stock.at[day, "equity_cny"]) + cum_extra_pnl
        rows.append({
            "trade_date": day,
            "sweep_code": sweep_code,
            "stock_equity_cny": float(stock.at[day, "equity_cny"]),
            "combined_equity_cny": combined_equity,
            "swept_notional_cny": etf_nav,
            "sweep_trade_notional_cny": abs(trade_delta),
            "sweep_carry_pnl_cny": carry_pnl,
            "sweep_fee_cny": fee,
            "cum_incremental_pnl_cny": cum_extra_pnl,
        })
        prev_close = cur_close

    return pd.DataFrame(rows)
