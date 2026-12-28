"""Standalone event-driven 09:25 call-auction & T+1 intraday replay engine (Track A2).

Intentionally decoupled from daily ``LocalTushareProvider`` and ``daily_pnl``
so auction/intraday microstructure strategies (first-board low-open,
weak-to-strong, turn-strong-after-break) are tested with exact A-share rules
and avoid all 6 common JoinQuant backtest pitfalls:
  1. Zero future-bar peek (T-1/T-2 pre-screen + T 09:25 auction only).
  2. Strict A-share T+1 (never exits on entry day T).
  3. No phantom fills on one-word limit-up entries or limit-down locked exits.
  4. Exact 100-share board-lot rounding & cash ledger (no over-allocation).
  5. Explicit commission (min ¥5), sell stamp duty (5 bps default), & slippage.
  6. Checkpoint-based T+1 exit state machine (09:30 / 11:25 / 14:50) with
     limit-up hold extension and limit-down lock carry-over.
"""

from __future__ import annotations
from typing import Any

from dataclasses import dataclass

import numpy as np
import pandas as pd


POOL_OPEN_PCT_BOUNDS: dict[str, tuple[float, float]] = {
    "first_board_low_open": (-0.04, 0.02),
    "weak_to_strong": (0.01, 0.06),
    "turn_strong_after_break": (0.00, 0.05),
}


@dataclass(frozen=True)
class AuctionReplayConfig:
    initial_cash_cny: float = 1_000_000.0
    max_positions: int = 3
    max_position_weight: float = 0.30
    min_auc_vol_ratio: float = 0.03
    commission_rate: float = 0.00025
    min_commission_cny: float = 5.0
    stamp_duty_rate: float = 0.0005  # Post-2023-08-28 A-share sell stamp duty
    slippage_bps: float = 10.0
    lot_size: int = 100
    stop_loss_pct: float = 0.05
    profit_take_pct: float = 0.05
    max_hold_days: int = 3


@dataclass(frozen=True)
class AuctionReplayResult:
    trades: pd.DataFrame
    daily_nav: pd.DataFrame
    summary: dict[str, float | int]


def build_prescreen_pools(daily_bars: pd.DataFrame) -> pd.DataFrame:
    """Build strictly causal T-1/T-2 pre-screen pools for next-session 09:25 auction.

    Expects ``daily_bars`` with columns:
    ``[stock_code, trade_date, open, high, low, close, volume, up_limit, down_limit]``
    and optional ``is_st``.

    Returns a DataFrame indexed by ``(signal_date, stock_code)`` with pool flags:
    ``first_board_low_open``, ``weak_to_strong``, ``turn_strong_after_break``,
    ``prev_close``, ``prev_volume``. Values on ``signal_date = T-1`` are used to
    screen the next trading session ``T``.
    """
    if daily_bars.empty:
        return pd.DataFrame()

    df = daily_bars.copy()
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce").astype("datetime64[ns]")
    df = df.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    for col in ("open", "high", "low", "close", "volume", "up_limit", "down_limit"):
        df[col] = pd.to_numeric(df[col], errors="coerce")

    is_st = df["is_st"].fillna(False).astype(bool) if "is_st" in df.columns else pd.Series(False, index=df.index)
    g = df.groupby("stock_code", group_keys=False)

    hit_up = df["up_limit"].notna() & df["close"].ge(df["up_limit"] * 0.998)
    touched_up = df["up_limit"].notna() & df["high"].ge(df["up_limit"] * 0.998)
    broken_board = touched_up & df["close"].lt(df["up_limit"] * 0.995)
    not_down_lock = ~(df["down_limit"].notna() & df["low"].le(df["down_limit"] * 1.005))

    prev_hit_up = hit_up.groupby(df["stock_code"], group_keys=False).shift(1, fill_value=False).astype(bool)
    prev_close = g["close"].shift(1)
    ret1 = (df["close"] / prev_close.replace(0.0, np.nan)) - 1.0

    # Pool 1: True first board on T-1 (limit-up on T-1, NOT limit-up on T-2)
    pool_first_board = hit_up & (~prev_hit_up) & (~is_st) & df["volume"].gt(0.0)
    # Pool 2: Weak-to-strong candidate (broken board or strong >=5% bar on T-1, not sealed)
    pool_weak_to_strong = (broken_board | (ret1.ge(0.05) & (~hit_up))) & (~is_st) & df["volume"].gt(0.0)
    # Pool 3: Turn-strong-after-break (limit-up on T-2, pullback/non-limit on T-1, not down-locked)
    pool_turn_strong = prev_hit_up & (~hit_up) & not_down_lock & (~is_st) & df["volume"].gt(0.0)

    out = pd.DataFrame({
        "signal_date": df["trade_date"],
        "stock_code": df["stock_code"].astype(str),
        "first_board_low_open": pool_first_board.astype(bool),
        "weak_to_strong": pool_weak_to_strong.astype(bool),
        "turn_strong_after_break": pool_turn_strong.astype(bool),
        "prev_close": df["close"],
        "prev_volume": df["volume"],
    })
    any_pool = (
        out["first_board_low_open"]
        | out["weak_to_strong"]
        | out["turn_strong_after_break"]
    )
    return out.loc[any_pool].reset_index(drop=True)


def _calc_fee(notional: float, *, is_sell: bool, cfg: AuctionReplayConfig) -> float:
    comm = max(float(cfg.min_commission_cny), notional * float(cfg.commission_rate))
    stamp = notional * float(cfg.stamp_duty_rate) if is_sell else 0.0
    return comm + stamp


def run_auction_replay(
    daily_bars: pd.DataFrame,
    auction_quotes: pd.DataFrame,
    intraday_checkpoints: pd.DataFrame,
    *,
    pools: tuple[str, ...] = ("first_board_low_open", "weak_to_strong", "turn_strong_after_break"),
    config: AuctionReplayConfig | None = None,
) -> AuctionReplayResult:
    """Run strictly causal 09:25 auction entry + T+1 (09:30/11:25/14:50) exit replay.

    Parameters
    ----------
    daily_bars : pd.DataFrame
        Columns: ``[stock_code, trade_date, open, high, low, close, volume, up_limit, down_limit]``
        (optional ``is_st``).
    auction_quotes : pd.DataFrame
        09:25 call auction snapshot per ``(trade_date, stock_code)``:
        ``[trade_date, stock_code, open_price, auction_volume]``.
    intraday_checkpoints : pd.DataFrame
        Intraday checkpoint prices per ``(trade_date, stock_code)``:
        ``[trade_date, stock_code, px_0930, px_1125, px_1450]``.
    """
    cfg = config or AuctionReplayConfig()
    if not np.isfinite(float(cfg.initial_cash_cny)) or float(cfg.initial_cash_cny) <= 0.0:
        raise ValueError("initial_cash_cny must be finite and positive")
    if int(cfg.lot_size) <= 0:
        raise ValueError("lot_size must be positive")
    if daily_bars.empty or auction_quotes.empty:
        return AuctionReplayResult(
            trades=pd.DataFrame(),
            daily_nav=pd.DataFrame(),
            summary={"n_trades": 0, "total_return": 0.0, "max_drawdown": 0.0, "win_rate": 0.0},
        )

    db = daily_bars.copy()
    db["trade_date"] = pd.to_datetime(db["trade_date"], errors="coerce").astype("datetime64[ns]")
    aq = auction_quotes.copy()
    aq["trade_date"] = pd.to_datetime(aq["trade_date"], errors="coerce").astype("datetime64[ns]")
    ic = intraday_checkpoints.copy()
    ic["trade_date"] = pd.to_datetime(ic["trade_date"], errors="coerce").astype("datetime64[ns]")

    prescreen = build_prescreen_pools(db)
    sessions = sorted(db["trade_date"].dropna().unique())
    if len(sessions) < 2:
        return AuctionReplayResult(
            trades=pd.DataFrame(),
            daily_nav=pd.DataFrame(),
            summary={"n_trades": 0, "total_return": 0.0, "max_drawdown": 0.0, "win_rate": 0.0},
        )

    # Index lookups for O(1) per-session access.
    bar_map: dict[tuple[pd.Timestamp, str], dict[str, float]] = {}
    for row in db.itertuples(index=False):
        bar_map[(row.trade_date, str(row.stock_code))] = {
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": float(row.volume),
            "up_limit": float(row.up_limit) if pd.notna(row.up_limit) else np.nan,
            "down_limit": float(row.down_limit) if pd.notna(row.down_limit) else np.nan,
        }

    auc_by_date: dict[pd.Timestamp, pd.DataFrame] = {
        dt: grp.copy() for dt, grp in aq.groupby("trade_date", sort=False)
    }
    chk_map: dict[tuple[pd.Timestamp, str], dict[str, float]] = {}
    for row in ic.itertuples(index=False):
        chk_map[(row.trade_date, str(row.stock_code))] = {
            "px_0930": float(row.px_0930),
            "px_1125": float(row.px_1125),
            "px_1450": float(row.px_1450),
        }
    pre_by_date: dict[pd.Timestamp, pd.DataFrame] = (
        {dt: grp.copy() for dt, grp in prescreen.groupby("signal_date", sort=False)}
        if not prescreen.empty else {}
    )

    cash = float(cfg.initial_cash_cny)
    slip_rate = float(cfg.slippage_bps) / 10_000.0
    positions: dict[str, dict[str, Any]] = {}
    trade_log: list[dict[str, object]] = []
    nav_rows: list[dict[str, object]] = []

    for s_idx, today in enumerate(sessions):
        prev_day = sessions[s_idx - 1] if s_idx > 0 else None

        # ── Step 1: 09:25 Call-Auction Entry from T-1 Pre-Screen Pools (using overnight cash/slots) ──
        if prev_day is not None and len(positions) < int(cfg.max_positions):
            pre_df = pre_by_date.get(prev_day)
            auc_df = auc_by_date.get(today)
            if pre_df is not None and auc_df is not None and not pre_df.empty and not auc_df.empty:
                merged = pre_df.merge(auc_df, on="stock_code", how="inner")
                candidates: list[tuple[float, str, str, float]] = []
                for row in merged.itertuples(index=False):
                    code = str(row.stock_code)
                    if code in positions:
                        continue
                    bar = bar_map.get((today, code))
                    if bar is None or bar["volume"] <= 0.0:
                        continue
                    open_px = float(row.open_price)
                    auc_vol = float(row.auction_volume)
                    prev_close = float(row.prev_close)
                    prev_vol = float(row.prev_volume)
                    if not all(
                        np.isfinite(v) and v > 0.0
                        for v in (open_px, prev_close, prev_vol, auc_vol)
                    ):
                        continue
                    # Block one-word limit-up or limit-down at 09:25 open
                    if np.isfinite(bar["up_limit"]) and open_px >= bar["up_limit"] * 0.998:
                        continue
                    if np.isfinite(bar["down_limit"]) and open_px <= bar["down_limit"] * 1.002:
                        continue
                    auc_vol_ratio = auc_vol / prev_vol
                    if not np.isfinite(auc_vol_ratio) or auc_vol_ratio < float(cfg.min_auc_vol_ratio):
                        continue
                    open_pct = open_px / prev_close - 1.0

                    matched_pool = None
                    for pool_name in pools:
                        if bool(getattr(row, pool_name, False)):
                            lo, hi = POOL_OPEN_PCT_BOUNDS[pool_name]
                            if lo <= open_pct <= hi:
                                matched_pool = pool_name
                                break
                    if matched_pool is not None:
                        candidates.append((auc_vol_ratio, code, matched_pool, open_px))

                candidates.sort(key=lambda item: (-item[0], item[1]))
                free_slots = int(cfg.max_positions) - len(positions)
                # Compute current equity for position sizing before entries
                pos_mv = 0.0
                for c, p in positions.items():
                    _b = bar_map.get((today, c))
                    _op = _b["open"] if _b is not None else float("nan")
                    _px = _op if (np.isfinite(_op) and _op > 0.0) else float(p["entry_price"])
                    pos_mv += int(p["shares"]) * _px
                equity_est = cash + pos_mv
                target_slot_cny = equity_est * float(cfg.max_position_weight)

                for _, code, matched_pool, open_px in candidates[:free_slots]:
                    fill_px = open_px * (1.0 + slip_rate)
                    budget = min(target_slot_cny, cash)
                    if not np.isfinite(budget) or budget <= 0.0 or not np.isfinite(fill_px) or fill_px <= 0.0:
                        continue
                    max_shares = int(np.floor(budget / (fill_px * (1.0 + float(cfg.commission_rate))) / cfg.lot_size) * cfg.lot_size)
                    if max_shares < cfg.lot_size:
                        continue
                    notional = max_shares * fill_px
                    fee = _calc_fee(notional, is_sell=False, cfg=cfg)
                    total_cost = notional + fee
                    while total_cost > cash + 1e-6 and max_shares >= cfg.lot_size:
                        max_shares -= cfg.lot_size
                        notional = max_shares * fill_px
                        fee = _calc_fee(notional, is_sell=False, cfg=cfg)
                        total_cost = notional + fee
                    if max_shares < cfg.lot_size or total_cost > cash + 1e-6:
                        continue
                    cash -= total_cost
                    positions[code] = {
                        "pool": matched_pool,
                        "entry_date": today,
                        "entry_price": fill_px,
                        "shares": max_shares,
                        "entry_cost_total": total_cost,
                        "hold_days": 0,
                        "last_state": "entered_0925",
                    }

        # ── Step 2: T+1 Intraday Exit State Machine (09:30 / 11:25 / 14:50; skips today's entries) ──
        for code in list(positions):
            pos = positions[code]
            if pos["entry_date"] == today:
                continue  # Strict A-share T+1
            bar = bar_map.get((today, code))
            if bar is None or not np.isfinite(bar["volume"]) or bar["volume"] <= 0.0:
                pos["hold_days"] = int(pos["hold_days"]) + 1
                continue

            chk = chk_map.get((today, code), {
                "px_0930": bar["open"],
                "px_1125": (bar["open"] + bar["close"]) * 0.5,
                "px_1450": bar["close"],
            })
            up_lim = bar["up_limit"]
            dn_lim = bar["down_limit"]
            entry_px = float(pos["entry_price"])
            pos["hold_days"] = int(pos["hold_days"]) + 1

            exit_px: float | None = None
            exit_reason = ""
            exit_cp = ""

            # 09:30 stop check
            px_0930 = chk["px_0930"]
            if np.isfinite(px_0930) and px_0930 > 0.0:
                dn_lock_0930 = np.isfinite(dn_lim) and px_0930 <= dn_lim * 1.002
                if not dn_lock_0930 and px_0930 <= entry_px * (1.0 - float(cfg.stop_loss_pct)):
                    exit_px, exit_reason, exit_cp = px_0930, "stop_loss_0930", "09:30"

            # 11:25 profit-take or stop check (only if not sealed at limit-up)
            if exit_px is None:
                px_1125 = chk["px_1125"]
                if np.isfinite(px_1125) and px_1125 > 0.0:
                    up_lock_1125 = np.isfinite(up_lim) and px_1125 >= up_lim * 0.998
                    dn_lock_1125 = np.isfinite(dn_lim) and px_1125 <= dn_lim * 1.002
                    if not up_lock_1125 and not dn_lock_1125:
                        if px_1125 >= entry_px * (1.0 + float(cfg.profit_take_pct)):
                            exit_px, exit_reason, exit_cp = px_1125, "profit_take_1125", "11:25"
                        elif px_1125 <= entry_px * (1.0 - float(cfg.stop_loss_pct)):
                            exit_px, exit_reason, exit_cp = px_1125, "stop_loss_1125", "11:25"

            # 14:50 end-of-day state transition
            if exit_px is None:
                px_1450 = chk["px_1450"]
                if not np.isfinite(px_1450) or px_1450 <= 0.0:
                    pos["last_state"] = "missing_1450_price"
                else:
                    up_lock_1450 = np.isfinite(up_lim) and px_1450 >= up_lim * 0.998
                    dn_lock_1450 = np.isfinite(dn_lim) and px_1450 <= dn_lim * 1.002
                    if dn_lock_1450:
                        # Limit-down locked: cannot sell, carry over to next session.
                        pos["last_state"] = "limit_down_locked"
                    elif up_lock_1450 and int(pos["hold_days"]) < int(cfg.max_hold_days):
                        # Sealed at limit-up: hold into next session.
                        pos["last_state"] = "limit_up_hold"
                    else:
                        exit_px = px_1450
                        exit_cp = "14:50"
                        exit_reason = (
                            "max_hold_exit_1450"
                            if int(pos["hold_days"]) >= int(cfg.max_hold_days)
                            else "eod_1450_exit"
                        )

            if exit_px is not None:
                fill_px = exit_px * (1.0 - slip_rate)
                shares = int(pos["shares"])
                proceeds = shares * fill_px
                fee = _calc_fee(proceeds, is_sell=True, cfg=cfg)
                cash += proceeds - fee
                net_pnl = (proceeds - fee) - float(pos["entry_cost_total"])
                trade_log.append({
                    "stock_code": code,
                    "pool": pos["pool"],
                    "entry_date": pos["entry_date"],
                    "exit_date": today,
                    "exit_checkpoint": exit_cp,
                    "exit_reason": exit_reason,
                    "shares": shares,
                    "entry_price": entry_px,
                    "exit_price": fill_px,
                    "net_pnl_cny": net_pnl,
                    "net_return": net_pnl / float(pos["entry_cost_total"]),
                    "hold_days": int(pos["hold_days"]),
                })
                del positions[code]

        # ── Step 3: Mark-to-Market EOD NAV ──
        eod_mv = 0.0
        for code, pos in positions.items():
            bar = bar_map.get((today, code))
            _cl = bar["close"] if bar is not None else float("nan")
            mark_px = _cl if (np.isfinite(_cl) and _cl > 0.0) else float(pos["entry_price"])
            eod_mv += int(pos["shares"]) * mark_px
        nav_rows.append({
            "trade_date": today,
            "cash_cny": cash,
            "market_value_cny": eod_mv,
            "equity_cny": cash + eod_mv,
            "n_positions": len(positions),
        })

    trades_df = pd.DataFrame(trade_log)
    nav_df = pd.DataFrame(nav_rows)
    if not nav_df.empty:
        eq = nav_df["equity_cny"].astype(float)
        nav_df["nav"] = eq / float(cfg.initial_cash_cny)
        total_return = float(nav_df["nav"].iloc[-1] - 1.0)
        dd = nav_df["nav"] / nav_df["nav"].cummax().clip(lower=1e-12) - 1.0
        max_dd = float(dd.min())
    else:
        total_return = 0.0
        max_dd = 0.0
    win_rate = float((trades_df["net_pnl_cny"] > 0).mean()) if not trades_df.empty else 0.0
    summary = {
        "n_trades": int(len(trades_df)),
        "total_return": total_return,
        "max_drawdown": max_dd,
        "win_rate": win_rate,
    }
    return AuctionReplayResult(trades=trades_df, daily_nav=nav_df, summary=summary)
