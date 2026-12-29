"""Reports are separated by book. A market event is shared across books."""

from __future__ import annotations

from collections import defaultdict
import json
import numpy as np
import pandas as pd

from .evidence import TREND, REPAIR, PANIC, phase, reconcile

STEPS = {
    TREND: 20,
    "l3a_div_roe_trend_buf_v1": 10,
    "zz1800_div_lowto_capwt_30d_v1": 30,
    "zz800_core4_sqrtcap_30d_v1": 30,
    **{
        f"spear_{key}_v1": 20
        for key in (
            "ps_mainline_attack",
            "dualcore_allattack",
            "repurchase_mom",
            "unclosed_gap",
            "small_repurchase_val_rev",
            "small_earnings_catalyst",
        )
    },
}


def zero_reason(status, timing):
    """Do not infer a gate failure simply from an absence of orders."""
    code = str(status.get("zero_signal_reason_code") or status.get("reason") or "")
    if status.get("execution_status") not in (None, "SUCCEEDED"):
        return "input_or_builder_error"
    if code == "observation_only":
        return "observation_only"
    if status.get("current_signal_count", 0):
        if timing.get("due") is False:
            return "off_candidate_phase"
        return (
            "projected" if status.get("planned_order_count") else "signal_without_order"
        )
    if any(x in code for x in ("warmup", "insufficient_history", "prewarm")):
        return "warmup"
    if any(x in code for x in ("missing", "incomplete", "data_error")):
        return "missing_data"
    if timing.get("due") is False:
        return "not_due"
    if "gate" in code:
        return "gate"
    if "empty_pool" in code or "no_eligible" in code:
        return "empty_pool"
    if "not_due" in code and "due" not in timing:
        return "recorded_not_due"
    return "unexplained"


def inspect_book(sessions, calendar=None):
    out = defaultdict(list)
    lookup = {}
    for i, s in enumerate(sessions):
        reconcile(s, sessions[i - 1] if i else None)
        lookup[s.day] = s
        out["evidence"].append(s.evidence())
        if not s.nav.empty:
            out["recorded"].extend(
                dict(**x, book=s.book, netted=s.netted)
                for x in s.nav.to_dict("records")
            )
        for status in s.meta.get("strategy_status", []):
            sid = status["strategy_id"]
            timing = {}
            if calendar and sid in STEPS:
                timing = calendar.status(s.day, STEPS[sid])
            out["schedule"].append(
                dict(
                    book=s.book,
                    trade_date=s.day,
                    strategy_id=sid,
                    recorded_reason=status.get("zero_signal_reason_code"),
                    recorded_state=status.get("run_state"),
                    diagnosis=zero_reason(status, timing),
                    recorded_orders=status.get("planned_order_count"),
                    recorded_expectation=status.get("signal_expectation"),
                    recorded_count=status.get("current_signal_count"),
                    candidate_tranches=3
                    if sid == "l3a_div_roe_trend_buf_v1"
                    else (1 if sid in STEPS else None),
                    **timing,
                )
            )
        if not s.netted:
            continue
        for fill in s.fills.itertuples():
            plan = lookup[pd.Timestamp(fill.signal_date)]
            ids = set()
            if not plan.orders.empty:
                ids = set(
                    plan.orders.loc[
                        plan.orders.stock_code.eq(fill.stock_code), "strategy_id"
                    ]
                )
            out["execution"].append(
                dict(
                    **plan.identity(),
                    trade_date=s.day,
                    stock_code=fill.stock_code,
                    action=fill.action,
                    shares=fill.filled_shares,
                    notional=fill.filled_notional,
                    created_phase=phase(plan.created, s.day),
                    timing_gate=plan.timing_gate
                    if plan.planned == s.day
                    else "off_schedule",
                    scope=plan.scope,
                    ready_at=plan.ready,
                    source=plan.source,
                    artifact_sha256=plan.artifact_sha256,
                    evidence_class=plan.meta.get("evidence_class"),
                    verified_phase=phase(plan.ready, s.day),
                    strategies="|".join(sorted(ids)),
                    repair=REPAIR in ids,
                    reason=fill.reject_reason,
                    execution_status=fill.execution_status,
                )
            )
        if s.net.empty:
            continue
        for row in s.net[s.net.action == "BUY"].itertuples():
            legs = s.orders[s.orders.stock_code.eq(row.stock_code)]
            if REPAIR not in set(legs.strategy_id):
                continue
            lots = (
                s.holdings[s.holdings.stock_code.eq(row.stock_code)]
                if not s.holdings.empty
                else s.holdings
            )
            recent = []
            for prev in sessions[max(0, i - 1) : i + 1]:
                if not prev.fills.empty:
                    recent.extend(
                        prev.fills.loc[
                            prev.fills.stock_code.eq(row.stock_code), "reject_reason"
                        ]
                    )
            loss = None
            if not lots.empty:
                cost = (lots.shares * lots.entry_price).sum()
                loss = (lots.shares * lots.mark_price).sum() / cost - 1
            out["repair"].append(
                dict(
                    **s.identity(),
                    stock_code=row.stock_code,
                    planned=s.planned,
                    account_increment=row.order_shares,
                    existing_shares=row.current_shares,
                    unrealized_before_fees=loss,
                    prior_two_sessions_locked_rejections=recent.count(
                        "LIMIT_DOWN_LOCKED"
                    ),
                    mixed=len(set(legs.strategy_id)) > 1,
                )
            )
    return out


def summarize_events(sessions, benchmark=None):
    # Measure the actual attributed sleeve P&L, including fees and retained lots.
    events = {}
    for i, s in enumerate(sessions):
        if s.orders.empty or not s.netted:
            continue
        for sid, days in [(TREND, 20), (PANIC, 5)]:
            b = s.orders[s.orders.strategy_id.eq(sid)]
            if b.empty:
                continue
            events[(s.day, sid)] = dict(
                book=s.book,
                signal_date=s.day,
                strategy_id=sid,
                orders=len(b),
                names="|".join(sorted(set(b.stock_code))),
                horizon=days,
                verified_phase=phase(s.ready, s.planned),
                session=i,
            )
    for (_, sid), event in events.items():
        start = event.pop("session")
        horizon = event["horizon"]
        batch = sessions[start]
        ids = set(batch.orders.loc[batch.orders.strategy_id.eq(sid), "tranche_id"])
        series = []
        spent = fees = pnl = 0.0
        separable = True
        purchased = set()
        for pos, s in enumerate(sessions[start + 1 :], 1):
            for fill in s.fills.itertuples():
                for leg in json.loads(fill.strategy_allocations):
                    if leg["strategy_id"] == sid and leg["tranche_id"] not in ids:
                        separable = False
                    if leg["tranche_id"] not in ids:
                        continue
                    value = leg["shares"] * fill.paper_fill_price
                    if leg.get("internal_shares"):
                        value = leg["internal_shares"] * fill.model_entry_price + (
                            value if leg["shares"] else 0.0
                        )
                    if leg["action"] == "BUY":
                        spent += value
                        purchased.add(leg["tranche_id"])
                    fees += leg["fee_cny"]
            lots = s.holdings
            mark = (
                0
                if lots.empty
                else lots.loc[lots.tranche_id.isin(ids), "filled_notional"].sum()
            )
            if spent > 0:
                # Strategy P&L includes distributions and share adjustments. Do not
                # allocate it to an individual cohort if another one overlaps.
                if not lots.empty:
                    separable &= not (
                        lots.strategy_id.eq(sid) & ~lots.tranche_id.isin(ids)
                    ).any()
                rows = s.attribution
                if rows.empty:
                    separable = False
                else:
                    rows = rows[rows.strategy_id.eq(sid)]
                    separable &= len(rows) > 0
                    pnl += (rows.gross - rows.entry_fee - rows.exit_fee).sum()
                series.append(pnl / spent)
                if mark == 0:
                    event["exit_date"] = s.day
                    break
        if not separable:
            series.clear()
        complete = (
            separable and len(sessions) - start - 1 >= horizon and "exit_date" in event
        )
        event.update(
            separable=separable,
            filled_legs=len(purchased),
            entry_notional=spent,
            fees=fees,
            net_to_date=series[-1] if series else None,
            mae=min([0.0, *series]) if series else None,
            complete=complete,
            observed_sessions=len(sessions) - start - 1,
        )
        if complete:
            event["horizon_end"] = sessions[start + horizon].day
            event["horizon_net"] = series[min(horizon, len(series)) - 1]
            if benchmark is not None:
                dates = [s.day for s in sessions[start + 1 : start + 1 + horizon]]
                returns = benchmark.reindex(dates)
                if returns.notna().all():
                    event["horizon_excess_vs_close_index"] = event["horizon_net"] - (
                        (1 + returns).prod() - 1
                    )
    return list(events.values())


def metrics(paths, benchmark=None):
    if not paths:
        return []
    table = pd.DataFrame(paths)
    results = []
    for (book, case), g in table.groupby(["book", "case"]):
        g = g.sort_values("trade_date").set_index("trade_date")
        nav = (1 + g.net_return).cumprod()
        exposure = g.post_fill_total_weight.shift(1, fill_value=0.0)
        result = dict(
            book=book,
            case=case,
            days=len(g),
            net=nav.iloc[-1] - 1,
            drawdown=(nav / nav.cummax().clip(lower=1) - 1).min(),
            worst_day=g.net_return.min(),
            tail_mean=g.net_return.nsmallest(
                max(1, int(np.ceil(0.05 * len(g))))
            ).mean(),
            fees=g.fees_cny.sum(),
            mean_weight=g.post_fill_total_weight.mean(),
            turnover=g.one_way_turnover.sum(),
            blocked=g.restricted.sum(),
            rejects=g.rejected.sum(),
            largest_recorded_gap_cny=g.vs_recorded_cny.abs().max(),
            negative_days=int((g.net_return < 0).sum()),
            trend_repair_common_days=int(
                (g.trend_contribution.ne(0) & g.repair_contribution.ne(0)).sum()
            ),
            trend_repair_joint_losses=int(
                ((g.trend_contribution < 0) & (g.repair_contribution < 0)).sum()
            ),
        )
        if benchmark is not None:
            index = benchmark.reindex(g.index)
            if index.isna().any():
                raise ValueError("benchmark missing sessions")
            result["matched_excess"] = result["net"] - (
                (1 + exposure * index).prod() - 1
            )
            if case.endswith("_baseline"):
                # Frictionless substitution, retaining the no-trend cash path.
                cash = table.loc[
                    (table.book == book)
                    & (table.case == case.removesuffix("baseline") + "no_trend")
                ].set_index("trade_date")
                if not cash.empty:
                    substitute = (
                        cash.net_return
                        + g.trend_weight.shift(1, fill_value=0.0) * index
                    )
                    result["increment_vs_index"] = result["net"] - (
                        (1 + substitute).prod() - 1
                    )
        results.append(result)
    for item in results:
        ref = next(
            (
                x
                for x in results
                if x["book"] == item["book"]
                and x["case"] == item["case"].split("_")[0] + "_baseline"
            ),
            None,
        )
        if ref:
            item["delta_vs_baseline"] = item["net"] - ref["net"]
            if ref["mean_weight"] > 0 and item["mean_weight"] <= ref["mean_weight"]:
                scale = item["mean_weight"] / ref["mean_weight"]
                returns = table.loc[
                    (table.book == ref["book"]) & (table.case == ref["case"]),
                    "net_return",
                ]
                item["delta_vs_scaled_baseline"] = item["net"] - (
                    (1 + scale * returns).prod() - 1
                )
    return results


def batches(events):
    if not events:
        return []
    result = []
    table = pd.DataFrame(events)
    for sid, rows in table.groupby("strategy_id"):
        last_exit = None
        for day, group in rows.groupby("signal_date", sort=True):
            eligible = group[group.complete & group.verified_phase.eq("before_open")]
            independent = not eligible.empty and (last_exit is None or day >= last_exit)
            if independent:
                last_exit = eligible.exit_date.max()
                # A stop can free cash before the measurement window ends.
                if "horizon_end" in eligible:
                    last_exit = max(last_exit, eligible.horizon_end.max())
            result.append(
                dict(
                    strategy_id=sid,
                    signal_date=day,
                    books=group.book.nunique(),
                    symbols=len(set("|".join(group.names).split("|"))),
                    plans=group.orders.sum(),
                    completed_books=group.complete.sum(),
                    verified_nonoverlap=independent,
                )
            )
    return result


def reproduction(sessions, result):
    """Daily reference check for frozen share orders, including unfilled legs."""
    by_day = {row["trade_date"]: row for row in result["paths"]}
    fills = defaultdict(list)
    positions = defaultdict(list)
    for row in result["trades"]:
        fills[row["trade_date"]].append(row)
    for row in result["positions"]:
        positions[row["trade_date"]].append(row)

    def key(row):
        return (
            row["stock_code"],
            row["action"],
            int(row["filled_shares"]),
            int(row["internal_shares"]),
            row["execution_status"],
            str(row["reject_reason"] or ""),
        )

    def lots(rows):
        return sorted(
            (r["stock_code"], r["strategy_id"], r["tranche_id"], int(r["shares"]))
            for r in rows
        )

    checks = []
    for s in sessions[1:]:
        original = s.nav.iloc[0]
        sim = by_day[s.day]
        rows = s.fills.to_dict("records")
        match = sorted(map(key, rows)) == sorted(map(key, fills[s.day]))
        holdings = lots(s.holdings.to_dict("records")) == lots(positions[s.day])
        gaps = {
            k: abs(float(original[k]) - float(sim[k]))
            for k in (
                "cash_cny",
                "equity_cny",
                "buy_notional_cny",
                "sell_notional_cny",
                "fees_cny",
            )
        }
        checks.append(
            dict(
                book=s.book,
                trade_date=s.day,
                orders=len(rows),
                orders_match=match,
                holdings_match=holdings,
                **{f"abs_gap_{k}": v for k, v in gaps.items()},
                passed=match and holdings and all(g <= 0.01 for g in gaps.values()),
            )
        )
    return checks


def repair_stats(events):
    if not events:
        return []
    output = []
    for (book, case), group in pd.DataFrame(events).groupby(["book", "case"]):
        row = dict(
            book=book,
            case=case,
            events=len(group),
            rejected=group.rejected.sum(),
            blocked=group.blocked.sum(),
            symbols=group.stock_code.nunique(),
        )
        for key, field in [
            ("first", "five_session_mark_return"),
            ("normal", "normal_five_session_mark_return"),
        ]:
            observed = group[field].dropna().astype(float)
            row[key + "_observations"] = len(observed)
            if not observed.empty:
                row[key + "_worst"] = observed.min()
                row[key + "_tail_mean"] = observed.nsmallest(
                    int(np.ceil(0.05 * len(observed)))
                ).mean()
                row[key + "_mean"] = observed.mean()
        output.append(row)
    return output
