"""Daily net executions for a fresh, long-only paper account."""
from __future__ import annotations

from dataclasses import replace
import json
import math

import numpy as np
import pandas as pd

from short_alpha_admission.config.runtime import PortfolioRiskConfig
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.execution.sizing import round_single_entry_shares, whole_shares
from short_alpha_admission.paper.rebalance import plan_netted_delta_orders

POSITION_COLUMNS = [
    "stock_code", "strategy_id", "strategy_version", "tranche_id", "signal_date",
    "entry_date", "hold_days", "day_index", "shares", "entry_price", "mark_price",
    "peak_close", "capital_base_cny", "exit_due", "exit_reason", "industry",
    "stop_loss_pct", "trailing_stop_pct",
]


def _allocate_fee(total_fee: float, weights: list[float]) -> list[float]:
    """Allocate order-level commission exactly across legs so sum(fees) == total_fee."""
    if not weights:
        return []
    if not math.isfinite(total_fee) or total_fee <= 0.0:
        return [0.0] * len(weights)
    clean_w = [float(w) if (w is not None and math.isfinite(float(w)) and float(w) > 0.0) else 0.0 for w in weights]
    total_w = float(sum(clean_w))
    if not math.isfinite(total_w) or total_w <= 0.0:
        return [0.0] * len(weights)
    out = [total_fee * (w / total_w) for w in clean_w]
    residual = total_fee - sum(out)
    max_idx = max(range(len(clean_w)), key=lambda i: clean_w[i])
    out[max_idx] += residual
    return out


def plan_account(
    targets: pd.DataFrame, holdings: pd.DataFrame, prices: pd.DataFrame | dict | None,
    *, equity: float, signal_date: str, entry_date: pd.Timestamp,
    block_b_share: bool, block_star_board: bool,
    min_order_notional_cny: float | None = None,
    unsellable_codes: set[str] | None = None,
) -> pd.DataFrame:
    stopped_codes = (
        set(
            holdings.loc[
                holdings["exit_due"].eq(True)
                & holdings["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"}),
                "stock_code",
            ].dropna().astype(str)
        )
        if (not holdings.empty and "exit_reason" in holdings.columns)
        else set()
    )
    active_targets = (
        targets[~targets["stock_code"].astype(str).isin(stopped_codes)]
        if (stopped_codes and not targets.empty)
        else targets
    )
    surviving = holdings[~holdings["exit_due"]] if not holdings.empty else holdings
    desired = pd.concat([
        active_targets,
        surviving[["stock_code", "industry", "portfolio_weight"]].rename(
            columns={"portfolio_weight": "feasible_weight"},
        ) if not surviving.empty else pd.DataFrame(),
    ], ignore_index=True)
    orders = plan_netted_delta_orders(
        desired, holdings, capital_base_cny=equity, reference_prices=prices,
        signal_date=signal_date, planned_entry_date=entry_date,
        block_b_share=block_b_share, block_star_board=block_star_board,
        min_order_notional_cny=min_order_notional_cny,
        unsellable_codes=unsellable_codes,
    )
    if orders.empty:
        return orders
    survivors = surviving.groupby("stock_code")["shares"].sum() if not surviving.empty else {}
    orders["add_shares"] = (
        orders["target_shares"].sub(orders["stock_code"].map(survivors).fillna(0))
        .fillna(0).clip(lower=0).astype(int)
    )
    planned_codes = set(active_targets["stock_code"]) if not active_targets.empty else set()
    orders.loc[
        ~orders["stock_code"].isin(planned_codes)
        | orders["action"].eq("BLOCKED")
        | orders["reason"].isin({"BELOW_MIN_ORDER_NOTIONAL", "UNSELLABLE_LOCKED"}),
        "add_shares",
    ] = 0
    orders["liquidate"] = orders["action"].eq("SELL") & orders["target_shares"].eq(0)
    return orders


def _allocate(shares: int, weights: pd.Series) -> list[int]:
    """Allocate integer shares by largest remainder, in persisted row order."""
    if shares <= 0 or weights.empty:
        return [0] * len(weights)
    raw = pd.to_numeric(weights, errors="coerce").to_numpy(dtype=float)
    clean = np.where(np.isfinite(raw) & (raw > 0.0), raw, 0.0)
    total_w = float(clean.sum())
    if not math.isfinite(total_w) or total_w <= 0.0:
        return [0] * len(weights)
    exact = clean * (shares / total_w)
    result = np.floor(exact).astype(int)
    remainder = shares - int(result.sum())
    if remainder > 0:
        result[np.argsort(-(exact - result), kind="stable")[:remainder]] += 1
    return result.tolist()


def _buy_headroom(
    holdings: pd.DataFrame, fills: list[dict], risk: PortfolioRiskConfig,
    *, equity: float, stock_code: str, industry: str, sleeve_budgets: dict[str, float],
    buyers: pd.DataFrame, exits: pd.DataFrame, internal: int, execution_price: float,
) -> float:
    columns = ["stock_code", "industry", "shares", "mark_price", "strategy_id"]
    lots = holdings[columns]
    if fills:
        opened = pd.DataFrame(fills)
        # A previously simulated fill on this date can be valued at its
        # execution price. Today's closing mark is only used for accounting.
        lots = pd.concat([lots, opened.assign(mark_price=opened["entry_price"])[columns]], ignore_index=True)
    exposure = pd.to_numeric(lots["shares"], errors="coerce") * pd.to_numeric(lots["mark_price"], errors="coerce")
    if not exposure.empty and (~np.isfinite(exposure)).any():
        return 0.0
    constraints = [
        equity * risk.max_total_weight - exposure.sum(),
        equity * risk.max_single_name_weight - exposure[lots["stock_code"].eq(stock_code)].sum(),
    ]
    if risk.max_industry_weight is not None:
        norm_ind = str(industry).strip() if (industry is not None and pd.notna(industry) and str(industry).strip()) else "UNCLASSIFIED"
        lot_inds = lots["industry"].fillna("UNCLASSIFIED").astype(str).str.strip().replace("", "UNCLASSIFIED")
        constraints.append(equity * risk.max_industry_weight - exposure[lot_inds.eq(norm_ind)].sum())
    if sleeve_budgets and not buyers.empty:
        sleeve_use = exposure.groupby(lots["strategy_id"]).sum().to_dict()
        remaining = internal
        for lot in exits.itertuples(index=False):
            shares = min(remaining, lot.shares)
            if not shares:
                break
            sleeve_use[lot.strategy_id] -= shares * lot.mark_price
            remaining -= shares
        shares = _allocate(internal, buyers["feasible_portfolio_weight"])
        for buyer, quantity in zip(buyers.itertuples(index=False), shares):
            sleeve_use[buyer.strategy_id] = sleeve_use.get(buyer.strategy_id, 0.0) + quantity * execution_price
        fractions = pd.to_numeric(
            buyers.groupby("strategy_id")["feasible_portfolio_weight"].sum(),
            errors="coerce",
        ).fillna(0.0).clip(lower=0.0)
        frac_total = float(fractions.sum())
        if math.isfinite(frac_total) and frac_total > 0.0:
            fractions = fractions / frac_total
            constraints.extend(
                (equity * sleeve_budgets.get(sid, 0.0) - sleeve_use.get(sid, 0.0)) / fraction
                for sid, fraction in fractions.items() if math.isfinite(fraction) and fraction > 0.0
            )
    if any(not math.isfinite(float(c)) for c in constraints):
        return 0.0
    return max(0.0, min(constraints))


def settle_account(
    orders: pd.DataFrame,
    allocations: pd.DataFrame,
    prior: pd.DataFrame,
    prices: pd.DataFrame,
    calendar: pd.DataFrame,
    config: ExecutionConfig,
    *,
    date: str,
    cash: float,
    risk: PortfolioRiskConfig | None = None,
    sleeve_budgets: dict[str, float] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Execute frozen account share deltas and mark the resulting holdings to market."""
    today = pd.Timestamp(date)
    marks = prices.loc[prices["trade_date"].eq(today)].set_index("stock_code") if not prices.empty else prices
    if "close" in marks:
        marks = marks[pd.to_numeric(marks["close"], errors="coerce").gt(0)]
    holdings = prior.reindex(columns=POSITION_COLUMNS).copy()
    holdings["exit_reason"] = holdings["exit_reason"].astype("object").fillna("").astype(str)
    if not math.isfinite(float(cash)):
        raise ValueError("opening account cash must be finite")
    opening_equity = cash + float((holdings["shares"] * holdings["mark_price"]).sum())
    if not math.isfinite(opening_equity) or opening_equity <= 0:
        raise ValueError("opening account equity must be positive")
    holdings["day_index"] = holdings["day_index"] + 1
    holdings["close"] = holdings["stock_code"].map(marks["close"] if "close" in marks else {}).fillna(
        holdings["mark_price"],
    )
    holdings["capital_base_cny"] = pd.to_numeric(holdings["capital_base_cny"])
    has_pct = "pct_change" in marks.columns if not marks.empty else False
    pct_lookup = pd.to_numeric(marks["pct_change"], errors="coerce") if has_pct else pd.Series(dtype=float)
    has_adj = "adj_factor" in marks.columns if not marks.empty else False
    adj_lookup = pd.to_numeric(marks["adj_factor"], errors="coerce") if has_adj else pd.Series(dtype=float)
    has_split_col = "split_ratio" in marks.columns if not marks.empty else False
    split_lookup = pd.to_numeric(marks["split_ratio"], errors="coerce") if has_split_col else pd.Series(dtype=float)
    prev_adj_by_code: dict[str, float] = {}
    if has_adj and not prices.empty and "adj_factor" in prices.columns:
        prior_bars = prices.loc[prices["trade_date"].lt(today)].sort_values("trade_date")
        if not prior_bars.empty:
            last_adj = pd.to_numeric(prior_bars.groupby("stock_code")["adj_factor"].last(), errors="coerce")
            prev_adj_by_code = {str(k): float(v) for k, v in last_adj.items() if np.isfinite(v) and v > 0}
    prior_adj_col = pd.to_numeric(prior["adj_factor"], errors="coerce") if "adj_factor" in prior.columns else None
    flows: list[dict] = []
    split_ratios: dict[str, float] = {}
    split_orig_shares: dict[str, int] = {}
    for idx, row in holdings.iterrows():
        mark_p = float(row["mark_price"])
        close_p = float(row["close"])
        orig_shares = int(row["shares"])
        effective_close = close_p
        scode = str(row["stock_code"])
        adj_ret = math.nan
        explicit_split = (
            float(split_lookup.at[scode])
            if (has_split_col and scode in split_lookup.index)
            else math.nan
        )
        used_pct_fallback = False
        if has_adj and scode in adj_lookup.index and mark_p > 0 and close_p > 0:
            cur_adj = float(adj_lookup.at[scode])
            prev_adj = prev_adj_by_code.get(scode, math.nan)
            if not np.isfinite(prev_adj) and prior_adj_col is not None and idx in prior_adj_col.index:
                prev_adj = float(prior_adj_col.at[idx])
            if np.isfinite(cur_adj) and cur_adj > 0 and np.isfinite(prev_adj) and prev_adj > 0:
                adj_ret = (close_p * cur_adj) / (mark_p * prev_adj) - 1.0
        if not np.isfinite(adj_ret) and has_pct and scode in pct_lookup.index and mark_p > 0 and close_p > 0:
            pct_val = float(pct_lookup.at[scode])
            if np.isfinite(pct_val):
                adj_ret = pct_val / 100.0
                used_pct_fallback = True
        has_explicit_split = np.isfinite(explicit_split) and explicit_split > 0.0 and abs(explicit_split - 1.0) > 1e-6
        drift_tol = 5e-4 if used_pct_fallback else 1e-4
        if np.isfinite(adj_ret) and mark_p > 0 and close_p > 0:
            raw_ret = close_p / mark_p - 1.0
            if abs(raw_ret - adj_ret) > drift_tol or has_explicit_split:
                candidate_eff = mark_p * (1.0 + adj_ret)
                if np.isfinite(candidate_eff) and candidate_eff > 0:
                    effective_close = candidate_eff
                    corp_factor = close_p / effective_close
                    ratio = explicit_split if has_explicit_split else (effective_close / close_p)
                    is_split = has_explicit_split or ratio >= 1.18 or (0.0 < ratio <= 0.85)
                    if is_split and np.isfinite(ratio) and ratio > 0.0:
                        if ratio >= 1.0:
                            new_shares = max(orig_shares, int(round(orig_shares * ratio)))
                        else:
                            new_shares = max(0, int(round(orig_shares * ratio)))
                        residual_cash = orig_shares * effective_close - new_shares * close_p
                        holdings.at[idx, "shares"] = new_shares
                        cash += residual_cash
                        split_ratios[scode] = ratio
                        split_orig_shares[scode] = split_orig_shares.get(scode, 0) + orig_shares
                    else:
                        # Cash dividend: credit per-share cash payout directly to cash.
                        corp_cash = orig_shares * (effective_close - close_p)
                        cash += corp_cash
                    holdings.at[idx, "entry_price"] = float(row["entry_price"]) * corp_factor
                    holdings.at[idx, "peak_close"] = float(row["peak_close"]) * corp_factor
        flows.append({
            "strategy_id": row["strategy_id"], "strategy_version": row["strategy_version"],
            "capital_base_cny": row["capital_base_cny"],
            "gross": orig_shares * (effective_close - mark_p),
            "entry_fee": 0.0, "exit_fee": 0.0, "buy": 0.0, "sell": 0.0,
        })

    executions = []
    ready = orders[orders["action"].isin(["BUY", "SELL"])].copy() if not orders.empty else orders
    if split_ratios and not ready.empty:
        # On ex-date, SZSE bonus/transfer shares list on R+1 (sellable same day), while
        # SSE bonus/transfer shares list on R+2 (not sellable until the next trading day).
        for ridx, orow in ready.iterrows():
            scode = str(orow["stock_code"])
            if orow["action"] == "SELL" and scode in split_ratios:
                if scode.startswith("sh.") and split_ratios[scode] >= 1.0:
                    orig_cap = int(split_orig_shares.get(scode, 0))
                    if orig_cap > 0:
                        ready.at[ridx, "order_shares"] = min(int(orow["order_shares"]), orig_cap)
                elif bool(orow.get("liquidate", False)):
                    ex_shares = int(holdings.loc[holdings["stock_code"].eq(scode) & holdings["exit_due"].eq(True), "shares"].sum())
                    if ex_shares > 0:
                        ready.at[ridx, "order_shares"] = ex_shares
                else:
                    held = int(holdings.loc[holdings["stock_code"].eq(scode), "shares"].sum())
                    raw_os = float(orow["order_shares"])
                    sr = split_ratios[scode]
                    scaled = (
                        min(held, int(round(raw_os * sr)))
                        if (math.isfinite(raw_os) and raw_os > 0.0 and math.isfinite(sr) and sr > 0.0)
                        else 0
                    )
                    if scaled > 0:
                        ready.at[ridx, "order_shares"] = scaled
    # Sales release cash before the proportional allocation of cash to buys.
    for action in ("SELL", "BUY"):
        if ready.empty:
            break
        batch = ready[ready["action"].eq(action)].copy()
        if batch.empty:
            continue
        is_sell = action == "SELL"
        batch["strategy_id"] = "__account__"
        batch["strategy_version"] = "v1"
        batch["side"] = "short" if is_sell else "long"
        batch["hold_days"] = 1
        if not is_sell and not allocations.empty:
            if "max_open_gap_up" in allocations:
                threshold = pd.to_numeric(allocations["max_open_gap_up"], errors="coerce")
                if "tradeability" in allocations:
                    threshold = threshold.where(allocations["tradeability"].ne("C"), threshold * 0.6)
                batch["max_open_gap_up"] = batch["stock_code"].map(threshold.groupby(allocations["stock_code"]).min())
            if "gap_reject" in allocations:
                batch["gap_reject"] = batch["stock_code"].map(allocations.groupby("stock_code")["gap_reject"].any())
        # delta sizing is frozen. The execution model uses the recorded share count
        # and only applies the settlement day's market and liquidity constraints.
        exec_cfg = (
            replace(config, block_static_st=False, block_b_share=False, block_star_board=False, block_bj_board=False,
                    min_amount_cny=0.0, max_open_gap=0.999999)
            if is_sell else config
        )
        executed = apply_execution(batch, prices, exec_cfg, calendar=calendar)
        executed["action"] = action
        executed = executed.sort_values("stock_code")
        executions.extend(executed.to_dict("records"))

    by_stock = {str(row["stock_code"]): row for row in executions}
    attribution = []
    external_buy = external_sell = entry_fees = exit_fees = 0.0
    new_lots: list[dict[str, object]] = []

    for order in orders.sort_values("action", ascending=False, kind="stable").itertuples(index=False) if not orders.empty else ():
        code = str(order.stock_code)
        current = holdings[holdings["stock_code"].eq(code)]
        exits = current[current["exit_due"].eq(True)].copy()
        if not exits.empty:
            exits["_is_stop_exit"] = exits["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"})
            exits = exits.sort_values(
                ["_is_stop_exit", "entry_date", "tranche_id"],
                ascending=[False, True, True],
                kind="stable",
            ).drop(columns=["_is_stop_exit"])
        transferable_exits = exits[
            ~exits["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"})
        ]
        buyers = allocations[allocations["stock_code"].eq(code)] if not allocations.empty else allocations
        requested_buy = int(getattr(order, "add_shares", 0))
        requested_exit = int(exits["shares"].sum())
        internal = min(requested_buy, int(transferable_exits["shares"].sum()))
        executed = by_stock.get(code, {})
        close = float(marks.at[code, "close"]) if code in marks.index else math.nan
        can_enter = bool(executed.get("can_enter", False))
        model_price = float(executed.get("entry_price", math.nan))
        if not can_enter and internal and not executed and code in marks.index:
            bar = marks.loc[code]
            price_col = {"next_open": "open", "next_vwap": "vwap", "next_close": "close"}[config.entry_model]
            model_price = float(bar.get(price_col, math.nan))
            limit = float(bar.get("down_limit", math.nan))
            down_locked = np.isfinite(limit) and model_price <= limit + 0.005
            if not (model_price > 0 and float(bar.get("volume", 0.0)) > 0 and not down_locked):
                internal = 0
            if bool(bar.get("is_st_static", False)):
                internal = 0
        elif not can_enter:
            internal = 0
        if not (np.isfinite(model_price) and model_price > 0 and np.isfinite(close) and close > 0):
            internal = 0
            can_enter = False
        buy_fill = sell_fill = 0
        capacity_reason = ""
        fallback_sell = None
        if order.action == "BUY" and not can_enter and requested_exit > 0:
            raw_tw = getattr(order, "target_weight", 0.0)
            tw_num = pd.to_numeric(raw_tw, errors="coerce")
            safe_tw = float(tw_num) if (pd.notna(tw_num) and math.isfinite(float(tw_num))) else 0.0
            raw_td = getattr(order, "tranche_divisor", 1)
            td_num = pd.to_numeric(raw_td, errors="coerce")
            safe_td = max(1, int(td_num)) if (pd.notna(td_num) and math.isfinite(float(td_num))) else 1
            sell_batch = pd.DataFrame([{
                "stock_code": code,
                "action": "SELL",
                "liquidate": True,
                "signal_date": order.signal_date,
                "order_shares": requested_exit,
                "target_weight": safe_tw,
                "tranche_divisor": safe_td,
                "strategy_id": "__account__",
                "strategy_version": "v1",
                "side": "short",
                "hold_days": 1,
            }])
            sell_exec_cfg = replace(
                config,
                block_static_st=False,
                block_b_share=False,
                block_star_board=False,
                block_bj_board=False,
                min_amount_cny=0.0,
                max_open_gap=0.999999,
            )
            sell_res = apply_execution(sell_batch, prices, sell_exec_cfg, calendar=calendar)
            if not sell_res.empty:
                fallback_sell = sell_res.iloc[0].to_dict()
                if bool(fallback_sell.get("can_enter", False)):
                    fb_price = float(fallback_sell.get("entry_price", math.nan))
                    if np.isfinite(fb_price) and fb_price > 0 and np.isfinite(close) and close > 0:
                        model_price = fb_price
                        sell_fill = min(int(fallback_sell["filled_shares"]), requested_exit)
        if can_enter:
            filled = int(executed["filled_shares"])
            if order.action == "SELL":
                sell_fill = min(filled, requested_exit - internal)
            elif order.action == "BUY":
                buy_price = model_price * (1.0 + config.fixed_slippage_bps / 10_000)
                min_comm = float(config.min_commission_cny)
                cash_for_prop = max(0.0, cash) / (buy_price * (1.0 + config.one_way_cost))
                cash_for_min = max(0.0, cash - min_comm) / buy_price
                affordable = whole_shares(min(cash_for_prop, cash_for_min))
                notional = affordable * buy_price
                payable = notional + max(min_comm, notional * config.one_way_cost)
                if payable > math.nextafter(cash, math.inf):
                    affordable = max(0, affordable - 1)
                if affordable < filled:
                    capacity_reason = "INSUFFICIENT_CASH"
                    filled = affordable
                if risk is not None:
                    headroom = _buy_headroom(
                        holdings, new_lots, risk, equity=opening_equity, stock_code=code, industry=order.industry,
                        sleeve_budgets=sleeve_budgets or {}, buyers=buyers, exits=transferable_exits, internal=internal,
                        execution_price=model_price,
                    )
                    allowed = whole_shares(headroom / buy_price)
                    if allowed < filled:
                        capacity_reason = "ACCOUNT_RISK_LIMIT"
                        filled = allowed
                buy_fill = round_single_entry_shares(filled, code, lot_size=config.lot_size)

        sell_price = model_price * (1.0 - config.fixed_slippage_bps / 10_000)
        buy_price = model_price * (1.0 + config.fixed_slippage_bps / 10_000)

        left_external = sell_fill
        left_internal = internal
        legs: list[dict] = []
        exit_plan: list[tuple[int, pd.Series, int, int, float]] = []
        for idx, lot in exits.iterrows():
            sold = min(int(lot["shares"]), left_external)
            is_stop = str(lot.get("exit_reason", "")) in {"STOP_LOSS", "TRAILING_STOP"}
            transferred = 0 if is_stop else min(int(lot["shares"]) - sold, left_internal)
            if sold + transferred == 0:
                continue
            value = sold * sell_price if sold else 0.0
            exit_plan.append((idx, lot, sold, transferred, value))
            left_external -= sold
            left_internal -= transferred
        total_sell_val = sum(item[4] for item in exit_plan)
        order_sell_fee = (
            max(total_sell_val * config.one_way_cost, float(config.min_commission_cny))
            + total_sell_val * float(config.sell_stamp_duty_rate)
            if total_sell_val > 0.0
            else 0.0
        )
        sell_leg_fees = _allocate_fee(order_sell_fee, [item[4] for item in exit_plan])
        for (idx, lot, sold, transferred, value), cost in zip(exit_plan, sell_leg_fees):
            gross = sold * (sell_price - close) if sold else 0.0
            gross += transferred * (model_price - close)
            legs.append({
                "action": "SELL", "strategy_id": lot["strategy_id"], "tranche_id": lot["tranche_id"],
                "shares": sold, "internal_shares": transferred, "fee_cny": cost,
            })
            flows.append({
                **lot[["strategy_id", "strategy_version", "capital_base_cny"]].to_dict(),
                "gross": gross, "entry_fee": 0.0, "exit_fee": cost, "buy": 0.0, "sell": value,
            })
            holdings.at[idx, "shares"] -= sold + transferred
            cash += value - cost
            external_sell += value
            exit_fees += cost

        actual_internal = internal - left_internal
        if left_internal != 0:
            raise RuntimeError(
                f"internal transfer accounting mismatch for {code}: requested={internal}, unconsumed={left_internal}"
            )
        weights = buyers["feasible_portfolio_weight"] if not buyers.empty else pd.Series(dtype=float)
        if actual_internal + buy_fill and weights.empty:
            raise ValueError(f"account order has no strategy allocation: {code}")
        total_pieces = _allocate(actual_internal + buy_fill, weights)
        external_pieces = _allocate(buy_fill, pd.Series(total_pieces, dtype=float))
        buy_plan: list[tuple[pd.Series, int, int, float]] = []
        for (_, buyer), quantity, bought in zip(buyers.iterrows(), total_pieces, external_pieces):
            if not quantity:
                continue
            value = bought * buy_price if bought else 0.0
            buy_plan.append((buyer, quantity, bought, value))
        total_buy_val = sum(item[3] for item in buy_plan)
        order_buy_fee = (
            max(total_buy_val * config.one_way_cost, float(config.min_commission_cny))
            if total_buy_val > 0.0
            else 0.0
        )
        buy_leg_fees = _allocate_fee(order_buy_fee, [item[3] for item in buy_plan])
        for (buyer, quantity, bought, value), cost in zip(buy_plan, buy_leg_fees):
            transferred = quantity - bought
            legs.append({
                "action": "BUY", "strategy_id": buyer["strategy_id"], "tranche_id": buyer["tranche_id"],
                "shares": bought, "internal_shares": transferred, "fee_cny": cost,
            })
            basis = (value + transferred * model_price) / quantity
            flows.append({
                **buyer[["strategy_id", "strategy_version", "capital_base_cny"]].to_dict(),
                "gross": close * quantity - basis * quantity,
                "entry_fee": cost, "exit_fee": 0.0, "buy": value, "sell": 0.0,
            })
            new_lots.append({
                **buyer.reindex(POSITION_COLUMNS).to_dict(),
                "entry_date": today, "entry_price": basis, "mark_price": close,
                "day_index": 0, "shares": quantity, "peak_close": max(close, basis),
                "exit_due": False, "exit_reason": "",
            })
            cash -= value + cost
            external_buy += value
            entry_fees += cost

        if order.action in ("BUY", "SELL") or actual_internal or sell_fill:
            fill = buy_fill + sell_fill
            original_shares = int(order.order_shares) if pd.notna(order.order_shares) else 0
            original_notional = float(order.order_notional)
            # Keep one attribution row per code. A replacement sale is a different
            # request from the rejected net buy. Split-adjusted sales also need
            # both numerator and denominator in execution-day shares.
            replacement = fallback_sell is not None and sell_fill > 0
            effective = fallback_sell if (fallback_sell is not None and sell_fill > 0) else executed
            effective_action = "SELL" if replacement else order.action
            requested = original_shares
            requested_notional = original_notional
            if replacement or (order.action == "SELL" and code in split_ratios):
                requested = int(effective["order_shares"])
                if np.isfinite(model_price) and model_price > 0:
                    requested_notional = requested * model_price
            reason = str(effective.get("reject_reason", ""))
            if requested > fill and not reason:
                reason = capacity_reason or "CAPACITY"
            attribution.append({
                "strategy_id": "__account__", "strategy_version": "v1",
                "stock_code": code, "signal_date": order.signal_date, "scheduled_entry_date": today,
                "entry_date": today, "action": effective_action, "requested_shares": requested,
                "original_action": order.action, "original_requested_shares": original_shares,
                "original_requested_notional": original_notional,
                "original_reject_reason": str(executed.get("reject_reason", "")) if replacement else reason,
                "fallback_sell_reject_reason": reason if replacement else str((fallback_sell or {}).get("reject_reason", "")),
                "filled_shares": fill, "internal_shares": actual_internal, "model_entry_price": model_price,
                "paper_fill_price": buy_price if effective_action == "BUY" else sell_price,
                "filled_notional": (total_buy_val if buy_fill else total_sell_val if sell_fill else 0.0),
                "requested_notional": requested_notional,
                "fill_ratio": fill / requested if requested else np.nan,
                "slippage_bps": 2 * config.fixed_slippage_bps if fill > 0 else 0.0,
                "strategy_allocations": json.dumps(legs, ensure_ascii=False, allow_nan=False),
                "fee_cny": order_buy_fee if buy_fill else order_sell_fee if sell_fill else 0.0,
                "can_enter": fill > 0, "reject_reason": reason,
                "execution_status": (
                    "INTERNAL_TRANSFER" if not requested else "REJECTED" if not fill
                    else "PARTIAL" if fill < requested else "FILLED"
                ),
            })

    holdings["mark_price"] = pd.to_numeric(holdings.pop("close"), errors="raise").astype(float)
    kept_holdings = holdings[holdings["shares"].gt(0)]
    new_lots_df = pd.DataFrame(new_lots)
    non_empty_parts = [part for part in (kept_holdings, new_lots_df) if not part.empty]
    holdings = pd.concat(non_empty_parts, ignore_index=True) if non_empty_parts else kept_holdings.copy()
    holdings["peak_close"] = holdings[["peak_close", "mark_price"]].max(axis=1)
    lot_sl = pd.to_numeric(holdings.get("stop_loss_pct"), errors="coerce").fillna(config.stop_loss_pct)
    lot_ts = pd.to_numeric(holdings.get("trailing_stop_pct"), errors="coerce").fillna(config.trailing_stop_pct)
    holdings["stop_loss_pct"] = lot_sl
    holdings["trailing_stop_pct"] = lot_ts
    prev_due = holdings["exit_due"].eq(True)
    prev_reason = holdings.get("exit_reason", pd.Series("", index=holdings.index)).fillna("").astype(str)
    time_exit = (holdings["day_index"] + 1).ge((holdings["hold_days"] - 1).clip(lower=1))
    sl_exit = lot_sl.gt(0) & holdings["mark_price"].le(holdings["entry_price"] * (1.0 - lot_sl))
    ts_exit = lot_ts.gt(0) & holdings["mark_price"].le(holdings["peak_close"] * (1.0 - lot_ts))
    holdings["exit_due"] = prev_due | time_exit | sl_exit | ts_exit
    holdings["exit_reason"] = np.where(
        prev_due & prev_reason.ne(""),
        prev_reason,
        np.where(
            sl_exit,
            "STOP_LOSS",
            np.where(ts_exit, "TRAILING_STOP", np.where(time_exit, "HOLD_EXPIRY", "")),
        ),
    )
    holdings["trade_date"] = today
    holdings["exit_date"] = pd.NaT
    holdings["filled_notional"] = holdings["shares"] * holdings["mark_price"]
    h_cap = pd.to_numeric(holdings["capital_base_cny"], errors="coerce")
    holdings["weight"] = holdings["filled_notional"].div(h_cap.where(h_cap > 0.0)).fillna(0.0)
    holdings["scenario_id"] = config.scenario_id

    if -1e-6 <= cash < 0:
        cash = 0.0
    equity = cash + float(holdings["filled_notional"].sum())
    if not math.isfinite(cash) or cash < -1e-6 or holdings["shares"].lt(0).any():
        raise RuntimeError("account settlement would leave negative cash or shares")
    strategy = pd.DataFrame(flows)
    if not strategy.empty:
        strategy = strategy.groupby(["strategy_id", "strategy_version", "capital_base_cny"], as_index=False).sum()
        strategy["trade_date"] = today
        strategy["scenario_id"] = config.scenario_id
        s_cap = pd.to_numeric(strategy["capital_base_cny"], errors="coerce").where(
            pd.to_numeric(strategy["capital_base_cny"], errors="coerce") > 0.0
        )
        strategy["gross_return"] = strategy["gross"].div(s_cap).fillna(0.0)
        strategy["entry_cost_return"] = strategy["entry_fee"].div(s_cap).fillna(0.0)
        strategy["exit_cost_return"] = strategy["exit_fee"].div(s_cap).fillna(0.0)
        net_cny = strategy["gross"] - strategy["entry_fee"] - strategy["exit_fee"]
        strategy["net_return"] = net_cny.div(s_cap).fillna(0.0)
        strategy["portfolio_contribution"] = (net_cny / opening_equity) if opening_equity > 0.0 else 0.0
        strategy["measurement_scope"] = "portfolio"
        strategy["filled_notional"] = strategy["buy"]
        strategy["exit_filled_notional"] = strategy["sell"]
        strategy["capital_usage"] = strategy["strategy_id"].map(holdings.groupby("strategy_id")["weight"].sum()).fillna(0.0)
        if not np.isclose(float(net_cny.sum()), equity - opening_equity, rtol=1e-9, atol=1e-6):
            raise RuntimeError("account equity and attributed net PnL did not reconcile")
    post_fill_total_weight = float(holdings["filled_notional"].sum() / equity) if equity > 0.0 else 0.0
    post_fill_max_single_weight = (
        float(holdings.groupby("stock_code")["filled_notional"].sum().max() / equity)
        if (equity > 0.0 and not holdings.empty)
        else 0.0
    )
    post_fill_risk_breaches: list[str] = []
    if risk is not None and equity > 0.0 and not holdings.empty:
        if risk.max_total_weight is not None and post_fill_total_weight > float(risk.max_total_weight) + 1e-6:
            post_fill_risk_breaches.append(
                f"TOTAL_WEIGHT:{post_fill_total_weight:.4f}>{float(risk.max_total_weight):.4f}"
            )
        if (
            risk.max_single_name_weight is not None
            and post_fill_max_single_weight > float(risk.max_single_name_weight) + 1e-6
        ):
            post_fill_risk_breaches.append(
                f"SINGLE_NAME_WEIGHT:{post_fill_max_single_weight:.4f}>{float(risk.max_single_name_weight):.4f}"
            )
        if risk.max_industry_weight is not None and "industry" in holdings.columns:
            ind_max = float(holdings.groupby("industry")["filled_notional"].sum().max() / equity)
            if ind_max > float(risk.max_industry_weight) + 1e-6:
                post_fill_risk_breaches.append(
                    f"INDUSTRY_WEIGHT:{ind_max:.4f}>{float(risk.max_industry_weight):.4f}"
                )
    return holdings, strategy, pd.DataFrame(attribution), {
        "cash_cny": cash, "equity_cny": equity, "opening_equity_cny": opening_equity,
        "net_return": (equity / opening_equity - 1.0) if opening_equity > 0.0 else 0.0,
        "buy_notional_cny": external_buy,
        "sell_notional_cny": external_sell, "fees_cny": entry_fees + exit_fees,
        "one_way_turnover": ((external_buy + external_sell) / (2.0 * opening_equity)) if opening_equity > 0.0 else 0.0,
        "post_fill_total_weight": post_fill_total_weight,
        "post_fill_max_single_weight": post_fill_max_single_weight,
        "post_fill_risk_breaches": post_fill_risk_breaches,
    }
