"""Point-in-time micro-cap consistency overlay from JoinQuant post 47349."""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique


def consistency_gate(universe: pd.DataFrame, benchmark: pd.Series) -> pd.DataFrame:
    """Compute a close-known gate from daily universe rows and index closes.

    Include ineligible rows in the universe so the 5% basket size uses the
    entire contemporaneous pool. ``daily_return`` is a decimal. ``eligible``
    is a caller-supplied PIT listing, board, suspension and ST screen.
    """
    universe = require_unique(universe, ["trade_date", "stock_code"], "consistency universe")
    pool_size = universe.groupby("trade_date").size()
    basket_size = pool_size.mul(.05).round().astype(int)
    usable = universe.loc[
        universe["eligible"].eq(True)
        & np.isfinite(universe["market_cap_cny"])
        & universe["market_cap_cny"].gt(0)
        & np.isfinite(universe["daily_return"])
        & universe["daily_return"].gt(-1)
    ].sort_values(["trade_date", "market_cap_cny", "stock_code"])
    groups = usable.groupby("trade_date", sort=False)
    basket = usable.loc[groups.cumcount().lt(usable["trade_date"].map(basket_size))]
    returns = basket.groupby("trade_date")["daily_return"]
    median = returns.transform("median")
    dispersion = returns.transform("std", ddof=0)
    close_to_median = (basket["daily_return"] - median).abs().lt(dispersion)
    observed = returns.size()
    ratio = close_to_median.groupby(basket["trade_date"]).sum().div(basket_size)
    # A short basket changes the denominator's meaning. Keep the gap visible.
    ratio = ratio.where(observed.eq(basket_size) & observed.ge(5)).reindex(pool_size.index)
    market = benchmark.sort_index()
    if not market.index.is_unique or not np.isfinite(market).all() or market.le(0).any():
        raise ValueError("benchmark requires one positive finite close per session")
    index_ma = market.rolling(240).mean()
    result = pd.DataFrame({
        "median_return": returns.median(), "consistency": ratio,
        "basket_size": basket_size, "observed_names": observed,
        "benchmark_close": market.reindex(ratio.index), "benchmark_ma240": index_ma.reindex(ratio.index),
    }, index=ratio.index)
    history = ratio.dropna().rolling(120)
    result["consistency_mean"] = history.mean().reindex(ratio.index).fillna(.8)
    result["consistency_upper"] = result["consistency_mean"] + history.std(ddof=0).reindex(ratio.index).fillna(.05)
    result["available"] = result[["consistency", "benchmark_ma240"]].notna().all(axis=1)

    clear = False
    states, reasons = [], []
    for row in result.itertuples():
        if not row.available:
            reason = "UNAVAILABLE"
        elif row.benchmark_close > row.benchmark_ma240:
            clear, reason = False, "BULL_RESET"
        elif row.median_return < -.02 and row.consistency >= row.consistency_upper:
            clear, reason = True, "SYNCHRONIZED_SELL_OFF"
        elif row.median_return > .02 and row.consistency >= row.consistency_mean:
            clear, reason = False, "SYNCHRONIZED_RECOVERY"
        else:
            reason = "KEEP"
        states.append(clear)
        reasons.append(reason)
    return result.assign(clear=states, reason=reasons).rename_axis("trade_date")


def gate_executions(executions: pd.DataFrame, gate: pd.Series, sessions: pd.DatetimeIndex) -> pd.DataFrame:
    """Cancel blocked entries and bring existing tranches' exits forward.

    Run after execution sizing so shortened holds cannot resize an original
    entry. The accounting engine handles T+1, blocked exits and cash usage.
    """
    gate = gate.reindex(sessions)
    if gate.isna().any():
        raise ValueError("consistency gate must cover every replay session")
    blocked = executions["signal_date"].map(gate)
    if blocked.isna().any():
        raise ValueError("execution signal date is outside the replay calendar")
    result = executions.loc[~blocked].copy()
    filled = result["can_enter"] & result["filled_weight"].gt(0)
    entry = pd.DatetimeIndex(result.loc[filled, "entry_date"])
    if not entry.isin(sessions).all():
        raise ValueError("filled entry is outside the replay calendar")
    entry_position = sessions.get_indexer(entry)
    clear_positions = np.flatnonzero(gate.to_numpy())
    # A clear decision at the entry close is first actionable the next session.
    next_clear = np.append(clear_positions, len(sessions))[
        np.searchsorted(clear_positions, entry_position)
    ]
    hold_days = result.loc[filled, "hold_days"].to_numpy()
    result.loc[filled, "hold_days"] = np.where(
        next_clear < len(sessions), np.minimum(hold_days, next_clear - entry_position + 2), hold_days,
    )
    return result
