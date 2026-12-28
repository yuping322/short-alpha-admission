"""Budget policy for the isolated SPEAR rehearsal account."""

from dataclasses import replace
import math

import pandas as pd

from short_alpha_admission.config.card_loader import StrategyCard
from short_alpha_admission.paper.rebalance import allocate_spear_cash_sweep


PROFILE = "live_spear_v0100"
BASE = "right_trend_quality_mom_20d_v1"
PULSES = {"linear_trend_momentum_v1": 0.40, "sniper_panic_pcr_breadth_v1": 0.20}
CAPS = {BASE: 1.0, **PULSES}


def rehearsal_card(card: StrategyCard) -> StrategyCard:
    """Apply only the rehearsal sleeve ceiling. Never mutate the shared card."""
    if card.strategy_id not in CAPS:
        return card
    if (
        card.max_portfolio_weight is None
        or not math.isfinite(float(card.max_portfolio_weight))
        or float(card.max_portfolio_weight) <= 0.0
    ):
        raise ValueError(f"SPEAR cannot activate a disabled card: {card.strategy_id}")
    budget = {**card.raw["risk_budget"], "max_portfolio_weight": CAPS[card.strategy_id]}
    return replace(card, raw={**card.raw, "risk_budget": budget})


def base_budget(frames: list[pd.DataFrame]) -> float:
    """The pulse targets already contain their gross fractions. Sweep only the unused part."""
    active = {}
    for frame in frames:
        if frame.empty:
            continue
        sid = frame["strategy_id"].iloc[0]
        if sid in PULSES:
            active[sid] = float(frame["target_weight"].sum())
    return allocate_spear_cash_sweep(BASE, PULSES, active)[BASE]


def settlement_budgets(pending: pd.DataFrame) -> dict[str, float]:
    """Take each buyer's T+1 budget from the immutable signal-day projection."""
    if pending.empty:
        return {}
    budgets = {}
    for sid, group in pending.groupby("strategy_id", dropna=False):
        values = group["strategy_allocation"].unique()
        if len(values) != 1 or not 0 < float(values[0]) <= CAPS.get(sid, 0.0):
            raise ValueError(f"Invalid frozen SPEAR budget for {sid}")
        budgets[sid] = float(values[0])
    return budgets
