"""Counterfactuals on frozen feasible intents, with independent account state."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
import numpy as np
import pandas as pd

from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.execution.simulator import ExecutionConfig
from short_alpha_admission.paper.account import plan_account, settle_account
from short_alpha_admission.paper.spear import PROFILE, settlement_budgets

from .evidence import TREND, REPAIR, phase_for_order_model


@dataclass(frozen=True)
class Case:
    clock: str
    change: str = "baseline"

    @property
    def name(self):
        return self.clock + "_" + self.change


CHANGES = (
    "liquidity",
    "locked",
    "loss",
    "no_trend",
    "trend_lag",
    "double_cost",
    "no_top_industry",
    "no_top_name",
    "fixed_budget",
    "remove_research_only",
)


@lru_cache(maxsize=4)
def research_only_strategy_ids(project_root: Path | None = None) -> frozenset[str]:
    from ...config import _strategy_rows

    root = project_root or Path(__file__).resolve().parents[5]
    rows = _strategy_rows("unified_portfolio_v1", root)
    return frozenset(
        str(r["strategy_id"])
        for r in rows
        if r.get("disabled_reason") == "research_only"
    )


def contract(meta):
    cfg = meta["resolved_config"]
    scenario = next(
        s for s in cfg["scenarios"] if s["scenario_id"] == cfg["primary_scenario"]
    )
    execution = meta["execution_contract"]
    if (
        scenario["entry_model"] not in ("next_vwap", "next_open")
        or execution["slippage_mode"] != "fixed"
    ):
        raise ValueError("unsupported execution clock or slippage")
    inputs = {
        k: v for k, v in scenario.items() if k in ExecutionConfig.__dataclass_fields__
    }
    inputs.update(
        capital_base_cny=execution["total_capital_base_cny"],
        slippage_mode="fixed",
        fixed_slippage_bps=execution["fixed_one_way_slippage_bps"],
        block_static_st=cfg["block_st"],
        block_entry_suspended=cfg["block_suspended"],
        block_entry_limit_locked=cfg["block_limit_locked"],
        block_b_share=cfg["block_b_share"],
        block_star_board=cfg["block_star_board"],
    )
    return ExecutionConfig(**inputs), PortfolioRiskConfig(**cfg["portfolio_risk"])


def arrivals(sessions, case):
    """At most one open-session deferral. Newer visible intent supersedes the same leg."""
    if case.clock not in {
        "created",
        "verified",
        "skip",
        "original",
        "intent",
    } or case.change not in ("baseline", *CHANGES):
        raise ValueError("unrecognized review scenario")
    queue = {}
    for idx, s in enumerate(sessions[:-1]):
        if s.orders.empty:
            continue
        entry_day = sessions[idx + 1].day
        if s.planned != entry_day:
            raise ValueError("session gap or non-T+1 plan")
        stamp = s.created if case.clock == "created" else s.ready
        if case.clock in {"original", "intent"}:
            delay = 0
        else:
            if stamp is None:
                continue
            order_model = s.entry_model
            delay = int(phase_for_order_model(stamp, entry_day, order_model) != "before_open")
            if delay and (
                case.clock == "skip"
                or idx + 2 >= len(sessions)
                or phase_for_order_model(stamp, sessions[idx + 2].day, order_model) != "before_open"
            ):
                continue
        orders = s.orders.copy()
        if not pd.to_datetime(orders.signal_date).eq(s.day).all():
            raise ValueError("signal date differs from manifest")
        orders["plan_sha256"] = s.digest
        orders["review_ready"] = stamp
        orders["source_signal_day"] = s.day
        orders["source_book"] = s.book
        for trend, part in orders.groupby(orders.strategy_id.eq(TREND)):
            lag = delay + int(trend and case.change == "trend_lag")
            queue.setdefault(idx + 1 + lag, []).append(part)
    out = {}
    for i, parts in queue.items():
        if i >= len(sessions):
            continue
        combined = pd.concat(parts, ignore_index=True)
        newest = combined.groupby(
            ["stock_code", "strategy_id"]
        ).source_signal_day.transform("max")
        out[i] = combined[combined.source_signal_day.eq(newest)].copy()
    return out


def restrict(orders, held, history, day, model, change, locks, budgets):
    """Filter incoming legs only. Always leave exits in the account planner."""
    if orders.empty:
        return orders, []
    drop = pd.Series(False, index=orders.index)
    trend = orders.strategy_id.eq(TREND)
    if change == "no_trend":
        drop = trend
    elif change == "remove_research_only":
        drop = orders.strategy_id.isin(research_only_strategy_ids())
    elif change in ("no_top_name", "no_top_industry"):
        col = "stock_code" if change == "no_top_name" else "industry"
        for _, batch in orders[trend].groupby("source_signal_day"):
            weights = batch.groupby(col, dropna=False).feasible_portfolio_weight.sum()
            largest = weights.idxmax()
            drop.loc[batch.index] = (
                batch[col].eq(largest) if pd.notna(largest) else batch[col].isna()
            )
    elif change == "fixed_budget":
        for sid, g in orders.groupby("strategy_id"):
            if "strategy_allocation" not in g:
                raise ValueError("missing dynamic budget")
            if not g.strategy_allocation.gt(0).all():
                raise ValueError("invalid frozen allocation")
            orders.loc[g.index, "feasible_portfolio_weight"] *= (
                budgets[sid] / g.strategy_allocation
            )
            orders.loc[g.index, "strategy_allocation"] = budgets[sid]
    elif change in {"locked", "loss", "liquidity"}:
        repair = orders.strategy_id.eq(REPAIR)
        for i, row in orders[repair].iterrows():
            code = row.stock_code
            if change == "liquidity":
                bars = history.loc[
                    (history.stock_code == code) & (history.trade_date <= day)
                ].sort_values("trade_date")
                if bars.empty or bars.iloc[-1].trade_date != day:
                    drop.at[i] = True
                    continue
                trailing = bars.amount_cny.iloc[:-1].tail(20)
                amount = (
                    trailing.mean()
                    if trailing.count() >= 5
                    else bars.amount_cny.iloc[-1]
                )
                lot = 200 if code.startswith("sh.688") else model.lot_size
                drop.at[i] = not (
                    amount >= model.min_amount_cny
                    and amount * model.participation_rate >= bars.close.iloc[-1] * lot
                )
            elif not held.empty:
                lots = held[(held.stock_code == code) & ~held.exit_due]
                if lots.empty:
                    continue
                loss = ((lots.mark_price - lots.entry_price) * lots.shares).sum() < 0
                drop.at[i] = loss if change == "loss" else locks.get(code, 0) >= 2
    blocked = orders[drop][
        ["stock_code", "strategy_id", "source_signal_day", "feasible_portfolio_weight"]
    ].to_dict("records")
    return orders[~drop].copy(), blocked


def update_locks(locks, quotes, fills):
    # A day with no quote is not proof of recovery. Clear only with a tradable quote.
    rejected = set()
    if not fills.empty:
        rejected = set(
            fills.loc[
                fills.reject_reason.isin(
                    ["LIMIT_DOWN_LOCKED", "ENTRY_LIMIT_DOWN_LOCKED", "SUSPENDED"]
                ),
                "stock_code",
            ]
        )
    for bar in quotes.itertuples():
        code = bar.stock_code
        locked = (
            code in rejected or bar.volume <= 0 or bar.close <= bar.down_limit + 0.005
        )
        if locked:
            locks[code] = locks.get(code, 0) + 1
        elif bar.volume > 0 and bar.close > bar.down_limit + 0.005:
            locks.pop(code, None)


def validate_inputs(sessions, bars, calendar):
    if not sessions[0].netted or sessions[0].meta.get("previous_session"):
        raise ValueError(
            "netted replay requires complete history starting from inception"
        )
    days = pd.DatetimeIndex(s.day for s in sessions)
    if not calendar[(calendar >= days[0]) & (calendar <= days[-1])].equals(days):
        raise ValueError("book and exchange calendar differ")
    required = {
        "stock_code",
        "trade_date",
        "open",
        "vwap",
        "close",
        "volume",
        "amount_cny",
        "up_limit",
        "down_limit",
        "is_st_static",
    }
    if not required <= set(bars) or bars.duplicated(["stock_code", "trade_date"]).any():
        raise ValueError("incomplete price schema or duplicate bars")
    if not bars.is_st_static.dropna().isin([True, False]).all():
        raise ValueError("require boolean ST status")
    if bars.empty or not ({"adj_factor", "pct_change"} & set(bars)):
        raise ValueError("require adjusted returns or adjustment factors")


def replay(sessions, bars, calendar, case, *, project=None):
    """Optionally project research candidates using only pre-entry state."""
    if project is not None and case.clock != "intent":
        raise ValueError("projection is restricted to research scenarios")
    validate_inputs(sessions, bars, calendar)
    queue = arrivals(sessions, case)
    first = sessions[0]
    held = pd.DataFrame()
    cash = equity = float(first.nav.iloc[0].opening_equity_cny)
    if not first.holdings.empty or not first.fills.empty:
        raise ValueError("non-flat inception")
    locks = {}
    daily = []
    transactions = []
    skipped = []
    positions = []
    intents = []
    codes = set().union(
        *(set(s.net.stock_code) for s in sessions if not s.net.empty),
        *(set(s.orders.stock_code) for s in sessions if not s.orders.empty),
    )
    bars = bars[bars.stock_code.isin(codes)].sort_values("trade_date")
    update_locks(locks, bars[bars.trade_date == first.day], pd.DataFrame())
    for i, s in enumerate(sessions[1:], 1):
        prior = sessions[i - 1]
        day = prior.day
        model, risk = contract(s.meta if case.clock == "original" else prior.meta)
        cfg = prior.meta["resolved_config"]
        budgets = {a["strategy_id"]: a["allocation"] for a in cfg["allocations"]}
        if case.change == "double_cost":
            model = replace(
                model,
                one_way_cost=model.one_way_cost * 2,
                min_commission_cny=model.min_commission_cny * 2,
                fixed_slippage_bps=model.fixed_slippage_bps * 2,
                sell_stamp_duty_rate=model.sell_stamp_duty_rate * 2,
            )
        candidates = queue.get(i, pd.DataFrame()).copy()
        history = bars[
            (bars.trade_date <= day) & (bars.trade_date >= day - pd.Timedelta(days=45))
        ]
        if project is not None:
            candidates = project(
                candidates,
                held.copy(),
                history.copy(),
                day,
                equity,
                model,
                risk,
                budgets,
            )
        buyers, blocked = restrict(
            candidates, held, history, day, model, case.change, locks, budgets
        )
        tag = dict(book=s.book, case=case.name, trade_date=s.day)
        skipped.extend({**tag, **r} for r in blocked)
        targets = pd.DataFrame()
        if not buyers.empty:
            targets = buyers.rename(
                columns={"feasible_portfolio_weight": "feasible_weight"}
            )
            intents.extend(
                {**tag, **row}
                for row in buyers[
                    [
                        "plan_sha256",
                        "source_signal_day",
                        "review_ready",
                        "strategy_id",
                        "stock_code",
                        "tranche_id",
                    ]
                ].to_dict("records")
            )
        required = set(held.stock_code if not held.empty else []) | set(
            buyers.stock_code if not buyers.empty else []
        )
        if case.clock == "original" and case.change == "baseline":
            plan = prior.net.copy()
            if not plan.empty:
                required.update(plan.stock_code)
        else:
            prices = (
                history.loc[history.trade_date == day]
                .set_index("stock_code")
                .close.to_dict()
            )
            plan = plan_account(
                targets,
                held,
                prices,
                equity=equity,
                signal_date=str(day.date()),
                entry_date=s.day,
                block_b_share=model.block_b_share,
                block_star_board=model.block_star_board,
                min_order_notional_cny=risk.min_order_notional_cny,
            )
        quotes = bars[bars.trade_date == s.day]
        for check in [history[history.trade_date == day], quotes]:
            selected = check[check.stock_code.isin(required)]
            if (
                len(selected) != len(required)
                or selected[["close", "volume", "amount_cny"]].isna().any().any()
                or (selected.close <= 0).any()
            ):
                raise ValueError(f"missing required marks {s.book} {s.day.date()}")
        active = quotes[quotes.stock_code.isin(required) & quotes.volume.gt(0)]
        if (
            active[["is_st_static", "open", "vwap", "up_limit", "down_limit"]]
            .isna()
            .any()
            .any()
        ):
            raise ValueError("missing execution gate inputs")
        if active[["open", "vwap", "up_limit", "down_limit"]].le(0).any().any():
            raise ValueError("nonpositive trading price or limit")
        symbols = required
        window = pd.concat([history, quotes], ignore_index=True)
        # Match the account simulator's cross section: held stocks and planned codes.
        window = window[window.stock_code.isin(symbols)]
        if s.book == PROFILE:
            budgets = settlement_budgets(buyers)
        held, attribution, fills, nav = settle_account(
            plan,
            buyers,
            held,
            window,
            pd.DataFrame({"trade_date": [day, s.day]}),
            model,
            date=str(s.day.date()),
            cash=cash,
            risk=risk,
            sleeve_budgets=budgets,
        )
        cash, equity = nav["cash_cny"], nav["equity_cny"]
        held["portfolio_weight"] = held.filled_notional / equity
        update_locks(locks, quotes, fills)

        def contribution(sid):
            if attribution.empty:
                return 0.0
            return float(
                attribution.loc[
                    attribution.strategy_id == sid, "portfolio_contribution"
                ].sum()
            )

        daily.append(
            {
                **tag,
                **nav,
                "vs_recorded_cny": equity - s.nav.iloc[0].equity_cny,
                "trend_weight": held.loc[
                    held.strategy_id.eq(TREND), "portfolio_weight"
                ].sum(),
                "trend_contribution": contribution(TREND),
                "repair_contribution": contribution(REPAIR),
                "rejected": int(fills.execution_status.eq("REJECTED").sum())
                if not fills.empty
                else 0,
                "restricted": len(blocked),
                "planned_eligible": case.clock in ("verified", "skip")
                and not candidates.empty,
                "eligible_intents": len(buyers),
            }
        )
        transactions.extend({**row, **tag} for row in fills.to_dict("records"))
        positions.extend({**row, **tag} for row in held.to_dict("records"))
        if not np.isfinite(equity) or equity <= 0:
            raise ValueError("invalid replay equity")
    # Only score outcomes after all decisions, using this book's history cutoff.
    events = repair_events(
        intents, transactions, skipped, bars, calendar, sessions[-1].day
    )
    return dict(
        paths=daily,
        repair_events=events,
        trades=transactions,
        blocked=skipped,
        positions=positions,
        intents=intents,
    )


def pending_repair(sessions, bars):
    """Screen last recorded intents against the recorded book, never future fills."""
    last = sessions[-1]
    if last.orders.empty or REPAIR not in set(last.orders.strategy_id):
        return []
    orders = last.orders.loc[last.orders.strategy_id.eq(REPAIR)].copy()
    orders["source_signal_day"] = last.day
    history = bars.loc[
        (bars.trade_date <= last.day)
        & (bars.trade_date >= last.day - pd.Timedelta(days=45))
        & bars.stock_code.isin(orders.stock_code)
    ]
    locks = {}
    for session in sessions[-2:]:
        quotes = history.loc[history.trade_date == session.day]
        if len(quotes) != orders.stock_code.nunique():
            raise ValueError("missing pending repair marks")
        update_locks(locks, quotes, session.fills)
    model, _ = contract(last.meta)
    flags = {}
    for rule in ("locked", "loss", "liquidity"):
        _, blocked = restrict(
            orders, last.holdings, history, last.day, model, rule, locks, {}
        )
        flags[rule] = {r["stock_code"] for r in blocked}
    return [
        dict(
            **last.identity(),
            stock_code=code,
            planned=last.planned,
            **{rule: code in codes for rule, codes in flags.items()},
        )
        for code in sorted(orders.stock_code.unique())
    ]


def _forward_mark(series, dates):
    if len(dates) < 5:
        return None
    frame = series.reindex(dates[:5])
    if not frame.volume.gt(0).all() or not frame.vwap.iloc[0] > 0:
        return None
    if "adj_factor" in frame and frame.adj_factor.gt(0).all():
        gross = (
            frame.close.iloc[-1] * frame.adj_factor.iloc[-1] / frame.adj_factor.iloc[0]
        )
    elif "pct_change" in frame and frame["pct_change"].iloc[1:].notna().all():
        gross = frame.close.iloc[0] * (1 + frame["pct_change"].iloc[1:] / 100).prod()
    else:
        return None
    return gross / frame.vwap.iloc[0] - 1


def repair_events(intents, trades, skipped, bars, calendar, cutoff):
    """Combine repeat rejections and blocks within five sessions of the first."""
    dates = calendar[calendar <= cutoff]
    repair = {
        (x["trade_date"], x["stock_code"])
        for x in intents
        if x["strategy_id"] == REPAIR
    }
    queue = []
    for row in trades:
        if (
            row["action"] == "BUY"
            and row["execution_status"] == "REJECTED"
            and (row["trade_date"], row["stock_code"]) in repair
        ):
            queue.append((row, "rejected"))
    for row in skipped:
        queue.append((row, "blocked"))
    cache = {}
    recent = {}
    events = []
    for row, kind in sorted(queue, key=lambda pair: pair[0]["trade_date"]):
        code = row["stock_code"]
        if code not in cache:
            cache[code] = (
                bars.loc[(bars.stock_code == code) & (bars.trade_date <= cutoff)]
                .set_index("trade_date")
                .sort_index()
            )
        series = cache[code]
        start = row["trade_date"]
        mark = _forward_mark(series, dates[dates >= start])
        if kind == "blocked":
            row["five_session_mark_return"] = mark
            if row["strategy_id"] != REPAIR:
                continue
        pos = dates.get_loc(start)
        if code not in recent or pos >= recent[code][0] + 5:
            after = series[series.index > start]
            # First later day with volume and a close strictly between limits.
            normal = after[
                after.volume.gt(0)
                & (after.close > after.down_limit + 0.005)
                & (after.close < after.up_limit - 0.005)
            ]
            recovered = normal.index.min()
            event = dict(
                book=row["book"],
                case=row["case"],
                stock_code=code,
                trade_date=start,
                rejected=0,
                blocked=0,
                first_reason=row.get("reject_reason") or kind,
                five_session_mark_return=mark,
                first_normal_day=recovered,
                normal_five_session_mark_return=_forward_mark(
                    series, dates[dates >= recovered]
                ),
            )
            recent[code] = (pos, event)
            events.append(event)
        recent[code][1][kind] += 1
    return events
