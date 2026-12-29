"""Independent shadow accounting & execution recalculator for isolated paper audits.

IMPORTANT: This module MUST NOT import or reuse any calculation from
`short_alpha_admission.paper.*` or `short_alpha_admission.execution.*`.
It independently recomputes lot rounding, slippage, fees, cash reservation,
trading gates (suspended, limit-up, limit-down, T+1), blocked-sell carry-forward
and next-day recovery, daily holdings, available cash, equity, and returns.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from typing import Any

import pandas as pd


LIMIT_TOL = 0.005


@dataclass(frozen=True)
class ShadowConfig:
    entry_model: str = "next_vwap"
    one_way_cost: float = 0.0015
    min_commission_cny: float = 5.0
    sell_stamp_duty_rate: float = 0.0005
    fixed_slippage_bps: float = 5.0
    default_lot_size: int = 100
    star_lot_size: int = 200
    block_suspended: bool = True
    block_limit_locked: bool = True
    enforce_t_plus_1: bool = True


@dataclass
class ShadowLot:
    stock_code: str
    strategy_id: str
    tranche_id: str
    entry_date: pd.Timestamp
    shares: int
    entry_price: float
    mark_price: float


def lot_size_for_symbol(stock_code: str, default_lot: int = 100, star_lot: int = 200) -> int:
    code = str(stock_code).strip().lower()
    if code.startswith("sh.688") or code.startswith("688"):
        return int(star_lot)
    return int(default_lot)


def round_buy_shares(raw_shares: float, stock_code: str, default_lot: int = 100, star_lot: int = 200) -> int:
    if not math.isfinite(raw_shares) or raw_shares <= 0:
        return 0
    lot = lot_size_for_symbol(stock_code, default_lot, star_lot)
    return int(math.floor(raw_shares / lot) * lot)


def calc_external_fee(
    notional: float,
    action: str,
    *,
    one_way_cost: float,
    min_commission_cny: float,
    sell_stamp_duty_rate: float,
) -> float:
    if not math.isfinite(notional) or notional <= 0.0:
        return 0.0
    commission = max(notional * one_way_cost, min_commission_cny)
    stamp_duty = notional * sell_stamp_duty_rate if action.upper() == "SELL" else 0.0
    return float(commission + stamp_duty)


def _exec_price_from_bar(bar: dict[str, Any], entry_model: str) -> float:
    key = "open" if entry_model == "next_open" else "vwap"
    px = float(bar.get(key, math.nan))
    if not math.isfinite(px) or px <= 0.0:
        return math.nan
    return px


def _apply_slippage(price: float, action: str, fixed_slippage_bps: float) -> float:
    mult = 1.0 + (fixed_slippage_bps / 10000.0) if action.upper() == "BUY" else 1.0 - (fixed_slippage_bps / 10000.0)
    return float(price * mult)


def _is_suspended(bar: dict[str, Any] | None) -> bool:
    if bar is None:
        return True
    vol = float(bar.get("volume", 0.0))
    return not math.isfinite(vol) or vol <= 0.0


def _is_limit_up_locked(bar: dict[str, Any], exec_price: float) -> bool:
    up_limit = float(bar.get("up_limit", math.nan))
    if not math.isfinite(up_limit) or up_limit <= 0.0:
        return False
    return exec_price >= up_limit - LIMIT_TOL


def _is_limit_down_locked(bar: dict[str, Any], exec_price: float) -> bool:
    down_limit = float(bar.get("down_limit", math.nan))
    if not math.isfinite(down_limit) or down_limit <= 0.0:
        return False
    return exec_price <= down_limit + LIMIT_TOL


def simulate_shadow_ledger(
    orders_by_day: dict[pd.Timestamp, list[dict[str, Any]]],
    market_bars: pd.DataFrame,
    trading_days: list[pd.Timestamp],
    *,
    initial_cash: float,
    config: ShadowConfig = ShadowConfig(),
    exclude_strategies: set[str] | frozenset[str] = frozenset(),
) -> dict[str, list[dict[str, Any]]]:
    """Independently simulate execution, cash reservation, blocked-sell recovery, and NAV.

    Each order dict in `orders_by_day[day]` supports:
      - stock_code: str
      - action: "BUY" | "SELL"
      - shares: int (requested shares; BUY is floored to lot size, SELL allows odd-lot full exit)
      - strategy_id: str (optional, default "default")
      - tranche_id: str (optional)
      - internal_shares: int (optional, default 0; internal netting transfers are 0-fee)
    """
    if not math.isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("initial_cash must be positive and finite")

    bars_lookup: dict[tuple[pd.Timestamp, str], dict[str, Any]] = {}
    if not market_bars.empty:
        for row in market_bars.to_dict("records"):
            dt = pd.Timestamp(row["trade_date"]).normalize()
            bars_lookup[(dt, str(row["stock_code"]))] = row

    cash = float(initial_cash)
    prev_equity = float(initial_cash)
    lots: list[ShadowLot] = []
    pending_sells: list[dict[str, Any]] = []
    daily_rows: list[dict[str, Any]] = []
    fill_rows: list[dict[str, Any]] = []
    holding_rows: list[dict[str, Any]] = []

    for raw_day in sorted(pd.Timestamp(d).normalize() for d in trading_days):
        day = pd.Timestamp(raw_day).normalize()
        opening_equity = prev_equity
        buy_notional_day = 0.0
        sell_notional_day = 0.0
        fees_day = 0.0

        day_orders = list(pending_sells)
        pending_sells = []
        for o in orders_by_day.get(day, []):
            sid = str(o.get("strategy_id") or "default")
            if sid in exclude_strategies:
                continue
            day_orders.append(dict(o, strategy_id=sid, carried_from_prior_block=False))

        # Execute SELLs first so only actually-filled sells release cash for BUYs.
        sells = [o for o in day_orders if str(o["action"]).upper() == "SELL"]
        buys = [o for o in day_orders if str(o["action"]).upper() == "BUY"]

        for order in sells:
            code = str(order["stock_code"])
            sid = str(order.get("strategy_id") or "default")
            tranche = str(order.get("tranche_id") or "")
            req_shares = int(order["shares"])
            bar = bars_lookup.get((day, code))

            # Identify eligible lots (enforce T+1: cannot sell lots bought today)
            matching = [
                lot for lot in lots
                if lot.stock_code == code
                and (not tranche or lot.tranche_id == tranche)
                and (lot.strategy_id == sid or sid == "__account__")
                and lot.shares > 0
            ]
            sellable = [
                lot for lot in matching
                if not config.enforce_t_plus_1 or lot.entry_date < day
            ]
            avail_shares = sum(lot.shares for lot in sellable)
            if avail_shares <= 0:
                reason = "T_PLUS_1_LOCKED" if matching else "NO_POSITION"
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="SELL", requested_shares=req_shares, filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason=reason, carried_from_prior_block=bool(order.get("carried_from_prior_block")),
                ))
                if reason == "T_PLUS_1_LOCKED":
                    pending_sells.append(dict(order, carried_from_prior_block=True))
                continue

            target_sell = min(req_shares, avail_shares)
            if config.block_suspended and _is_suspended(bar):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="SELL", requested_shares=target_sell, filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="SUSPENDED", carried_from_prior_block=bool(order.get("carried_from_prior_block")),
                ))
                pending_sells.append(dict(order, shares=target_sell, carried_from_prior_block=True))
                continue

            model_px = _exec_price_from_bar(bar, config.entry_model)
            if not math.isfinite(model_px):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="SELL", requested_shares=target_sell, filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="MISSING_PRICE", carried_from_prior_block=bool(order.get("carried_from_prior_block")),
                ))
                pending_sells.append(dict(order, shares=target_sell, carried_from_prior_block=True))
                continue

            if config.block_limit_locked and _is_limit_down_locked(bar, model_px):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="SELL", requested_shares=target_sell, filled_shares=0,
                    internal_shares=0, model_price=model_px, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="LIMIT_DOWN_LOCKED", carried_from_prior_block=bool(order.get("carried_from_prior_block")),
                ))
                pending_sells.append(dict(order, shares=target_sell, carried_from_prior_block=True))
                continue

            fill_px = _apply_slippage(model_px, "SELL", config.fixed_slippage_bps)
            internal_sh = min(int(order.get("internal_shares", 0)), target_sell)
            ext_sh = target_sell - internal_sh
            ext_notional = ext_sh * fill_px
            int_notional = internal_sh * model_px
            fee = calc_external_fee(
                ext_notional, "SELL",
                one_way_cost=config.one_way_cost,
                min_commission_cny=config.min_commission_cny,
                sell_stamp_duty_rate=config.sell_stamp_duty_rate,
            )

            # FIFO deduction across sellable lots
            rem = target_sell
            for lot in sellable:
                if rem <= 0:
                    break
                take = min(lot.shares, rem)
                lot.shares -= take
                rem -= take
            lots = [lot for lot in lots if lot.shares > 0]

            cash += ext_notional + int_notional - fee
            sell_notional_day += ext_notional
            fees_day += fee
            fill_rows.append(dict(
                trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                action="SELL", requested_shares=req_shares, filled_shares=ext_sh,
                internal_shares=internal_sh, model_price=model_px, fill_price=fill_px,
                filled_notional=ext_notional, fee_cny=fee, execution_status="FILLED",
                reject_reason="", carried_from_prior_block=bool(order.get("carried_from_prior_block")),
            ))

        for order in buys:
            code = str(order["stock_code"])
            sid = str(order.get("strategy_id") or "default")
            tranche = str(order.get("tranche_id") or f"{sid}:{day.strftime('%Y%m%d')}:{code}")
            req_shares = round_buy_shares(
                float(order["shares"]), code,
                default_lot=config.default_lot_size, star_lot=config.star_lot_size,
            )
            bar = bars_lookup.get((day, code))
            if req_shares <= 0:
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="BUY", requested_shares=int(order["shares"]), filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="LOT_TOO_SMALL", carried_from_prior_block=False,
                ))
                continue

            if config.block_suspended and _is_suspended(bar):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="BUY", requested_shares=req_shares, filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="SUSPENDED", carried_from_prior_block=False,
                ))
                continue

            model_px = _exec_price_from_bar(bar, config.entry_model)
            if not math.isfinite(model_px):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="BUY", requested_shares=req_shares, filled_shares=0,
                    internal_shares=0, model_price=math.nan, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="MISSING_PRICE", carried_from_prior_block=False,
                ))
                continue

            if config.block_limit_locked and _is_limit_up_locked(bar, model_px):
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="BUY", requested_shares=req_shares, filled_shares=0,
                    internal_shares=0, model_price=model_px, fill_price=math.nan,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="LIMIT_UP_LOCKED", carried_from_prior_block=False,
                ))
                continue

            fill_px = _apply_slippage(model_px, "BUY", config.fixed_slippage_bps)
            lot_sz = lot_size_for_symbol(code, config.default_lot_size, config.star_lot_size)
            internal_sh = min(int(order.get("internal_shares", 0)), req_shares)
            ext_sh = req_shares - internal_sh

            # Cash reservation & affordability check (downsize in whole lots if needed)
            while ext_sh > 0:
                ext_notional = ext_sh * fill_px
                int_notional = internal_sh * model_px
                fee = calc_external_fee(
                    ext_notional, "BUY",
                    one_way_cost=config.one_way_cost,
                    min_commission_cny=config.min_commission_cny,
                    sell_stamp_duty_rate=config.sell_stamp_duty_rate,
                )
                if ext_notional + int_notional + fee <= cash + 1e-9:
                    break
                ext_sh -= lot_sz
            if ext_sh <= 0 and internal_sh <= 0:
                fill_rows.append(dict(
                    trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                    action="BUY", requested_shares=req_shares, filled_shares=0,
                    internal_shares=0, model_price=model_px, fill_price=fill_px,
                    filled_notional=0.0, fee_cny=0.0, execution_status="REJECTED",
                    reject_reason="INSUFFICIENT_CASH", carried_from_prior_block=False,
                ))
                continue

            ext_notional = ext_sh * fill_px
            int_notional = internal_sh * model_px
            fee = calc_external_fee(
                ext_notional, "BUY",
                one_way_cost=config.one_way_cost,
                min_commission_cny=config.min_commission_cny,
                sell_stamp_duty_rate=config.sell_stamp_duty_rate,
            )
            cash -= ext_notional + int_notional + fee
            buy_notional_day += ext_notional
            fees_day += fee
            total_new_shares = ext_sh + internal_sh
            avg_entry_px = (ext_notional + int_notional) / total_new_shares
            lots.append(ShadowLot(
                stock_code=code, strategy_id=sid, tranche_id=tranche,
                entry_date=day, shares=total_new_shares,
                entry_price=avg_entry_px, mark_price=float(bar.get("close", fill_px)),
            ))
            fill_rows.append(dict(
                trade_date=day, stock_code=code, strategy_id=sid, tranche_id=tranche,
                action="BUY", requested_shares=req_shares, filled_shares=ext_sh,
                internal_shares=internal_sh, model_price=model_px, fill_price=fill_px,
                filled_notional=ext_notional, fee_cny=fee, execution_status="FILLED",
                reject_reason="", carried_from_prior_block=False,
            ))

        # Mark all active lots to market at close (keep prior mark if suspended with missing close)
        mv = 0.0
        for lot in lots:
            bar = bars_lookup.get((day, lot.stock_code))
            if bar is not None:
                c = float(bar.get("close", math.nan))
                if math.isfinite(c) and c > 0.0:
                    lot.mark_price = c
            lot_mv = lot.shares * lot.mark_price
            mv += lot_mv
            holding_rows.append(dict(
                trade_date=day, stock_code=lot.stock_code, strategy_id=lot.strategy_id,
                tranche_id=lot.tranche_id, entry_date=lot.entry_date, shares=lot.shares,
                entry_price=lot.entry_price, mark_price=lot.mark_price, market_value_cny=lot_mv,
            ))

        equity = cash + mv
        net_return = (equity / opening_equity - 1.0) if opening_equity > 0 else 0.0
        daily_rows.append(dict(
            trade_date=day,
            opening_equity_cny=opening_equity,
            cash_cny=cash,
            holdings_mv_cny=mv,
            equity_cny=equity,
            net_return=net_return,
            buy_notional_cny=buy_notional_day,
            sell_notional_cny=sell_notional_day,
            fees_cny=fees_day,
            invested_weight=mv / equity if equity > 0 else 0.0,
            cash_weight=cash / equity if equity > 0 else 1.0,
            active_lots=len(lots),
            pending_blocked_sells=len(pending_sells),
        ))
        prev_equity = equity

    return dict(daily=daily_rows, fills=fill_rows, holdings=holding_rows)


def recalculate_recorded_book_independent(
    sessions: list[Any],
    *,
    exclude_strategies: set[str] | frozenset[str] = frozenset(),
    tolerance: float = 0.01,
) -> dict[str, Any]:
    """Independently recalculate cash, holdings, fees, equity & return from raw recorded fills & marks.

    Does NOT call `settle_account` or `plan_account`. When `exclude_strategies` is non-empty
    (e.g., removing `research_only` strategies), drops legs belonging to those strategies and
    keeps their budget in cash with zero reallocation, recomputing order-level fees from scratch.
    """
    if not sessions or not sessions[0].netted:
        raise ValueError("independent shadow recalculation requires a netted paper book")

    first_nav = sessions[0].nav.iloc[0]
    cash = float(first_nav["opening_equity_cny"])
    prev_equity = cash
    # Track holdings by (stock_code, strategy_id, tranche_id)
    lots: dict[tuple[str, str, str], dict[str, Any]] = {}
    daily_reconcile: list[dict[str, Any]] = []
    first_divergence: dict[str, Any] | None = None

    for s in sessions:
        cfg = s.meta.get("resolved_config", {})
        primary_id = cfg.get("primary_scenario")
        scenario = next(
            (sc for sc in cfg.get("scenarios", []) if sc.get("scenario_id") == primary_id),
            {},
        )
        exec_contract = s.meta.get("execution_contract", {})
        one_way_cost = float(scenario.get("one_way_cost", 0.0015))
        min_comm = float(scenario.get("min_commission_cny", 5.0))
        stamp_rate = float(scenario.get("sell_stamp_duty_rate", 0.0005))
        slip_bps = float(exec_contract.get("fixed_one_way_slippage_bps", 5.0))

        opening_equity = prev_equity
        buy_notional = 0.0
        sell_notional = 0.0
        fees_total = 0.0
        excluded_fill_legs = 0

        if not s.fills.empty:
            for fill in s.fills.to_dict("records"):
                if str(fill.get("execution_status")) != "FILLED":
                    continue
                code = str(fill["stock_code"])
                action = str(fill["action"]).upper()
                model_px = float(fill["model_entry_price"])
                # Independently verify fill price from model_entry_price + slippage
                expected_fill_px = _apply_slippage(model_px, action, slip_bps)
                recorded_fill_px = float(fill["paper_fill_price"])

                legs = json.loads(fill["strategy_allocations"]) if fill.get("strategy_allocations") else []
                kept_legs = []
                for leg in legs:
                    sid = str(leg["strategy_id"])
                    if sid in exclude_strategies:
                        excluded_fill_legs += 1
                        continue
                    kept_legs.append(leg)

                if not kept_legs:
                    continue

                ext_shares = sum(int(leg.get("shares", 0)) for leg in kept_legs)
                ext_notional = ext_shares * expected_fill_px
                fee = calc_external_fee(
                    ext_notional, action,
                    one_way_cost=one_way_cost,
                    min_commission_cny=min_comm,
                    sell_stamp_duty_rate=stamp_rate,
                )

                if action == "BUY":
                    cash -= ext_notional + fee
                    buy_notional += ext_notional
                elif action == "SELL":
                    cash += ext_notional - fee
                    sell_notional += ext_notional
                fees_total += fee

                # Update lots
                for leg in kept_legs:
                    sid = str(leg["strategy_id"])
                    tranche = str(leg["tranche_id"])
                    leg_act = str(leg["action"]).upper()
                    leg_qty = int(leg.get("shares", 0)) + int(leg.get("internal_shares", 0))
                    key = (code, sid, tranche)
                    if leg_act == "BUY" and leg_qty > 0:
                        if key in lots:
                            lots[key]["shares"] += leg_qty
                        else:
                            lots[key] = dict(
                                stock_code=code, strategy_id=sid, tranche_id=tranche,
                                shares=leg_qty, entry_price=expected_fill_px, mark_price=expected_fill_px,
                            )
                    elif leg_act == "SELL" and leg_qty > 0 and key in lots:
                        lots[key]["shares"] -= leg_qty
                        if lots[key]["shares"] <= 0:
                            del lots[key]

                # Check per-fill price formula drift on unfiltered arm
                if not exclude_strategies and abs(expected_fill_px - recorded_fill_px) > 1e-4 and first_divergence is None:
                    first_divergence = dict(
                        book=s.book, trade_date=str(s.day.date()), layer="fill_price",
                        stock_code=code, field="paper_fill_price",
                        recorded=recorded_fill_px, shadow=expected_fill_px,
                        abs_diff=abs(expected_fill_px - recorded_fill_px),
                        cause="fill_price_slippage_formula_mismatch",
                    )

        # Build close/mark price map from recorded session holdings
        marks: dict[str, float] = {}
        if not s.holdings.empty:
            for h in s.holdings.to_dict("records"):
                mp = float(h["mark_price"])
                if math.isfinite(mp) and mp > 0:
                    marks[str(h["stock_code"])] = mp

        mv = 0.0
        for lot in lots.values():
            if lot["stock_code"] in marks:
                lot["mark_price"] = marks[lot["stock_code"]]
            mv += lot["shares"] * lot["mark_price"]

        equity = cash + mv
        net_return = (equity / opening_equity - 1.0) if opening_equity > 0 else 0.0

        rec = s.nav.iloc[0]
        rec_cash = float(rec["cash_cny"])
        rec_eq = float(rec["equity_cny"])
        rec_buy = float(rec["buy_notional_cny"])
        rec_sell = float(rec["sell_notional_cny"])
        rec_fee = float(rec["fees_cny"])
        rec_ret = float(rec["net_return"])

        # Compare holdings set
        shadow_holdings_set = sorted(
            (lot["stock_code"], lot["strategy_id"], lot["tranche_id"], int(lot["shares"]))
            for lot in lots.values() if lot["shares"] > 0
        )
        rec_holdings_set = (
            sorted(
                (str(h["stock_code"]), str(h["strategy_id"]), str(h["tranche_id"]), int(h["shares"]))
                for h in s.holdings.to_dict("records")
            )
            if not s.holdings.empty
            else []
        )
        holdings_match = shadow_holdings_set == rec_holdings_set

        gaps = dict(
            cash_cny=abs(cash - rec_cash),
            equity_cny=abs(equity - rec_eq),
            buy_notional_cny=abs(buy_notional - rec_buy),
            sell_notional_cny=abs(sell_notional - rec_sell),
            fees_cny=abs(fees_total - rec_fee),
            net_return=abs(net_return - rec_ret),
        )
        passed = (
            holdings_match
            and gaps["cash_cny"] <= tolerance
            and gaps["equity_cny"] <= tolerance
            and gaps["buy_notional_cny"] <= tolerance
            and gaps["sell_notional_cny"] <= tolerance
            and gaps["fees_cny"] <= tolerance
            and gaps["net_return"] <= 1e-6
        )

        if not exclude_strategies and not passed and first_divergence is None:
            for field_name, gap_val in gaps.items():
                lim = 1e-6 if field_name == "net_return" else tolerance
                if gap_val > lim:
                    first_divergence = dict(
                        book=s.book, trade_date=str(s.day.date()), layer="daily_accounting",
                        stock_code="", field=field_name,
                        recorded=float(rec[field_name]),
                        shadow=dict(
                            cash_cny=cash, equity_cny=equity, buy_notional_cny=buy_notional,
                            sell_notional_cny=sell_notional, fees_cny=fees_total, net_return=net_return,
                        )[field_name],
                        abs_diff=gap_val,
                        cause="independent_shadow_accounting_mismatch",
                    )
                    break
            if first_divergence is None and not holdings_match:
                first_divergence = dict(
                    book=s.book, trade_date=str(s.day.date()), layer="holdings",
                    stock_code="", field="holdings_lots",
                    recorded=len(rec_holdings_set), shadow=len(shadow_holdings_set),
                    abs_diff=abs(len(rec_holdings_set) - len(shadow_holdings_set)),
                    cause="holdings_lot_mismatch",
                )

        daily_reconcile.append(dict(
            book=s.book,
            trade_date=str(s.day.date()),
            arm="remove_research_only_cash" if exclude_strategies else "original_research_control",
            shadow_cash_cny=cash,
            recorded_cash_cny=rec_cash,
            abs_gap_cash_cny=gaps["cash_cny"],
            shadow_mv_cny=mv,
            shadow_equity_cny=equity,
            recorded_equity_cny=rec_eq,
            abs_gap_equity_cny=gaps["equity_cny"],
            shadow_net_return=net_return,
            recorded_net_return=rec_ret,
            abs_gap_net_return=gaps["net_return"],
            shadow_buy_notional_cny=buy_notional,
            recorded_buy_notional_cny=rec_buy,
            shadow_sell_notional_cny=sell_notional,
            recorded_sell_notional_cny=rec_sell,
            shadow_fees_cny=fees_total,
            recorded_fees_cny=rec_fee,
            abs_gap_fees_cny=gaps["fees_cny"],
            invested_weight=mv / equity if equity > 0 else 0.0,
            cash_weight=cash / equity if equity > 0 else 1.0,
            holdings_count=len(shadow_holdings_set),
            holdings_match=holdings_match,
            excluded_fill_legs=excluded_fill_legs,
            passed=passed,
        ))
        prev_equity = equity

    return dict(
        daily=daily_reconcile,
        first_divergence=first_divergence,
        all_passed=all(r["passed"] for r in daily_reconcile),
        ending_equity_cny=prev_equity,
        ending_cash_cny=cash,
        ending_lots=list(lots.values()),
    )
