"""Sparse-sleeve concentration caps and unified netted delta rebalancing for paper planning."""
from __future__ import annotations

from short_alpha_admission.infrastructure.files import safe_float, safe_int

import math

import numpy as np
import pandas as pd

from typing import Any, Mapping, Sequence

from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.execution.sizing import (
    is_slot_affordable, is_star_code, is_bse_code, min_entry_lot, whole_shares,
)
from short_alpha_admission.execution.small_cap_adapter import (
    SmallCapConfig,
    build_small_cap_rebalance_plan,
)


DEFAULT_SPARSE_SINGLE_STOCK_CAP = 0.015  # 1.5% portfolio weight default cap


def card_top_n(card: object | None) -> int | None:
    """Extract target basket size ``top_n`` from a StrategyCard when declared."""
    if card is None:
        return None
    raw = getattr(card, "raw", None) or {}
    params = raw.get("parameters") or {}
    for key in ("top_n", "n_stocks", "basket_size"):
        value = params.get(key)
        if value is not None:
            try:
                parsed = int(value)
                if parsed > 0:
                    return parsed
            except (TypeError, ValueError):
                continue
    return None


def cap_sparse_sleeve_weights(
    signals: pd.DataFrame,
    *,
    sleeve_allocation: float,
    top_n: int | None = None,
    max_single_stock_weight: float | None = None,
    default_single_stock_cap: float = DEFAULT_SPARSE_SINGLE_STOCK_CAP,
) -> pd.DataFrame:
    """Cap per-stock target weights so sparse sleeves leave unused budget as CASH.

    When fewer than ``top_n`` stocks fire (or a single stock's implied portfolio
    weight exceeds the cap), each stock's portfolio weight is capped at:

        min(sleeve_allocation / top_n, effective_single_stock_cap)

    where ``effective_single_stock_cap`` uses ``max_single_stock_weight`` when
    explicitly supplied and otherwise falls back to ``default_single_stock_cap``
    (default 1.5%). Unallocated sleeve weight remains CASH rather than being
    renormalized into the firing stock(s).
    """
    if (
        signals.empty
        or not math.isfinite(float(sleeve_allocation))
        or float(sleeve_allocation) <= 0.0
        or "target_weight" not in signals.columns
    ):
        return signals.copy()
    out = signals.copy()
    tw = pd.to_numeric(out["target_weight"], errors="coerce").fillna(0.0).clip(lower=0.0)
    date_counts = out.groupby("signal_date")["stock_code"].transform("count")

    valid_top_n = int(top_n) if (top_n is not None and int(top_n) > 0) else None
    explicit_cap = (
        float(max_single_stock_weight)
        if (max_single_stock_weight is not None and float(max_single_stock_weight) > 0.0)
        else None
    )
    default_cap = float(default_single_stock_cap)

    if valid_top_n is not None:
        implied_cap = float(sleeve_allocation) / float(valid_top_n)
        # Never exceed implied allocation / top_n; when sparse (n < top_n), also
        # enforce the single-stock cap (explicit or default 1.5%).
        sparse_single_cap = (
            min(explicit_cap, default_cap) if explicit_cap is not None else default_cap
        )
        full_cap = min(implied_cap, explicit_cap) if explicit_cap is not None else implied_cap
        sparse_cap = min(implied_cap, sparse_single_cap)
        is_sparse = date_counts.lt(valid_top_n).to_numpy()
        cap_portfolio = np.where(is_sparse, sparse_cap, full_cap)
        max_sleeve_weight = np.minimum(1.0, cap_portfolio / float(sleeve_allocation))
        out["target_weight"] = np.minimum(tw.to_numpy(dtype=float), max_sleeve_weight)
        return out

    # No top_n declared: still enforce explicit cap everywhere and default 1.5%
    # cap whenever only a single stock fires in the sleeve.
    max_sleeve_w_all = (
        min(1.0, explicit_cap / float(sleeve_allocation))
        if explicit_cap is not None else 1.0
    )
    sparse_cap = min(explicit_cap, default_cap) if explicit_cap is not None else default_cap
    max_sleeve_w_single = min(1.0, sparse_cap / float(sleeve_allocation))
    cap_sleeve = np.where(date_counts.le(3).to_numpy(), max_sleeve_w_single, max_sleeve_w_all)
    out["target_weight"] = np.minimum(tw.to_numpy(dtype=float), cap_sleeve)
    return out


def concentrate_signals_for_capital(
    signals: pd.DataFrame,
    *,
    sleeve_budget_cny: float,
    min_position_notional_cny: float | None,
    reference_prices: dict[str, float] | pd.DataFrame | None = None,
    lot_size: int = 100,
    star_lot_size: int = 200,
    max_single_stock_notional_cny: float | None = None,
    incumbent_codes: set[str] | None = None,
) -> pd.DataFrame:
    """Concentrate a sleeve's daily signals into lot-affordable top-K stocks.

    For smaller real-money accounts (e.g. 500k CNY), spreading a 7% sleeve
    (35k CNY) across 30-100 names yields ~350-1,100 CNY per stock, which fails
    A-share 100-share (200-share STAR) minimum lot rules.  When
    ``min_position_notional_cny`` is configured, this keeps up to
    ``floor(sleeve_budget_cny / min_position_notional_cny)`` affordable,
    highest-scored names (preserving still-eligible ``incumbent_codes`` to
    respect each strategy's own rank buffer, then filling remaining slots
    round-robin across industries) and preserves the sleeve's total target
    weight.
    """
    if (
        signals.empty
        or min_position_notional_cny is None
        or not math.isfinite(float(min_position_notional_cny))
        or float(min_position_notional_cny) <= 0.0
        or not math.isfinite(float(sleeve_budget_cny))
        or float(sleeve_budget_cny) <= 0.0
    ):
        return signals.copy()
    max_names = max(1, int(float(sleeve_budget_cny) // float(min_position_notional_cny)))
    price_map = _reference_price_map(reference_prices)
    incumbents = {str(c) for c in (incumbent_codes or set())}

    parts: list[pd.DataFrame] = []
    group_key = "signal_date" if "signal_date" in signals.columns else None
    groups = [(None, signals)] if group_key is None else list(signals.groupby(group_key, sort=False))
    for _, grp in groups:
        work = grp.copy()
        orig_tw = pd.to_numeric(work["target_weight"], errors="coerce").fillna(0.0).clip(lower=0.0)
        orig_total = float(orig_tw.sum())
        if orig_total <= 1e-12:
            continue
        effective_budget = float(sleeve_budget_cny) * min(orig_total, 1.0)
        raw_slot = effective_budget / float(min(len(work), max_names))
        slot_budget = (
            min(raw_slot, float(max_single_stock_notional_cny))
            if (max_single_stock_notional_cny is not None and float(max_single_stock_notional_cny) > 0.0)
            else raw_slot
        )
        if price_map:
            def _affordable(code: str, _budget: float = slot_budget) -> bool:
                px = price_map.get(str(code))
                if px is None or px <= 0:
                    return True
                # Strict 0.98 buffer prevents floor(slot_budget / px) < min_lot (LOT_TOO_SMALL)
                return is_slot_affordable(
                    px,
                    _budget,
                    str(code),
                    lot_size=lot_size,
                    star_lot_size=star_lot_size,
                    buffer_ratio=0.98,
                )

            aff_mask = work["stock_code"].astype(str).map(_affordable)
            work = work.loc[aff_mask].copy()
            if work.empty:
                continue
        if len(work) > max_names:
            score_col = "score" if "score" in work.columns else "target_weight"
            work["_sort_score"] = pd.to_numeric(work[score_col], errors="coerce").fillna(-np.inf)
            work = work.sort_values(["_sort_score", "stock_code"], ascending=[False, True])
            ind_col = next((c for c in ("industry_tag", "industry", "industry_l2") if c in work.columns), None)

            kept_inc = work.iloc[0:0].copy()
            if incumbents:
                inc_mask = work["stock_code"].astype(str).isin(incumbents)
                if inc_mask.any():
                    kept_inc = work.loc[inc_mask].head(max_names).copy()
                    work = work.loc[~work["stock_code"].isin(set(kept_inc["stock_code"]))].copy()

            need = max_names - len(kept_inc)
            if need > 0 and not work.empty:
                if ind_col is not None and work[ind_col].dropna().nunique() >= 2:
                    work["_ind_key"] = work[ind_col].fillna("UNKNOWN").astype(str)
                    inc_ind_counts = (
                        kept_inc[ind_col].fillna("UNKNOWN").astype(str).value_counts().to_dict()
                        if not kept_inc.empty
                        else {}
                    )
                    work["_ind_rank"] = (
                        work.groupby("_ind_key", sort=False).cumcount()
                        + work["_ind_key"].map(inc_ind_counts).fillna(0).astype(int)
                    )
                    new_picks = work.sort_values(
                        ["_ind_rank", "_sort_score", "stock_code"],
                        ascending=[True, False, True],
                    ).head(need)
                    new_picks = new_picks.drop(columns=["_ind_key", "_ind_rank"])
                else:
                    new_picks = work.head(need)
                work = pd.concat([kept_inc, new_picks], ignore_index=True)
            else:
                work = kept_inc
            work = work.drop(columns=["_sort_score"], errors="ignore")
        kept_tw = pd.to_numeric(work["target_weight"], errors="coerce").fillna(0.0).clip(lower=0.0)
        kept_sum = float(kept_tw.sum())
        if kept_sum > 1e-12:
            work["target_weight"] = kept_tw * (orig_total / kept_sum)
        else:
            work["target_weight"] = orig_total / float(len(work))
        if max_single_stock_notional_cny is not None and float(max_single_stock_notional_cny) > 0.0:
            max_tw = min(1.0, float(max_single_stock_notional_cny) / float(sleeve_budget_cny))
            work["target_weight"] = pd.to_numeric(work["target_weight"], errors="coerce").clip(upper=max_tw)
        parts.append(work)
    return pd.concat(parts, ignore_index=True) if parts else signals.iloc[0:0].copy()


def _reference_price_map(reference_prices: dict[str, float] | pd.DataFrame | None) -> dict[str, float]:
    if reference_prices is None:
        return {}
    if isinstance(reference_prices, dict):
        result: dict[str, float] = {}
        for code, val in reference_prices.items():
            try:
                px = float(val)
                if np.isfinite(px) and px > 0:
                    result[str(code)] = px
            except (TypeError, ValueError):
                continue
        return result
    if reference_prices.empty or "stock_code" not in reference_prices.columns:
        return {}
    df = reference_prices.copy()
    if "trade_date" in df.columns:
        df = df.sort_values("trade_date")
    price_col = next((c for c in ("close", "vwap", "open", "entry_price") if c in df.columns), None)
    if price_col is None:
        return {}
    df["_px"] = pd.to_numeric(df[price_col], errors="coerce")
    df = df.dropna(subset=["stock_code", "_px"])
    df = df[np.isfinite(df["_px"]) & (df["_px"] > 0)]
    latest = df.groupby("stock_code", as_index=False)["_px"].last()
    return dict(zip(latest["stock_code"].astype(str), latest["_px"].astype(float)))


def plan_netted_delta_orders(
    portfolio_targets: pd.DataFrame,
    current_holdings: pd.DataFrame | None,
    *,
    capital_base_cny: float,
    reference_prices: dict[str, float] | pd.DataFrame | None = None,
    lot_size: int = 100,
    block_b_share: bool = False,
    block_star_board: bool = False,
    block_bj_board: bool = False,
    signal_date: pd.Timestamp | str | None = None,
    planned_entry_date: pd.Timestamp | str | None = None,
    weight_deadband: float = 0.0,
    unsellable_codes: set[str] | None = None,
    min_order_notional_cny: float | None = None,
) -> pd.DataFrame:
    """Build a unified, wash-trade-free netted delta order book across all sleeves.

    Aggregates desired target weights across all active sleeves into one unified
    target weight per ``stock_code``, subtracts current live holdings weight, and
    applies ``lot_size`` (100-share) board-lot rounding ONCE on the net account
    position. Each stock appears at most once with a single net action in
    ``{"BUY", "SELL", "HOLD", "LOT_TOO_SMALL"}``.
    """
    columns = [
        "signal_date", "planned_entry_date", "stock_code", "industry",
        "contributing_strategy_count", "current_weight", "target_weight", "delta_weight",
        "current_notional", "target_notional", "delta_notional",
        "reference_price", "current_shares", "target_shares", "delta_shares",
        "order_shares", "order_notional", "action", "reason",
    ]
    target_map: dict[str, float] = {}
    industry_map: dict[str, str] = {}
    strat_count_map: dict[str, int] = {}
    inferred_signal_date = pd.Timestamp(signal_date) if signal_date is not None else pd.NaT

    if portfolio_targets is not None and not portfolio_targets.empty:
        tdf = portfolio_targets.copy()
        w_col = "feasible_weight" if "feasible_weight" in tdf.columns else (
            "feasible_portfolio_weight" if "feasible_portfolio_weight" in tdf.columns else "target_weight"
        )
        tdf["_w"] = pd.to_numeric(tdf[w_col], errors="coerce").fillna(0.0).clip(lower=0.0)
        if pd.isna(inferred_signal_date) and "signal_date" in tdf.columns:
            dates = pd.to_datetime(tdf["signal_date"], errors="coerce").dropna()
            if not dates.empty:
                inferred_signal_date = dates.max()
        for code, grp in tdf.groupby("stock_code", sort=True):
            c = str(code)
            target_map[c] = float(grp["_w"].sum())
            if "industry" in grp.columns:
                vals = grp["industry"].dropna().astype(str)
                industry_map[c] = vals.iloc[0] if not vals.empty else ""
            if "contributing_strategy_count" in grp.columns:
                strat_count_map[c] = int(pd.to_numeric(grp["contributing_strategy_count"], errors="coerce").fillna(0).max())
            elif "strategy_id" in grp.columns:
                strat_count_map[c] = int(grp["strategy_id"].nunique())
            else:
                strat_count_map[c] = 1

    current_map: dict[str, float] = {}
    current_shares_explicit: dict[str, float] = {}
    if current_holdings is not None and not current_holdings.empty:
        hdf = current_holdings.copy()
        hw_col = "portfolio_weight" if "portfolio_weight" in hdf.columns else "weight"
        if "stock_code" in hdf.columns and hw_col in hdf.columns:
            hdf["_hw"] = pd.to_numeric(hdf[hw_col], errors="coerce").fillna(0.0).clip(lower=0.0)
            for code, grp in hdf.groupby("stock_code", sort=True):
                c = str(code)
                current_map[c] = float(grp["_hw"].sum())
                if "industry" in grp.columns and c not in industry_map:
                    vals = grp["industry"].dropna().astype(str)
                    industry_map[c] = vals.iloc[0] if not vals.empty else ""
                if "shares" in grp.columns:
                    sh = pd.to_numeric(grp["shares"], errors="coerce").dropna()
                    if not sh.empty:
                        current_shares_explicit[c] = float(sh.sum())

    all_codes = sorted(set(target_map) | set(current_map))
    if not all_codes:
        return pd.DataFrame(columns=columns)

    px_map = _reference_price_map(reference_prices)
    entry_ts = pd.Timestamp(planned_entry_date) if planned_entry_date is not None else pd.NaT
    cap = float(capital_base_cny)
    lot = max(int(lot_size), 1)
    deadband = max(0.0, float(weight_deadband))
    unsellable = {str(c) for c in (unsellable_codes or set())}

    # Deduct locked unsellable holdings from available buy budget so total planned
    # exposure never exceeds the original target budget (capped at 1.0).
    locked_codes = {
        c for c in unsellable
        if current_map.get(c, 0.0) > 1e-12 and target_map.get(c, 0.0) < current_map.get(c, 0.0) - 1e-12
    }
    effective_target_map = dict(target_map)
    if locked_codes:
        orig_total_target = min(1.0, sum(target_map.values()))
        locked_weight = sum(current_map[c] for c in locked_codes)
        for c in locked_codes:
            effective_target_map[c] = current_map[c]
        remaining_budget = max(0.0, orig_total_target - locked_weight)
        unlocked_target_sum = sum(
            w for c, w in effective_target_map.items() if c not in locked_codes and w > 0.0
        )
        if unlocked_target_sum > remaining_budget + 1e-12 and unlocked_target_sum > 0.0:
            rescale = remaining_budget / unlocked_target_sum
            for c in list(effective_target_map):
                if c not in locked_codes:
                    effective_target_map[c] = effective_target_map[c] * rescale

    rows: list[dict[str, object]] = []
    for code in all_codes:
        tw = effective_target_map.get(code, 0.0)
        cw = current_map.get(code, 0.0)
        dw = tw - cw
        is_locked_unsellable = code in locked_codes
        in_deadband = (
            not is_locked_unsellable
            and deadband > 0.0
            and tw > 1e-12
            and cw > 1e-12
            and abs(dw) < deadband
        )
        t_notional = tw * cap
        c_notional = cw * cap
        d_notional = dw * cap
        px = px_map.get(code, np.nan)
        reason = ""
        is_star = is_star_code(code)
        is_bse = is_bse_code(code)
        increment = 1 if (is_star or is_bse) else lot
        minimum = min_entry_lot(code, lot_size=lot)
        if np.isfinite(px) and px > 0:
            t_shares = float((whole_shares(t_notional / px) // increment) * increment)
            if code in current_shares_explicit:
                c_shares = float(current_shares_explicit[code])
            else:
                c_shares = float((whole_shares(c_notional / px) // increment) * increment)
            if is_locked_unsellable:
                t_shares = c_shares
                d_shares = 0.0
                action = "HOLD"
                reason = "UNSELLABLE_LOCKED"
            elif in_deadband:
                t_shares = c_shares
                d_shares = 0.0
                action = "HOLD"
                reason = "WITHIN_DEADBAND"
            else:
                if (tw <= 1e-12 or (t_shares <= 0 and c_shares < minimum)) and c_shares > 0:
                    # Full liquidation: sell entire held balance (including any odd lot).
                    d_shares = -c_shares
                else:
                    raw_delta = t_shares - c_shares
                    d_shares = float(np.sign(raw_delta) * np.floor(abs(raw_delta) / increment) * increment)
                    if 0 < d_shares < minimum:
                        d_shares = 0.0
                if d_shares > 0:
                    action = "BUY"
                elif d_shares < 0:
                    action = "SELL"
                elif abs(t_shares - c_shares) > 1e-12 or (c_shares <= 0 and tw > 1e-12):
                    action = "LOT_TOO_SMALL"
                    reason = action
                else:
                    action = "HOLD"
            order_shares = abs(d_shares)
            order_notional = order_shares * px
        else:
            t_shares = np.nan
            c_shares = np.nan
            d_shares = np.nan
            order_shares = np.nan
            order_notional = abs(d_notional)
            if is_locked_unsellable:
                action, reason = "HOLD", "UNSELLABLE_LOCKED"
            elif in_deadband:
                action, reason = "HOLD", "WITHIN_DEADBAND"
            elif dw > 1e-12 or dw < -1e-12:
                action = reason = "PRICE_MISSING"
            else:
                action = "HOLD"
        if action == "BUY" and (
            (block_star_board and is_star)
            or (block_bj_board and is_bse)
            or (block_b_share and code.split(".")[-1].startswith(("200", "900")))
        ):
            reason = "STAR_BOARD" if (block_star_board and is_star) else ("BJ_BOARD" if (block_bj_board and is_bse) else "B_SHARE")
            action = "BLOCKED"
            order_shares = order_notional = 0.0
        min_ord_cny = (
            float(min_order_notional_cny)
            if (min_order_notional_cny is not None and float(min_order_notional_cny) > 0.0)
            else 0.0
        )
        is_full_liquidation = action == "SELL" and (tw <= 1e-12 or (np.isfinite(t_shares) and t_shares <= 0 and 0 < c_shares < minimum))
        if (
            min_ord_cny > 0.0
            and action in {"BUY", "SELL"}
            and not is_full_liquidation
            and np.isfinite(order_notional)
            and order_notional < min_ord_cny
        ):
            t_shares = c_shares
            d_shares = 0.0
            order_shares = 0.0
            order_notional = 0.0
            action = "HOLD"
            reason = "BELOW_MIN_ORDER_NOTIONAL"
        rows.append({
            "signal_date": inferred_signal_date,
            "planned_entry_date": entry_ts,
            "stock_code": code,
            "industry": industry_map.get(code, ""),
            "contributing_strategy_count": strat_count_map.get(code, 0),
            "current_weight": cw,
            "target_weight": tw,
            "delta_weight": dw,
            "current_notional": c_notional,
            "target_notional": t_notional,
            "delta_notional": d_notional,
            "reference_price": px,
            "current_shares": c_shares,
            "target_shares": t_shares,
            "delta_shares": d_shares,
            "order_shares": order_shares,
            "order_notional": order_notional,
            "action": action,
            "reason": reason,
        })
    return pd.DataFrame(rows)[columns]


def settle_netted_delta_orders(
    pending: pd.DataFrame,
    prices: pd.DataFrame,
    calendar: pd.DataFrame,
    execution_config: ExecutionConfig,
    *,
    sleeve_weights: dict[str, float],
    states: dict[str, str],
    prior_open_holdings: pd.DataFrame | None,
    total_capital_base_cny: float,
    paper_slippage_bps: float,
    settle_date: str,
    apply_paper_fill_price_fn,
) -> pd.DataFrame:
    """Settle pending T+1 orders using unified account-level netted delta lot rounding.

    1. Aggregates desired portfolio weights across all active sleeves per
       ``(signal_date, stock_code)``.
    2. Subtracts currently held open portfolio weight (``prior_open_holdings``)
       so overlapping holdings across sleeves/days are netted before 100-share
       board-lot rounding.
    3. Executes one unified account-level order per stock through
       ``apply_execution`` (preserving ST, suspension, limit-lock, gap, and ADV
       participation checks) with ``hold_days=1`` for lot sizing because the
       unified delta is already the account-level target delta.
    4. Allocates filled shares/notionals back proportionally to contributing
       sleeves while preserving each sleeve's ``capital_base_cny``, ``tranche_id``,
       and ``hold_days`` for downstream PnL attribution and pending reconciliation.
    """
    if pending.empty:
        return pd.DataFrame()

    work = pending.copy()
    work["signal_date"] = pd.to_datetime(work["signal_date"], errors="coerce")

    # Resolve each pending order's approved sleeve capital weight and portfolio weight.
    sleeve_cap_weights: list[float] = []
    row_port_weights: list[float] = []
    for _, row in work.iterrows():
        sid = str(row.get("strategy_id", ""))
        pw_raw = pd.to_numeric(pd.Series([row.get("portfolio_weight", np.nan)]), errors="coerce").iloc[0]
        if pd.notna(pw_raw) and float(pw_raw) > 1e-12:
            cap_w = float(pw_raw)
        elif states.get(sid, "ACTIVE") == "ACTIVE":
            cap_w = float(sleeve_weights.get(sid, 0.0))
        elif states.get(sid) == "SHADOW":
            cap_w = 1.0
        else:
            cap_w = 0.0
        sleeve_cap_weights.append(cap_w)

        fpw = pd.to_numeric(pd.Series([row.get("feasible_portfolio_weight", np.nan)]), errors="coerce").iloc[0]
        if pd.notna(fpw) and float(fpw) >= 0.0:
            row_port_weights.append(float(fpw))
        else:
            tw = pd.to_numeric(pd.Series([row.get("target_weight", 0.0)]), errors="coerce").iloc[0]
            row_port_weights.append(float(tw) * cap_w if pd.notna(tw) else 0.0)

    work["_sleeve_cap_weight"] = sleeve_cap_weights
    work["_row_port_weight"] = row_port_weights
    work = work[work["_sleeve_cap_weight"] > 1e-12].copy()
    if work.empty:
        return pd.DataFrame()

    # Current open holdings weight per stock_code (active portfolio only).
    held_map: dict[str, float] = {}
    if prior_open_holdings is not None and not prior_open_holdings.empty:
        hdf = prior_open_holdings.copy()
        hw_col = "portfolio_weight" if "portfolio_weight" in hdf.columns else "weight"
        if "stock_code" in hdf.columns and hw_col in hdf.columns:
            hdf["_hw"] = pd.to_numeric(hdf[hw_col], errors="coerce").fillna(0.0).clip(lower=0.0)
            held_map = hdf.groupby("stock_code")["_hw"].sum().to_dict()

    # Build unified per-(signal_date, stock_code) netted buy intents.
    unified_rows: list[dict[str, object]] = []
    group_key_totals: dict[tuple[pd.Timestamp, str], float] = {}
    group_net_buy: dict[tuple[pd.Timestamp, str], float] = {}
    for (sig_date, code), grp in work.groupby(["signal_date", "stock_code"], sort=True):
        total_desired = float(grp["_row_port_weight"].sum())
        held_w = float(held_map.get(str(code), 0.0))
        net_buy_w = max(0.0, total_desired - held_w)
        group_key_totals[(sig_date, str(code))] = total_desired
        group_net_buy[(sig_date, str(code))] = net_buy_w
        if net_buy_w <= 1e-12:
            continue
        first = grp.iloc[0]
        rec: dict[str, object] = {
            "strategy_id": "__netted_account__",
            "strategy_version": "v1",
            "signal_date": sig_date,
            "stock_code": str(code),
            "target_weight": net_buy_w,
            # Netted account delta is already the full incremental target;
            # hold_days=1 prevents apply_execution from re-slicing by 1/hold_days.
            "hold_days": 1,
            "side": str(first.get("side", "long")),
            "entry_model": str(first.get("entry_model", execution_config.entry_model)),
        }
        for opt_col in ("max_open_gap_up", "tradeability", "gap_reject"):
            if opt_col in grp.columns:
                vals = grp[opt_col].dropna()
                if not vals.empty:
                    rec[opt_col] = vals.iloc[0]
        unified_rows.append(rec)

    unified_exec_map: dict[tuple[pd.Timestamp, str], pd.Series] = {}
    if unified_rows:
        unified_df = pd.DataFrame(unified_rows)
        account_exec_cfg = ExecutionConfig(
            one_way_cost=execution_config.one_way_cost,
            capital_base_cny=float(total_capital_base_cny),
            min_amount_cny=execution_config.min_amount_cny,
            max_open_gap=execution_config.max_open_gap,
            participation_rate=execution_config.participation_rate,
            entry_model=execution_config.entry_model,
            exit_model=execution_config.exit_model,
            block_static_st=execution_config.block_static_st,
            block_b_share=execution_config.block_b_share,
            block_star_board=execution_config.block_star_board,
            block_bj_board=execution_config.block_bj_board,
            block_entry_suspended=execution_config.block_entry_suspended,
            block_entry_limit_locked=execution_config.block_entry_limit_locked,
            max_exit_delay=execution_config.max_exit_delay,
            block_exit_limit_down=execution_config.block_exit_limit_down,
            block_exit_suspended=execution_config.block_exit_suspended,
            scenario_id=execution_config.scenario_id,
            lot_size=execution_config.lot_size,
            slippage_mode=execution_config.slippage_mode,
            fixed_slippage_bps=execution_config.fixed_slippage_bps,
            apply_slippage=execution_config.apply_slippage,
            stop_loss_pct=execution_config.stop_loss_pct,
            trailing_stop_pct=execution_config.trailing_stop_pct,
            ma_stop_window=execution_config.ma_stop_window,
            min_commission_cny=execution_config.min_commission_cny,
            sell_stamp_duty_rate=execution_config.sell_stamp_duty_rate,
        )
        executed = apply_execution(unified_df, prices, account_exec_cfg, calendar=calendar)
        executed = apply_paper_fill_price_fn(executed, paper_slippage_bps)
        for _, erow in executed.iterrows():
            unified_exec_map[(pd.Timestamp(erow["signal_date"]), str(erow["stock_code"]))] = erow

    # Attribute unified account fills back to contributing sleeve rows.
    out_rows: list[dict[str, object]] = []
    copy_from_exec = (
        "entry_date", "entry_open", "entry_vwap", "entry_close", "entry_amount_cny",
        "entry_volume", "entry_up_limit", "entry_down_limit", "entry_is_st_static",
        "signal_amount_cny", "signal_adv20_cny", "capacity_amount_cny", "open_gap",
        "entry_is_suspended", "entry_limit_up_locked", "entry_limit_down_locked",
        "adv_percentile", "slippage_bps", "adaptive_min_amount_cny",
        "entry_price", "model_entry_price", "paper_fill_price",
        "capacity_notional", "capacity_shares",
        "can_enter", "reject_reason", "execution_status", "execution_config",
        "scenario_id", "one_way_cost", "participation_rate", "lot_size",
        "stop_loss_pct", "trailing_stop_pct", "ma_stop_window",
        "share_fill_ratio", "fill_ratio", "notional_fill_ratio",
    )
    for _, row in work.iterrows():
        sig_date = pd.Timestamp(row["signal_date"])
        code = str(row["stock_code"])
        cap_w = float(row["_sleeve_cap_weight"])
        sleeve_cap = float(total_capital_base_cny) * cap_w
        total_desired = group_key_totals.get((sig_date, code), 0.0)
        share = (float(row["_row_port_weight"]) / total_desired) if total_desired > 1e-12 else 0.0

        rec = row.drop(labels=["_sleeve_cap_weight", "_row_port_weight"]).to_dict()
        rec["capital_base_cny"] = sleeve_cap
        rec["scheduled_entry_date"] = pd.Timestamp(settle_date)
        rec["paper_slippage_bps"] = float(paper_slippage_bps)
        rec["netted_rebalance_applied"] = True

        erow = unified_exec_map.get((sig_date, code))
        if erow is None:
            # Net buy delta <= 0: already held at or above unified target (no wash trade).
            rec["entry_date"] = pd.Timestamp(settle_date)
            rec["requested_weight"] = 0.0
            rec["requested_notional"] = 0.0
            rec["requested_shares"] = 0.0
            rec["filled_shares"] = 0.0
            rec["account_netted_shares"] = 0.0
            rec["filled_notional"] = 0.0
            rec["filled_weight"] = 0.0
            rec["entry_cost"] = 0.0
            rec["exit_cost"] = 0.0
            rec["fill_ratio"] = 1.0
            rec["share_fill_ratio"] = 1.0
            rec["notional_fill_ratio"] = 1.0
            rec["can_enter"] = False
            rec["reject_reason"] = "NETTED_HOLD_ALREADY_HELD"
            rec["execution_status"] = "NETTED_HOLD"
            rec["paper_status"] = "NETTED_HOLD"
            rec["scenario_id"] = execution_config.scenario_id
            rec["one_way_cost"] = execution_config.one_way_cost
            rec["participation_rate"] = execution_config.participation_rate
            rec["lot_size"] = execution_config.lot_size
            rec["stop_loss_pct"] = execution_config.stop_loss_pct
            rec["trailing_stop_pct"] = execution_config.trailing_stop_pct
        else:
            for col in copy_from_exec:
                if col in erow.index:
                    rec[col] = erow[col]
            acct_req_notional = safe_float(erow.get("requested_notional", 0.0), 0.0)
            acct_req_shares = safe_float(erow.get("requested_shares", 0.0), 0.0)
            acct_fill_shares = safe_float(erow.get("filled_shares", 0.0), 0.0)
            acct_fill_notional = safe_float(erow.get("filled_notional", 0.0), 0.0)
            acct_fill_weight = safe_float(erow.get("filled_weight", 0.0), 0.0)
            acct_entry_cost = safe_float(erow.get("entry_cost", 0.0), 0.0)
            acct_exit_cost = safe_float(erow.get("exit_cost", 0.0), 0.0)

            sleeve_req_notional = acct_req_notional * share
            sleeve_fill_notional = acct_fill_notional * share
            sleeve_fill_weight = (sleeve_fill_notional / sleeve_cap) if sleeve_cap > 0 else 0.0
            weight_scale = (sleeve_fill_weight / acct_fill_weight) if acct_fill_weight > 1e-12 else 0.0

            rec["requested_notional"] = sleeve_req_notional
            rec["requested_weight"] = (sleeve_req_notional / sleeve_cap) if sleeve_cap > 0 else 0.0
            rec["requested_shares"] = acct_req_shares * share
            rec["filled_shares"] = acct_fill_shares * share
            rec["account_netted_shares"] = acct_fill_shares
            rec["filled_notional"] = sleeve_fill_notional
            rec["filled_weight"] = sleeve_fill_weight
            rec["entry_cost"] = acct_entry_cost * weight_scale
            rec["exit_cost"] = acct_exit_cost * weight_scale
            rec["paper_status"] = "SIMULATED" if bool(erow.get("can_enter", False)) else "REJECTED"
        out_rows.append(rec)

    return pd.DataFrame(out_rows)




def _extract_adv20_map(adv20_map: Mapping[str, float] | pd.DataFrame | None) -> dict[str, float]:
    """Resolve per-stock 20-day average daily turnover (CNY) from a mapping or bar DataFrame."""
    if adv20_map is None:
        return {}
    if isinstance(adv20_map, Mapping):
        out: dict[str, float] = {}
        for code, val in adv20_map.items():
            try:
                num = float(val)
                if np.isfinite(num) and num >= 0.0:
                    out[str(code)] = num
            except (TypeError, ValueError):
                continue
        return out
    if adv20_map.empty or "stock_code" not in adv20_map.columns:
        return {}
    df = adv20_map.copy()
    if "trade_date" in df.columns:
        df = df.sort_values("trade_date")
    if "adv20_cny" in df.columns:
        df["_adv"] = pd.to_numeric(df["adv20_cny"], errors="coerce")
        df = df.dropna(subset=["stock_code", "_adv"])
        latest = df.groupby("stock_code", as_index=False)["_adv"].last()
        return dict(zip(latest["stock_code"].astype(str), latest["_adv"].astype(float)))
    amt_col = next((c for c in ("amount_cny", "amount") if c in df.columns), None)
    if amt_col is None:
        return {}
    df["_amt"] = pd.to_numeric(df[amt_col], errors="coerce")
    df = df.dropna(subset=["stock_code", "_amt"])
    if df.empty:
        return {}
    # Trailing up to 20 trading sessions per stock
    tail20 = df.groupby("stock_code", sort=False).tail(20)
    means = tail20.groupby("stock_code", as_index=False)["_amt"].mean()
    return dict(zip(means["stock_code"].astype(str), means["_amt"].astype(float)))


def _extract_held_shares(
    current_holdings: pd.DataFrame | Mapping[str, int] | None,
    *,
    capital_cny: float,
    price_map: Mapping[str, float],
    lot_size: int,
) -> dict[str, int]:
    """Convert paper holdings (DataFrame or share mapping) into integer share counts."""
    if current_holdings is None:
        return {}
    if isinstance(current_holdings, Mapping):
        out: dict[str, int] = {}
        for code, sh in current_holdings.items():
            qty = safe_int(sh, 0)
            if qty > 0:
                out[str(code)] = qty
        return out
    if current_holdings.empty or "stock_code" not in current_holdings.columns:
        return {}
    hdf = current_holdings.copy()
    share_col = next((c for c in ("target_shares", "shares", "filled_shares") if c in hdf.columns), None)
    if share_col is not None:
        hdf["_sh"] = pd.to_numeric(hdf[share_col], errors="coerce").fillna(0.0)
        grouped = hdf.groupby("stock_code", sort=True)["_sh"].sum()
        return {str(c): qty for c, v in grouped.items() if (qty := safe_int(v, 0)) > 0}
    w_col = next((c for c in ("portfolio_weight", "weight") if c in hdf.columns), None)
    if w_col is None:
        return {}
    hdf["_w"] = pd.to_numeric(hdf[w_col], errors="coerce").fillna(0.0).clip(lower=0.0)
    grouped = hdf.groupby("stock_code", sort=True)["_w"].sum()
    lot = max(safe_int(lot_size, 1), 1)
    cap_cny = safe_float(capital_cny, 0.0)
    out_shares: dict[str, int] = {}
    for code, w in grouped.items():
        w_val = safe_float(w, 0.0)
        px = safe_float(price_map.get(str(code), 0.0), 0.0)
        if w_val > 1e-12 and px > 0.0 and cap_cny > 0.0:
            est = int((whole_shares(w_val * cap_cny / px) // lot) * lot)
            if est > 0:
                out_shares[str(code)] = est
    return out_shares


def plan_small_cap_paper_orders(
    portfolio_targets: pd.DataFrame,
    current_holdings: pd.DataFrame | Mapping[str, int] | None,
    *,
    small_cap_config: SmallCapConfig,
    reference_prices: dict[str, float] | pd.DataFrame | None = None,
    adv20_map: Mapping[str, float] | pd.DataFrame | None = None,
    signal_date: pd.Timestamp | str | None = None,
    planned_entry_date: pd.Timestamp | str | None = None,
) -> dict[str, object]:
    """Adapt standard SAA paper ``portfolio_targets`` for small-capital accounts.

    Bridges SAA's risk-projected portfolio targets and live holdings into
    :func:`short_alpha_admission.execution.small_cap_adapter.build_small_cap_rebalance_plan`,
    enforcing price cap, 30M ADV floor (when ADV data is available), 2.5x exit
    rank buffer, 30% no-trade deadband, board-lot rounding, and idle cash sweep.
    """
    px_map = _reference_price_map(reference_prices)
    adv_lookup = _extract_adv20_map(adv20_map)
    if not adv_lookup and isinstance(reference_prices, pd.DataFrame):
        adv_lookup = _extract_adv20_map(reference_prices)
    held_shares = _extract_held_shares(
        current_holdings,
        capital_cny=small_cap_config.capital_cny,
        price_map=px_map,
        lot_size=small_cap_config.lot_size,
    )

    cand_rows: list[dict[str, object]] = []
    if portfolio_targets is not None and not portfolio_targets.empty and "stock_code" in portfolio_targets.columns:
        tdf = portfolio_targets.copy()
        score_col = next(
            (c for c in ("score", "feasible_weight", "feasible_portfolio_weight", "target_weight") if c in tdf.columns),
            None,
        )
        if score_col is not None:
            tdf["_sc"] = pd.to_numeric(tdf[score_col], errors="coerce").fillna(0.0)
            for code, grp in tdf.groupby("stock_code", sort=True):
                c = str(code)
                sc = float(grp["_sc"].sum())
                if sc <= 1e-12:
                    continue
                px = px_map.get(c, np.nan)
                if not (np.isfinite(px) and px > 0.0):
                    continue
                row: dict[str, object] = {
                    "stock_code": c,
                    "score": sc,
                    "price": px,
                }
                if "industry" in grp.columns:
                    vals = grp["industry"].dropna().astype(str)
                    row["industry"] = vals.iloc[0] if not vals.empty else "UNKNOWN"
                if adv_lookup:
                    row["adv20_cny"] = adv_lookup.get(c, np.nan)
                cand_rows.append(row)

    candidates = pd.DataFrame(cand_rows) if cand_rows else pd.DataFrame(columns=["stock_code", "score", "price"])
    plan = build_small_cap_rebalance_plan(
        candidates,
        small_cap_config,
        current_holdings=held_shares,
        price_map=px_map,
    )

    sig_ts = pd.Timestamp(signal_date) if signal_date is not None else pd.NaT
    entry_ts = pd.Timestamp(planned_entry_date) if planned_entry_date is not None else pd.NaT
    for key in ("targets", "orders"):
        df_out = plan[key]
        if isinstance(df_out, pd.DataFrame):
            df_out = df_out.copy()
            if pd.notna(sig_ts):
                df_out.insert(0, "signal_date", sig_ts)
            if pd.notna(entry_ts):
                insert_at = 1 if "signal_date" in df_out.columns else 0
                df_out.insert(insert_at, "planned_entry_date", entry_ts)
            plan[key] = df_out

    raw_summary = plan.get("summary")
    summary: dict[str, Any] = dict(raw_summary) if isinstance(raw_summary, dict) else {}
    summary.update({
        "max_positions": small_cap_config.max_positions,
        "max_price_cny": small_cap_config.max_price_cny,
        "min_adv_cny": small_cap_config.min_adv_cny,
        "buffer_multiplier": small_cap_config.buffer_multiplier,
        "no_trade_band_pct": small_cap_config.no_trade_band_pct,
        "cash_sweep_symbol": small_cap_config.cash_sweep_symbol,
        "adv_filter_applied": bool(adv_lookup),
    })
    plan["summary"] = summary
    return plan




def allocate_shared_event_cash_pool(
    active_event_ids: Sequence[str],
    *,
    pool_budget_weight: float,
    max_per_event_share: float = 0.60,
    event_priority_weights: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Dynamically allocate a shared mobility cash pool across currently triggered event sleeves.

    Low-occupancy event engines (e.g. ``sniper_panic_pcr_breadth_v1``,
    ``idx_rebal_semiannual_v1``, ``etf_us_overnight_panic_c2_v1``) stay idle on
    most trading days.  Rather than reserving separate static silos, this helper
    gives each currently triggered event sleeve up to
    ``pool_budget_weight * max_per_event_share`` (optionally scaled by
    ``event_priority_weights``) and proportionally caps the total at
    ``pool_budget_weight`` so pool leverage never exceeds 1.0x.

    Returns ``{strategy_id: portfolio_weight, ..., "__idle_cash__": remainder}``.
    """
    budget = float(pool_budget_weight)
    cap_share = float(max_per_event_share)
    if not math.isfinite(budget) or budget < 0.0:
        raise ValueError("pool_budget_weight must be finite and >= 0")
    if not math.isfinite(cap_share) or not (0.0 < cap_share <= 1.0):
        raise ValueError("max_per_event_share must be finite and in (0, 1]")

    # Deduplicate preserving deterministic order
    seen: set[str] = set()
    active: list[str] = []
    for raw_id in active_event_ids:
        sid = str(raw_id).strip()
        if sid and sid not in seen:
            seen.add(sid)
            active.append(sid)

    if not active or budget <= 1e-12:
        return {"__idle_cash__": round(max(budget, 0.0), 8)}

    max_each = budget * cap_share
    raw_alloc: dict[str, float] = {}
    if event_priority_weights:
        pos_prios = {}
        for sid in active:
            pv = safe_float(event_priority_weights.get(sid, 1.0), 0.0)
            pos_prios[sid] = max(0.0, pv)
        max_p = max(pos_prios.values()) if pos_prios else 0.0
        for sid in active:
            scale_p = (pos_prios[sid] / max_p) if max_p > 1e-12 else 1.0
            raw_alloc[sid] = max_each * scale_p
    else:
        for sid in active:
            raw_alloc[sid] = max_each

    total_raw = sum(raw_alloc.values())
    scale = (budget / total_raw) if total_raw > budget + 1e-12 else 1.0
    out: dict[str, float] = {sid: round(val * scale, 8) for sid, val in raw_alloc.items()}
    allocated = sum(out.values())
    out["__idle_cash__"] = round(max(0.0, budget - allocated), 8)
    return out



def allocate_spear_cash_sweep(
    base_engine_id: str,
    pulse_budgets: Mapping[str, float],
    pulse_active_gross: Mapping[str, float],
    *,
    total_budget_weight: float = 1.0,
) -> dict[str, float]:
    """Allocate a 100%-invested unlevered high-attack spear via dynamic idle-cash sweep.

    Each sparse pulse engine (e.g. ``linear_trend_momentum_v1``,
    ``sniper_panic_pcr_breadth_v1``) receives ``budget * clamp(active_gross, 0, 1)``.
    All unused idle capital is swept directly into ``base_engine_id`` so total
    deployed portfolio weight stays at ``total_budget_weight`` (never > 1.0x).
    """
    total = float(total_budget_weight)
    if not math.isfinite(total) or total < 0.0:
        raise ValueError("total_budget_weight must be finite and >= 0")
    base_id = str(base_engine_id).strip()
    if not base_id:
        raise ValueError("base_engine_id must be non-empty")

    pulse_alloc: dict[str, float] = {}
    pulse_sum = 0.0
    for sid, raw_b in pulse_budgets.items():
        b = max(0.0, safe_float(raw_b, 0.0))
        g = min(1.0, max(0.0, safe_float(pulse_active_gross.get(sid, 0.0), 0.0)))
        w = b * g
        pulse_alloc[str(sid)] = w
        pulse_sum += w

    if pulse_sum > total + 1e-12 and pulse_sum > 0.0:
        scale = total / pulse_sum
        pulse_alloc = {sid: val * scale for sid, val in pulse_alloc.items()}
        pulse_sum = total

    out: dict[str, float] = {base_id: round(max(0.0, total - pulse_sum), 8)}
    for sid, val in pulse_alloc.items():
        if sid == base_id:
            out[base_id] = round(out[base_id] + val, 8)
        else:
            out[sid] = round(val, 8)
    return out


__all__ = [
    "DEFAULT_SPARSE_SINGLE_STOCK_CAP",
    "allocate_shared_event_cash_pool",
    "allocate_spear_cash_sweep",
    "cap_sparse_sleeve_weights",
    "card_top_n",
    "concentrate_signals_for_capital",
    "plan_netted_delta_orders",
    "plan_small_cap_paper_orders",
    "settle_netted_delta_orders",
]
