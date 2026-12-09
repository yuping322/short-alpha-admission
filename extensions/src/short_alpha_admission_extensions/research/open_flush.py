"""Frozen open-flush signal shared by the event study and SAA replay."""
from __future__ import annotations

import numpy as np
import pandas as pd


def open_flush_mask(
    eligible: np.ndarray,
    gap: np.ndarray,
    relative_recovery: np.ndarray,
    close_position: np.ndarray,
    prior_five_day_return: np.ndarray,
    volume_surge: np.ndarray,
    market_breadth: np.ndarray,
) -> np.ndarray:
    return (
        eligible & (gap <= -.04) & (relative_recovery >= .035) & (close_position >= .80)
        & (prior_five_day_return <= -.06) & (volume_surge >= 1.50) & (market_breadth[:, None] >= .30)
    )


def open_flush_observations(
    panel: pd.DataFrame, sessions: pd.DatetimeIndex,
) -> pd.DataFrame:
    """Calculate the frozen rule on an exact trading-session grid."""
    columns = ["open", "high", "low", "close", "pre_close", "amount_cny", "down_limit", "up_limit"]
    grid = panel.pivot(index="trade_date", columns="stock_code", values=columns).reindex(sessions)
    opening, high, low, close, reference, amount, down, up = (grid[c] for c in columns)
    fresh = close.gt(0) & amount.gt(0)
    prior_amount = amount.shift().rolling(20, min_periods=15).median()
    gross = close.div(reference.where(reference.gt(0))).where(fresh)
    prior_return = np.expm1(np.log(gross).shift().rolling(5, min_periods=5).sum())
    recovery = close.div(opening.where(opening.gt(0))).sub(1)
    relative = recovery.sub(recovery.median(axis=1), axis=0)
    breadth = gross.gt(1).sum(axis=1).div(fresh.sum(axis=1).clip(lower=1))
    eligible = (
        fresh & close.ge(3) & close.gt(down + .01) & down.gt(0) & up.gt(down)
        & fresh.rolling(60, min_periods=1).sum().ge(45) & prior_amount.ge(30_000_000)
    )
    mask = open_flush_mask(
        eligible.to_numpy(), opening.div(reference.where(reference.gt(0))).sub(1).to_numpy(),
        relative.to_numpy(), close.sub(low).div((high - low).where(high.gt(low))).to_numpy(),
        prior_return.to_numpy(), amount.div(prior_amount.where(prior_amount.gt(0))).to_numpy(),
        breadth.to_numpy(),
    )
    day, name = np.nonzero(mask)
    return pd.DataFrame({
        "trade_date": sessions[day], "stock_code": relative.columns[name], "score": relative.to_numpy()[day, name],
    })
