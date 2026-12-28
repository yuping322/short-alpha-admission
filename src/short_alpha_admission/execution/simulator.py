from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.dates import normalize_trade_date_series

from short_alpha_admission.execution.sizing import round_a_share_entry_shares

from short_alpha_admission.data import require_unique


@dataclass(frozen=True)
class ExecutionConfig:
    one_way_cost: float = 0.0015
    capital_base_cny: float = 10_000_000.0
    min_amount_cny: float = 10_000_000.0
    max_open_gap: float = 0.07
    participation_rate: float = 0.02
    entry_model: str = "next_vwap"
    exit_model: str = "close"
    block_static_st: bool = True
    block_b_share: bool = False
    block_star_board: bool = False
    block_bj_board: bool = False
    block_entry_suspended: bool = True
    block_entry_limit_locked: bool = True
    max_exit_delay: int = 5
    block_exit_limit_down: bool = True
    block_exit_suspended: bool = True
    scenario_id: str = "default"
    lot_size: int = 100
    # ``adv`` estimates a round-trip cost from the signal-date liquidity
    # percentile. ``fixed`` uses ``fixed_slippage_bps`` as a *one-way* cost.
    # Keeping the two modes mutually exclusive prevents paper runs from
    # charging the same synthetic slippage once in price and again in costs.
    slippage_mode: str = "adv"
    fixed_slippage_bps: float = 0.0
    apply_slippage: bool = True
    stop_loss_pct: float = 0.0
    trailing_stop_pct: float = 0.0
    ma_stop_window: int = 0
    min_commission_cny: float = 0.0
    sell_stamp_duty_rate: float = 0.0
    untradable_terminal_haircut: float = 0.0

    def __post_init__(self) -> None:
        numeric_bounds = (
            ("one_way_cost", self.one_way_cost, 0.0, 1.0),
            ("capital_base_cny", self.capital_base_cny, 0.0, None),
            ("min_amount_cny", self.min_amount_cny, 0.0, None),
            ("max_open_gap", self.max_open_gap, 0.0, 1.0),
            ("participation_rate", self.participation_rate, 0.0, 1.0),
            ("fixed_slippage_bps", self.fixed_slippage_bps, 0.0, 10000.0),
            ("stop_loss_pct", self.stop_loss_pct, 0.0, 1.0),
            ("trailing_stop_pct", self.trailing_stop_pct, 0.0, 1.0),
            ("min_commission_cny", self.min_commission_cny, 0.0, None),
            ("sell_stamp_duty_rate", self.sell_stamp_duty_rate, 0.0, 1.0),
            ("untradable_terminal_haircut", self.untradable_terminal_haircut, 0.0, 1.0),
        )
        for name, value, lower, upper in numeric_bounds:
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
            if name in {"capital_base_cny", "participation_rate"}:
                if value <= lower:
                    raise ValueError(f"{name} must be positive")
            elif value < lower:
                raise ValueError(f"{name} must be non-negative")
            if upper is not None and value > upper:
                raise ValueError(f"{name} must be <= {upper}")
            if upper is not None and name in {"stop_loss_pct", "trailing_stop_pct"} and value >= upper:
                raise ValueError(f"{name} must be < {upper}")
            if upper is not None and name in {"one_way_cost", "max_open_gap", "fixed_slippage_bps", "sell_stamp_duty_rate"} and value >= upper:
                raise ValueError(f"{name} must be < {upper}")
        if self.entry_model not in {"next_open", "next_vwap", "next_close"}:
            raise ValueError(f"unsupported entry model: {self.entry_model}")
        if self.exit_model not in {"close", "next_vwap", "next_open"}:
            raise ValueError(f"unsupported exit model: {self.exit_model}")
        if self.slippage_mode not in {"adv", "fixed", "none"}:
            raise ValueError(f"unsupported slippage mode: {self.slippage_mode}")
        if isinstance(self.max_exit_delay, bool) or not isinstance(self.max_exit_delay, int) or self.max_exit_delay < 0:
            raise ValueError("max_exit_delay must be a non-negative integer")
        if isinstance(self.lot_size, bool) or not isinstance(self.lot_size, int) or self.lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")
        if isinstance(self.ma_stop_window, bool) or not isinstance(self.ma_stop_window, int) or self.ma_stop_window < 0:
            raise ValueError("ma_stop_window must be a non-negative integer")


def round_entry_shares(shares: pd.Series, stock_codes: pd.Series, lot_size: int) -> pd.Series:
    """Round a simulated entry to the exchange's minimum and increment."""
    return round_a_share_entry_shares(shares, stock_codes, lot_size=lot_size)


def _estimate_slippage_bps(adv_percentile: float) -> int:
    """Estimate round-trip slippage in bps from ADV liquidity percentile.

    Mirrors the model from ``strategies/_lhb_strategies.py``.

    Parameters
    ----------
    adv_percentile : float
        Liquidity percentile [0, 1]; higher = more liquid.
    """
    if adv_percentile >= 0.9:
        return 15
    if adv_percentile >= 0.7:
        return 25
    if adv_percentile >= 0.5:
        return 35
    if adv_percentile >= 0.3:
        return 50
    return 80


def _open_dates(prices: pd.DataFrame, calendar: pd.DataFrame | pd.Series | None) -> pd.DatetimeIndex:
    if calendar is None:
        values = prices["trade_date"]
    elif isinstance(calendar, pd.DataFrame):
        if "trade_date" not in calendar:
            raise ValueError("execution calendar requires trade_date")
        values = calendar["trade_date"]
        if "is_open" in calendar:
            values = values.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)]
    else:
        values = calendar
    dates = pd.to_datetime(values, errors="coerce")
    return pd.DatetimeIndex(dates.dropna().unique()).sort_values()


def _next_bar(
    prices: pd.DataFrame,
    config: ExecutionConfig | None = None,
    calendar: pd.DataFrame | pd.Series | None = None,
) -> pd.DataFrame:
    p = require_unique(prices.copy(), ["stock_code", "trade_date"], "execution price panel")
    p = p.sort_values(["stock_code", "trade_date"])
    if "amount_cny" not in p and "amount" in p:
        p["amount_cny"] = p["amount"]
    if "volume" not in p and "volume_shares" in p:
        p["volume"] = p["volume_shares"]
    next_columns = {
        "trade_date": "entry_date",
        "open": "entry_open",
        "vwap": "entry_vwap",
        "close": "entry_close",
        "amount_cny": "entry_amount_cny",
        "volume": "entry_volume",
        "up_limit": "entry_up_limit",
        "down_limit": "entry_down_limit",
        "is_st_static": "entry_is_st_static",
    }
    open_dates = _open_dates(p, calendar)
    next_session = pd.Series(open_dates[1:].to_numpy(), index=open_dates[:-1])
    p["trade_date"] = normalize_trade_date_series(p["trade_date"])
    p["entry_date"] = p["trade_date"].map(next_session)
    available = [source for source in next_columns if source != "trade_date" and source in p.columns]
    next_bars = p[["stock_code", "trade_date", *available]].rename(
        columns={"trade_date": "entry_date", **{source: next_columns[source] for source in available}},
    )
    p = p.merge(next_bars, on=["stock_code", "entry_date"], how="left", validate="many_to_one")
    for target in next_columns.values():
        if target not in p:
            p[target] = np.nan
    p["signal_amount_cny"] = pd.to_numeric(p["amount_cny"], errors="coerce").replace([np.inf, -np.inf], np.nan)
    shifted_amt = p.groupby("stock_code", sort=False)["signal_amount_cny"].shift(1)
    p["signal_adv20_cny"] = (
        shifted_amt.groupby(p["stock_code"], sort=False)
        .rolling(20, min_periods=5)
        .mean()
        .droplevel(0)
        .reindex(p.index)
    )
    p["capacity_amount_cny"] = p["signal_adv20_cny"].fillna(p["signal_amount_cny"])

    # A full-sample percentile leaks future liquidity into historical fills.
    # ADV20 itself is lagged above, and this cross-sectional rank only uses
    # securities observable on the signal date.
    p["adv_percentile"] = p.groupby("trade_date")["signal_adv20_cny"].rank(pct=True)
    p["adv_percentile"] = p["adv_percentile"].fillna(0.5)

    # ── Slippage estimate from ADV percentile ──
    p["slippage_bps"] = p["adv_percentile"].map(_estimate_slippage_bps)

    # ── Capacity-based min_amount: scale with liquidity ──
    pct = p["adv_percentile"]
    min_amt = config.min_amount_cny if config is not None else 10_000_000.0
    p["adaptive_min_amount_cny"] = min_amt * np.where(
        pct < 0.3, 2.0,
        np.where(pct < 0.5, 1.5, 1.0)
    )

    p["open_gap"] = p["entry_open"] / p["close"].replace(0, np.nan) - 1
    p["entry_is_suspended"] = p["entry_date"].isna() | (p["entry_volume"].notna() & p["entry_volume"].le(0))
    p["entry_limit_up_locked"] = (
        p["entry_up_limit"].notna()
        & p["entry_open"].ge(p["entry_up_limit"] - 0.005)
    )
    p["entry_limit_down_locked"] = (
        p["entry_down_limit"].notna()
        & p["entry_open"].le(p["entry_down_limit"] + 0.005)
    )
    return p[["stock_code", "trade_date", *next_columns.values(), "signal_amount_cny", "signal_adv20_cny",
               "capacity_amount_cny", "open_gap", "entry_is_suspended", "entry_limit_up_locked", "entry_limit_down_locked",
               "adv_percentile", "slippage_bps", "adaptive_min_amount_cny"]]


def apply_execution(
    signals: pd.DataFrame,
    prices: pd.DataFrame,
    config: ExecutionConfig,
    *,
    calendar: pd.DataFrame | pd.Series | None = None,
    entry_quotes: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Apply T+1 tradability and finite ADV capacity without changing signals."""
    if signals.empty:
        return signals.copy()
    bars = _next_bar(prices, config, calendar)
    sig_in = signals.copy()
    sig_in["signal_date"] = normalize_trade_date_series(sig_in["signal_date"])
    out = sig_in.merge(
        bars,
        left_on=["stock_code", "signal_date"],
        right_on=["stock_code", "trade_date"],
        how="left",
        validate="one_to_one",
    )
    price_col = {"next_open": "entry_open", "next_vwap": "entry_vwap", "next_close": "entry_close"}.get(
        config.entry_model
    )
    if price_col is None:
        raise ValueError(f"unsupported entry model: {config.entry_model}")
    if entry_quotes is not None:
        if config.entry_model != "next_vwap":
            raise ValueError("research entry quotes require a VWAP entry scenario")
        keys = ["stock_code", "entry_date"]
        out = out.merge(entry_quotes, on=keys, how="left", validate="many_to_one")
        price_col = "overlay_entry_price"
    out["entry_price"] = pd.to_numeric(out[price_col], errors="coerce")
    if "tranche_divisor" in out.columns:
        divisor = pd.to_numeric(out["tranche_divisor"], errors="coerce").fillna(out["hold_days"]).clip(lower=1)
    else:
        divisor = out["hold_days"].clip(lower=1)
    out["requested_weight"] = out["target_weight"] / divisor
    out["requested_notional"] = out["requested_weight"] * config.capital_base_cny
    requested_shares = out["requested_notional"] / out["entry_price"].replace(0, np.nan)
    if "order_shares" in out:
        fixed_shares = pd.to_numeric(out["order_shares"], errors="coerce")
        requested_shares = fixed_shares.fillna(requested_shares)
        out["requested_notional"] = (fixed_shares * out["entry_price"]).fillna(out["requested_notional"])
        out["requested_weight"] = out["requested_notional"] / config.capital_base_cny
    out["requested_shares"] = round_entry_shares(requested_shares, out["stock_code"], config.lot_size)
    liquidate = out.get("liquidate", pd.Series(False, index=out.index)).fillna(False)
    safe_req_shares = pd.to_numeric(requested_shares, errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0)
    safe_liq_shares = pd.Series(
        np.where(safe_req_shares > 0.0, np.floor(safe_req_shares), 0.0),
        index=out.index,
        dtype=float,
    )
    out["requested_shares"] = out["requested_shares"].where(~liquidate, safe_liq_shares)
    out["can_enter"] = True
    out["reject_reason"] = ""

    def reject(mask: pd.Series, reason: str) -> None:
        active = mask.fillna(False) & out["can_enter"]
        out.loc[active, "can_enter"] = False
        out.loc[active, "reject_reason"] = reason

    if entry_quotes is not None:
        reject(~(np.isfinite(out["entry_price"]) & out["entry_price"].gt(0)
                 & np.isfinite(out["overlay_volume_shares"]) & out["overlay_volume_shares"].gt(0)),
               "RESEARCH_ENTRY_QUOTE_UNAVAILABLE")
    reject(
        out["entry_date"].isna()
        | out["entry_price"].isna()
        | ~np.isfinite(out["entry_price"])
        | out["entry_price"].le(0),
        "PRICE_MISSING",
    )
    if config.block_entry_suspended:
        reject(out["entry_is_suspended"], "SUSPENDED")
    # Tradability must use the selected execution price, not only the opening
    # price. This matters for next_vwap and next_close at a locked limit.
    selected_up_locked = out["entry_up_limit"].notna() & out["entry_price"].ge(out["entry_up_limit"] - 0.005)
    selected_down_locked = out["entry_down_limit"].notna() & out["entry_price"].le(out["entry_down_limit"] + 0.005)
    if config.block_entry_limit_locked:
        liquidation_order = out.get("action", pd.Series("", index=out.index)).eq("SELL")
        reject(selected_up_locked & ~liquidation_order, "LIMIT_UP_LOCKED")
        reject(selected_down_locked, "LIMIT_DOWN_LOCKED")
    if config.block_static_st:
        reject(out["entry_is_st_static"].astype("boolean").fillna(False).astype(bool), "ST_BLOCKED_STATIC")
    # ── Board-level filters (方向二) ──
    if config.block_b_share:
        stock_code = out["stock_code"].fillna("")
        reject(stock_code.str.contains(r"\.(?:200|900)\d{3}", na=False), "B_SHARE")
    if config.block_star_board:
        stock_code = out["stock_code"].fillna("")
        reject(stock_code.str.contains(r"\.68[89]\d{3}", na=False), "STAR_BOARD")
    if config.block_bj_board:
        stock_code = out["stock_code"].fillna("")
        reject(stock_code.str.match(r"^bj\.", na=False), "BJ_BOARD")
    # ── Direction-aware gap filter (方向二) ──
    if "side" in out.columns:
        _is_long = out["side"].str.lower() == "long"
        _is_short = out["side"].str.lower() == "short"
        reject(_is_long & (out["open_gap"] > config.max_open_gap), "GAP_TOO_HIGH")
        reject(_is_short & (out["open_gap"] < -config.max_open_gap), "GAP_TOO_HIGH")
        reject(~_is_long & ~_is_short, "UNSUPPORTED_SIDE")
    else:
        reject(out["open_gap"].abs() > config.max_open_gap, "GAP_TOO_HIGH")
    # ── Signal-level gap-up protection (方向二) ──
    if "max_open_gap_up" in out.columns:
        effective = out["max_open_gap_up"].copy()
        if "tradeability" in out.columns:
            # Tighten gap threshold for limit-up signal days (tradeability C)
            tightened = effective.notna() & (out["tradeability"] == "C")
            effective = effective.where(~tightened, effective * 0.6)
        reject(effective.notna() & (out["open_gap"] > effective), "GAP_UP_TOO_HIGH")

    # ── Composite gate: gap-up + limit-up combined (方向二) ──
    # When a stock was limit-up on signal day AND has a large T+1 open gap,
    # the entry is likely unfillable -> reject immediately
    if "gap_reject" in out.columns:
        reject(out["gap_reject"].fillna(False), "GAP_AND_LIMIT_UP_COMPOSITE")
    # Open-price limit-lock check applies only when limit-lock blocking is
    # enabled and executing at next_open (selected_up/down_locked already
    # checks next_vwap and next_close against the actual fill price).
    if config.block_entry_limit_locked and config.entry_model == "next_open":
        if "entry_limit_up_locked" in out.columns:
            if "side" in out.columns:
                _is_long = out["side"].str.lower() == "long"
                reject(_is_long & out["entry_limit_up_locked"].fillna(False), "ENTRY_LIMIT_UP_LOCKED")
            else:
                reject(out["entry_limit_up_locked"].fillna(False), "ENTRY_LIMIT_UP_LOCKED")
        if "entry_limit_down_locked" in out.columns:
            if "side" in out.columns:
                _is_short = out["side"].str.lower() == "short"
                reject(_is_short & out["entry_limit_down_locked"].fillna(False), "ENTRY_LIMIT_DOWN_LOCKED")
    reject(out["capacity_amount_cny"].isna() | ~np.isfinite(out["capacity_amount_cny"]), "AMOUNT_MISSING")
    # Use adaptive min amount based on liquidity (方向二)
    effective_min_amount = out.get("adaptive_min_amount_cny", out.get("_adaptive_min_amount"))
    if effective_min_amount is not None and not effective_min_amount.empty:
        reject(out["capacity_amount_cny"] < effective_min_amount.fillna(config.min_amount_cny), "AMOUNT_TOO_LOW_LIQUIDITY_ADJUSTED")
    else:
        reject(out["capacity_amount_cny"] < config.min_amount_cny, "AMOUNT_TOO_LOW")

    out["capacity_notional"] = pd.to_numeric(out["capacity_amount_cny"], errors="coerce") * config.participation_rate
    capacity_shares = out["capacity_notional"] / out["entry_price"].replace(0, np.nan)
    if "order_shares" in out:
        # Frozen share orders cannot assume more liquidity than traded in the
        # simulated execution session, even when trailing ADV was higher.
        session_capacity = np.minimum(
            pd.to_numeric(out["entry_amount_cny"], errors="coerce") / out["entry_price"].replace(0, np.nan),
            pd.to_numeric(out["entry_volume"], errors="coerce"),
        ) * config.participation_rate
        capacity_shares = np.minimum(capacity_shares, session_capacity.fillna(0.0))
    if entry_quotes is not None:
        capacity_shares = np.minimum(capacity_shares, out["overlay_volume_shares"] * config.participation_rate)
    out["capacity_shares"] = round_entry_shares(capacity_shares, out["stock_code"], config.lot_size)
    can_liquidate = liquidate & capacity_shares.ge(out["requested_shares"])
    out["capacity_shares"] = out["capacity_shares"].where(~can_liquidate, out["requested_shares"])
    out["filled_shares"] = np.where(
        out["can_enter"], np.minimum(out["requested_shares"], out["capacity_shares"]), 0.0
    )
    out["filled_notional"] = out["filled_shares"] * out["entry_price"]
    out["filled_weight"] = out["filled_notional"] / config.capital_base_cny
    # ``fill_ratio`` is an execution-coverage metric and must remain bounded
    # by 100%.  Paper fills can later carry an adverse price adjustment, so
    # actual cash spent belongs in the separate notional ratio instead of
    # silently changing the meaning of fill coverage.
    out["share_fill_ratio"] = (
        out["filled_shares"] / out["requested_shares"].replace(0, np.nan)
    ).clip(lower=0.0, upper=1.0)
    out["fill_ratio"] = (
        out["filled_notional"] / out["requested_notional"].replace(0, np.nan)
    ).clip(lower=0.0, upper=1.0)
    out["notional_fill_ratio"] = out["fill_ratio"]
    reject(out["requested_shares"].le(0), "LOT_TOO_SMALL")
    reject(out["filled_shares"].le(0), "ZERO_CAPACITY_LOT")
    out.loc[~out["can_enter"], ["filled_shares", "filled_notional", "filled_weight"]] = 0.0
    out["exit_model"] = config.exit_model
    entry_fee_cny = out["filled_notional"] * config.one_way_cost
    exit_comm_cny = out["filled_notional"] * config.one_way_cost
    if config.min_commission_cny > 0.0:
        pos_fill = out["filled_notional"].gt(0.0)
        entry_fee_cny = entry_fee_cny.where(~pos_fill, np.maximum(entry_fee_cny, config.min_commission_cny))
        exit_comm_cny = exit_comm_cny.where(~pos_fill, np.maximum(exit_comm_cny, config.min_commission_cny))
    exit_fee_cny = exit_comm_cny + out["filled_notional"] * config.sell_stamp_duty_rate
    out["entry_cost"] = entry_fee_cny / config.capital_base_cny
    out["exit_cost"] = exit_fee_cny / config.capital_base_cny
    if config.slippage_mode not in {"adv", "fixed", "none"}:
        raise ValueError(f"unsupported slippage mode: {config.slippage_mode}")
    if config.slippage_mode == "fixed":
        if config.fixed_slippage_bps < 0:
            raise ValueError("fixed_slippage_bps must be non-negative")
        # The shared slippage column is round-trip bps; fixed_slippage_bps is
        # explicitly one-way.
        out["slippage_bps"] = float(config.fixed_slippage_bps) * 2.0
    if config.apply_slippage and config.slippage_mode != "none":
        out["entry_cost"] += out["filled_weight"] * (out["slippage_bps"].fillna(35).values / 20000.0)
        out["exit_cost"] += out["filled_weight"] * (out["slippage_bps"].fillna(35).values / 20000.0)

    # ── Extra fields for accounting layer ──
    out["stop_loss_pct"] = config.stop_loss_pct
    out["trailing_stop_pct"] = config.trailing_stop_pct
    out["ma_stop_window"] = config.ma_stop_window

    out["execution_config"] = (
        f"{config.entry_model}|cost={config.one_way_cost:.6f}|part={config.participation_rate:.4f}|slippage={config.slippage_mode}"
    )
    if entry_quotes is not None:
        out["execution_config"] += "|research_entry_quotes"
    out["scenario_id"] = config.scenario_id
    out["capital_base_cny"] = config.capital_base_cny
    out["entry_model"] = config.entry_model
    out["one_way_cost"] = config.one_way_cost
    out["participation_rate"] = config.participation_rate
    out["lot_size"] = config.lot_size
    out["execution_status"] = np.where(
        out["can_enter"], np.where(out["fill_ratio"].ge(0.999), "FILLED", "PARTIAL"), "REJECTED"
    )
    return out
