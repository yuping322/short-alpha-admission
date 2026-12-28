"""Decoupled small-capital (<1M CNY) execution adapter for SAA strategies.

Adapts any standard SAA strategy's target score/weight cross-section into an
executable, board-lot-rounded rebalance plan for small personal accounts
(e.g. 300k–500k CNY) without creating separate small-capital strategy variants.

Verified ablation defaults (2023-07 to 2026-12 Full-A backtest):
- ``min_adv_cny=30_000_000.0`` (keep 30M floor; lowering to 10M worsened MDD by ~2-2.6%)
- ``max_price_cny=50.0`` (avoids 1-lot over-concentration on high-priced names)
- ``buffer_multiplier=2.5`` (exit rank buffer: hold existing names ranked <= N * 2.5)
- ``no_trade_band_pct=0.30`` (skip tiny target weight deltas < 30% of slot size)
- ``cash_sweep_symbol="511880.SH"`` (sweep idle cash into money-market ETF)
- ``min_commission_cny=0.0`` (set to 5.0 if account is not exempt from 5 RMB min fee)
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

import numpy as np
import pandas as pd

from .simulator import round_entry_shares


@dataclass(frozen=True)
class SmallCapConfig:
    """Configuration for the decoupled small-capital execution adapter."""

    capital_cny: float = 300_000.0
    max_positions: int = 30
    max_price_cny: float = 50.0
    min_adv_cny: float = 30_000_000.0
    max_industry_weight: float = 0.15
    buffer_multiplier: float = 2.5
    no_trade_band_pct: float = 0.30
    lot_size: int = 100
    commission_rate: float = 0.00015
    min_commission_cny: float = 0.0
    sell_stamp_duty_rate: float = 0.0005
    cash_sweep_symbol: str | None = "511880.SH"
    cash_sweep_min_cny: float = 1000.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.capital_cny) or self.capital_cny <= 0:
            raise ValueError("capital_cny must be positive and finite")
        if isinstance(self.max_positions, bool) or self.max_positions <= 0:
            raise ValueError("max_positions must be a positive integer")
        if not math.isfinite(self.max_price_cny) or self.max_price_cny <= 0:
            raise ValueError("max_price_cny must be positive and finite")
        if not math.isfinite(self.min_adv_cny) or self.min_adv_cny < 0:
            raise ValueError("min_adv_cny must be non-negative and finite")
        if not math.isfinite(self.max_industry_weight) or not (0.0 < self.max_industry_weight <= 1.0):
            raise ValueError("max_industry_weight must be in (0, 1]")
        if not math.isfinite(self.buffer_multiplier) or self.buffer_multiplier < 1.0:
            raise ValueError("buffer_multiplier must be >= 1.0")
        if not math.isfinite(self.no_trade_band_pct) or not (0.0 <= self.no_trade_band_pct < 1.0):
            raise ValueError("no_trade_band_pct must be in [0, 1)")
        if isinstance(self.lot_size, bool) or self.lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")
        if not math.isfinite(self.commission_rate) or self.commission_rate < 0:
            raise ValueError("commission_rate must be non-negative")
        if not math.isfinite(self.min_commission_cny) or self.min_commission_cny < 0:
            raise ValueError("min_commission_cny must be non-negative")
        if not math.isfinite(self.sell_stamp_duty_rate) or self.sell_stamp_duty_rate < 0:
            raise ValueError("sell_stamp_duty_rate must be non-negative")
        if not math.isfinite(self.cash_sweep_min_cny) or self.cash_sweep_min_cny < 0:
            raise ValueError("cash_sweep_min_cny must be non-negative")


def _estimate_fee_cny(notional_cny: float, side: str, config: SmallCapConfig) -> float:
    abs_notional = abs(float(notional_cny))
    if not math.isfinite(abs_notional) or abs_notional <= 0.0:
        return 0.0
    commission = max(abs_notional * config.commission_rate, config.min_commission_cny)
    stamp = abs_notional * config.sell_stamp_duty_rate if side == "SELL" else 0.0
    return commission + stamp


def adapt_small_cap_targets(
    candidates: pd.DataFrame,
    config: SmallCapConfig,
    *,
    current_holdings: Mapping[str, int] | None = None,
    score_col: str = "score",
    price_col: str = "price",
    adv_col: str = "adv20_cny",
    industry_col: str = "industry",
) -> pd.DataFrame:
    """Filter, rank-buffer, and cap a standard SAA cross-section for small accounts.

    Parameters
    ----------
    candidates : pd.DataFrame
        Cross-section containing at least ``stock_code``, ``score_col``, and ``price_col``.
        If ``adv_col`` or ``industry_col`` is present, liquidity and industry caps are enforced.
    config : SmallCapConfig
        Small-capital execution parameters.
    current_holdings : Mapping[str, int], optional
        Currently held share counts keyed by ``stock_code`` (used for exit rank buffer).

    Returns
    -------
    pd.DataFrame
        Selected target portfolio with ``stock_code``, ``rank``, ``price``,
        ``target_weight``, ``target_shares``, ``target_notional_cny``, ``retained_by_buffer``.
    """
    required = {"stock_code", score_col, price_col}
    missing = sorted(required - set(candidates.columns))
    if missing:
        raise ValueError(f"candidates missing required columns: {missing}")

    empty_cols = [
        "stock_code", "industry", "rank", "score", "price",
        "target_weight", "target_shares", "target_notional_cny", "retained_by_buffer",
    ]
    if candidates.empty:
        return pd.DataFrame(columns=empty_cols)

    df = candidates.copy()
    df["stock_code"] = df["stock_code"].astype(str)
    df["_score"] = pd.to_numeric(df[score_col], errors="coerce")
    df["_price"] = pd.to_numeric(df[price_col], errors="coerce")
    df = df.dropna(subset=["_score", "_price"])
    df = df[np.isfinite(df["_score"]) & np.isfinite(df["_price"]) & (df["_price"] > 0.0)]

    # 1. Price cap (prevents 1-lot over-concentration in 300k–500k accounts)
    df = df[df["_price"] <= config.max_price_cny]

    # 2. Liquidity floor (keep 30M ADV default; do not degrade to 10M)
    if adv_col in df.columns:
        adv_vals = pd.to_numeric(df[adv_col], errors="coerce")
        df = df[adv_vals.ge(config.min_adv_cny).fillna(False)]

    if df.empty:
        return pd.DataFrame(columns=empty_cols)

    df = df.drop_duplicates(subset=["stock_code"], keep="first")
    df = df.sort_values(["_score", "stock_code"], ascending=[False, True]).reset_index(drop=True)
    df["rank"] = np.arange(1, len(df) + 1, dtype=int)

    if industry_col in df.columns:
        df["_industry"] = df[industry_col].astype("string").fillna("UNKNOWN").str.strip()
        df.loc[df["_industry"].eq(""), "_industry"] = "UNKNOWN"
    else:
        df["_industry"] = "UNKNOWN"

    held_codes = {str(k) for k, v in (current_holdings or {}).items() if int(v) > 0}
    exit_rank = int(round(config.max_positions * config.buffer_multiplier))
    max_per_industry = max(1, int(math.floor(config.max_positions * config.max_industry_weight + 1e-9)))

    selected_idx: list[int] = []
    retained_flags: dict[int, bool] = {}
    industry_counts: dict[str, int] = {}

    def _can_add(ind: str) -> bool:
        if industry_col not in df.columns or ind == "UNKNOWN":
            return True
        return industry_counts.get(ind, 0) < max_per_industry

    # Step A: Keep currently held names within the exit rank buffer
    for idx, row in df.iterrows():
        if len(selected_idx) >= config.max_positions:
            break
        if row["stock_code"] in held_codes and int(row["rank"]) <= exit_rank:
            ind = str(row["_industry"])
            if _can_add(ind):
                selected_idx.append(idx)
                retained_flags[idx] = True
                industry_counts[ind] = industry_counts.get(ind, 0) + 1

    # Step B: Fill remaining slots from highest-ranked non-selected names
    selected_set = set(selected_idx)
    for idx, row in df.iterrows():
        if len(selected_idx) >= config.max_positions:
            break
        if idx in selected_set:
            continue
        ind = str(row["_industry"])
        if _can_add(ind):
            selected_idx.append(idx)
            selected_set.add(idx)
            retained_flags[idx] = False
            industry_counts[ind] = industry_counts.get(ind, 0) + 1

    if not selected_idx:
        return pd.DataFrame(columns=empty_cols)

    picked = df.loc[selected_idx].sort_values("rank").reset_index(drop=False)
    n = len(picked)
    raw_weight = 1.0 / n
    raw_notional = config.capital_cny * raw_weight
    raw_shares = pd.Series(raw_notional / picked["_price"], index=picked.index)
    lot_shares = round_entry_shares(raw_shares, picked["stock_code"], config.lot_size).astype(int)

    # Drop any position that cannot afford even 1 exchange minimum lot
    keep = lot_shares > 0
    picked = picked.loc[keep].reset_index(drop=True)
    lot_shares = lot_shares.loc[keep].reset_index(drop=True)

    target_notional = lot_shares.astype(float) * picked["_price"].astype(float)
    target_weight = target_notional / config.capital_cny

    out = pd.DataFrame({
        "stock_code": picked["stock_code"].astype(str),
        "industry": picked["_industry"].astype(str),
        "rank": picked["rank"].astype(int),
        "score": picked["_score"].astype(float),
        "price": picked["_price"].astype(float),
        "target_weight": target_weight.astype(float),
        "target_shares": lot_shares.astype(int),
        "target_notional_cny": target_notional.astype(float),
        "retained_by_buffer": picked["index"].map(lambda i: bool(retained_flags.get(i, False))),
    })
    return out[empty_cols]


def build_small_cap_rebalance_plan(
    candidates: pd.DataFrame,
    config: SmallCapConfig,
    *,
    current_holdings: Mapping[str, int] | None = None,
    price_map: Mapping[str, float] | None = None,
    score_col: str = "score",
    price_col: str = "price",
    adv_col: str = "adv20_cny",
    industry_col: str = "industry",
) -> dict[str, object]:
    """Build a complete small-capital rebalance order plan with no-trade band and cash sweep.

    Returns a dictionary containing:
    - ``targets``: DataFrame from :func:`adapt_small_cap_targets`
    - ``orders``: DataFrame of BUY/SELL orders after applying ``no_trade_band_pct``
    - ``cash_sweep``: dict describing leftover cash swept into ``cash_sweep_symbol``
    - ``summary``: dict with capital utilization, estimated fees, and skipped count
    """
    held = {str(k): int(v) for k, v in (current_holdings or {}).items() if int(v) > 0}
    targets = adapt_small_cap_targets(
        candidates,
        config,
        current_holdings=held,
        score_col=score_col,
        price_col=price_col,
        adv_col=adv_col,
        industry_col=industry_col,
    )

    prices: dict[str, float] = {}
    for k, v in (price_map or {}).items():
        if v is None or isinstance(v, bool):
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if np.isfinite(fv) and fv > 0:
            prices[str(k)] = fv
    if not candidates.empty and {"stock_code", price_col}.issubset(candidates.columns):
        px_series = pd.to_numeric(candidates[price_col], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        for code, px in zip(candidates["stock_code"].astype(str).tolist(), px_series.tolist()):
            if np.isfinite(px) and px > 0:
                prices.setdefault(code, float(px))

    target_shares_map = {
        str(row.stock_code): int(row.target_shares) for row in targets.itertuples(index=False)
    }
    all_codes = sorted(set(held) | set(target_shares_map))
    slot_notional = config.capital_cny / max(1, len(targets) or config.max_positions)
    band_cny = slot_notional * config.no_trade_band_pct

    order_rows: list[dict[str, object]] = []
    skipped_band_count = 0
    total_fee_cny = 0.0
    final_shares: dict[str, int] = dict(held)

    for code in all_codes:
        cur = held.get(code, 0)
        tgt = target_shares_map.get(code, 0)
        delta = tgt - cur
        if delta == 0:
            continue
        px = prices.get(code, 0.0)
        if px <= 0.0:
            continue
        delta_notional = abs(delta) * px

        # Skip tiny adjustments only when keeping the stock in the portfolio
        if cur > 0 and tgt > 0 and delta_notional < band_cny:
            skipped_band_count += 1
            continue

        side = "BUY" if delta > 0 else "SELL"
        fee = _estimate_fee_cny(delta_notional, side, config)
        total_fee_cny += fee
        final_shares[code] = tgt
        if final_shares[code] <= 0:
            final_shares.pop(code, None)
        order_rows.append({
            "stock_code": code,
            "side": side,
            "current_shares": cur,
            "target_shares": tgt,
            "delta_shares": delta,
            "price": px,
            "notional_cny": round(delta_notional, 2),
            "estimated_fee_cny": round(fee, 2),
        })

    orders = pd.DataFrame(
        order_rows,
        columns=[
            "stock_code", "side", "current_shares", "target_shares",
            "delta_shares", "price", "notional_cny", "estimated_fee_cny",
        ],
    )
    invested_cny = sum(sh * prices.get(code, 0.0) for code, sh in final_shares.items())
    idle_cash_cny = max(0.0, config.capital_cny - invested_cny - total_fee_cny)
    sweep_active = bool(config.cash_sweep_symbol and idle_cash_cny >= config.cash_sweep_min_cny)

    cash_sweep = {
        "symbol": config.cash_sweep_symbol if sweep_active else None,
        "amount_cny": round(idle_cash_cny, 2) if sweep_active else 0.0,
        "active": sweep_active,
    }
    summary = {
        "capital_cny": config.capital_cny,
        "target_positions": int(len(targets)),
        "final_positions": int(len(final_shares)),
        "invested_cny": round(invested_cny, 2),
        "invested_ratio": round(invested_cny / config.capital_cny, 4),
        "idle_cash_cny": round(idle_cash_cny, 2),
        "idle_cash_ratio": round(idle_cash_cny / config.capital_cny, 4),
        "order_count": int(len(orders)),
        "skipped_no_trade_band": int(skipped_band_count),
        "estimated_total_fee_cny": round(total_fee_cny, 2),
        "min_commission_cny": config.min_commission_cny,
    }
    return {
        "targets": targets,
        "orders": orders,
        "cash_sweep": cash_sweep,
        "summary": summary,
    }
