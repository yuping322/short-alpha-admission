from __future__ import annotations

"""Shared A-share lot-sizing, affordability, commission, and dynamic cap primitives.

Used by both `execution/simulator.py` (historical replay) and `paper/rebalance.py`
(daily paper trading) so lot-rounding, STAR/BSE exchange rules, tranche_divisor,
and dynamic risk caps stay 100% aligned.
"""

import math
import re

import numpy as np
import pandas as pd

STAR_PATTERN = re.compile(r"^sh\.68[89]\d{3}$")
BSE_PATTERN = re.compile(r"^bj\.(?:43|83|87|88|92)\d{4}$")

DEFAULT_LOT_SIZE = 100
DEFAULT_STAR_LOT_SIZE = 200
DEFAULT_MIN_COMMISSION_CNY = 5.0


def is_star_code(stock_code: str) -> bool:
    return bool(STAR_PATTERN.match(str(stock_code)))


def is_bse_code(stock_code: str) -> bool:
    return bool(BSE_PATTERN.match(str(stock_code)))


def min_entry_lot(
    stock_code: str,
    *,
    lot_size: int = DEFAULT_LOT_SIZE,
    star_lot_size: int = DEFAULT_STAR_LOT_SIZE,
) -> int:
    """Minimum buyable entry shares for A-share mainboard (100), STAR (200), or BSE (100)."""
    if is_star_code(stock_code):
        return int(star_lot_size)
    return int(lot_size)


def whole_shares(raw: float) -> int:
    """Allow one representable step for division rounding at an integer."""
    if not math.isfinite(raw) or raw <= 0:
        return 0
    return math.floor(math.nextafter(raw, math.inf))


def round_a_share_entry_shares(
    shares: pd.Series,
    stock_codes: pd.Series,
    *,
    lot_size: int = DEFAULT_LOT_SIZE,
    star_lot_size: int = DEFAULT_STAR_LOT_SIZE,
) -> pd.Series:
    """Vectorized exchange-compliant A-share entry share rounding.

    Rules:
    - Mainboard / ChiNext: integer multiples of `lot_size` (100 shares).
    - STAR (`sh.688*` / `sh.689*`): minimum `star_lot_size` (200 shares), 1-share increment above.
    - BSE (`bj.43/83/87/88/92*`): minimum `lot_size` (100 shares), 1-share increment above.
    """
    if lot_size <= 0 or star_lot_size <= 0:
        raise ValueError("lot_size and star_lot_size must be positive integers")
    codes = stock_codes.astype(str)
    star = codes.str.fullmatch(STAR_PATTERN)
    bse = codes.str.fullmatch(BSE_PATTERN)
    raw = pd.to_numeric(shares, errors="coerce").astype(float)
    raw = raw.where(np.isfinite(raw) & (raw > 0), 0.0)
    whole_shares = np.floor(np.nextafter(raw, np.inf))
    base = (np.floor(whole_shares / lot_size) * lot_size).where(
        ~bse,
        whole_shares.where(whole_shares.ge(lot_size), 0.0),
    )
    return base.where(
        ~star,
        whole_shares.where(whole_shares.ge(star_lot_size), 0.0),
    )


def round_single_entry_shares(
    raw_shares: float,
    stock_code: str,
    *,
    lot_size: int = DEFAULT_LOT_SIZE,
    star_lot_size: int = DEFAULT_STAR_LOT_SIZE,
) -> int:
    """Scalar exchange-compliant A-share entry share rounding matching `round_a_share_entry_shares`."""
    if lot_size <= 0 or star_lot_size <= 0:
        raise ValueError("lot_size and star_lot_size must be positive integers")
    if not math.isfinite(raw_shares) or raw_shares <= 0.0:
        return 0
    whole = whole_shares(raw_shares)
    if is_star_code(stock_code):
        return whole if whole >= star_lot_size else 0
    if is_bse_code(stock_code):
        return whole if whole >= lot_size else 0
    return (whole // lot_size) * lot_size


def is_slot_affordable(
    price: float,
    slot_budget_cny: float,
    stock_code: str,
    *,
    lot_size: int = DEFAULT_LOT_SIZE,
    star_lot_size: int = DEFAULT_STAR_LOT_SIZE,
    buffer_ratio: float = 1.0,
) -> bool:
    """Check whether `slot_budget_cny` can afford at least one exchange minimum lot."""
    if not math.isfinite(price) or price <= 0.0:
        return True
    if not math.isfinite(slot_budget_cny) or slot_budget_cny <= 0.0:
        return False
    min_lot = min_entry_lot(stock_code, lot_size=lot_size, star_lot_size=star_lot_size)
    return (price * min_lot) <= (slot_budget_cny * float(buffer_ratio))


def compute_commission_cny(
    notional_cny: float,
    *,
    commission_bps: float = 2.5,
    min_commission_cny: float = DEFAULT_MIN_COMMISSION_CNY,
) -> float:
    """Compute A-share broker commission with minimum floor (default 5 CNY)."""
    val = abs(float(notional_cny))
    if not math.isfinite(val) or val <= 0.0:
        return 0.0
    bps = float(commission_bps)
    floor = float(min_commission_cny)
    if not math.isfinite(bps) or bps < 0.0 or not math.isfinite(floor) or floor < 0.0:
        raise ValueError("commission_bps and min_commission_cny must be finite and non-negative")
    return max(val * bps / 10_000.0, floor)


def resolve_tranche_divisor(
    frame: pd.DataFrame,
    *,
    fallback_col: str = "hold_days",
    default: float = 1.0,
) -> pd.Series:
    """Resolve effective `tranche_divisor` (>= 1) for periodic vs staggered rebalancing."""
    if "tranche_divisor" in frame.columns:
        fallback = (
            pd.to_numeric(frame[fallback_col], errors="coerce").fillna(default)
            if fallback_col in frame.columns
            else default
        )
        return pd.to_numeric(frame["tranche_divisor"], errors="coerce").fillna(fallback).clip(lower=1.0)
    if fallback_col in frame.columns:
        return pd.to_numeric(frame[fallback_col], errors="coerce").fillna(default).clip(lower=1.0)
    return pd.Series(float(default), index=frame.index)


def apply_dynamic_weight_caps(
    weights: pd.Series,
    *,
    max_single_name_weight: float | None = None,
    industries: pd.Series | None = None,
    max_industry_weight: float | None = None,
) -> pd.Series:
    """Apply dynamic single-name and industry weight caps (never hardcoding 5%/6%/20%)."""
    out = (
        pd.to_numeric(weights, errors="coerce")
        .replace([np.inf, -np.inf], np.nan)
        .fillna(0.0)
        .clip(lower=0.0)
        .copy()
    )
    if (
        max_single_name_weight is not None
        and math.isfinite(float(max_single_name_weight))
        and float(max_single_name_weight) > 0.0
    ):
        out = out.clip(upper=float(max_single_name_weight))
    if (
        max_industry_weight is not None
        and math.isfinite(float(max_industry_weight))
        and float(max_industry_weight) > 0.0
        and industries is not None
    ):
        cap = float(max_industry_weight)
        ind = industries.reindex(out.index).astype(str)
        by_ind = out.groupby(ind).transform("sum")
        scale = pd.Series(1.0, index=out.index)
        over = by_ind > cap
        scale.loc[over] = cap / by_ind.loc[over]
        out = out * scale
    return out
