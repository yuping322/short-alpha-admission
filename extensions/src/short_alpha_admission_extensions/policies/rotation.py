"""E5c complement rotation module (Direction 4).

Provides the explicit rotation rule between E5c and structure_repair based on
the research findings:

- E5c regime top gate (weak, Sharpe -1.15) -> 超配 structure_repair
- E5c regime bottom gate (strong, Sharpe 1.03) -> 保留 E5c, 减配 structure_repair
- flow_stable_value_turn (structure_repair) 在所有 E5c 分桶里都赚钱
- 两者日度收益负相关

The module can use either:
1. The market regime as a proxy (works in all pipeline stages)
2. E5c's own rolling Sharpe from signal outcomes (requires signal data)

This implements Direction 4 of the moneyflow family iteration plan.
"""

from __future__ import annotations

# Rotation factors applied as additional multiplier on top of base allocation.
# structure_repair: boost when E5c is weak, reduce when E5c is strong
_STRUCTURE_ROTATION: dict[str, float] = {
    "REPAIR_WINDOW": 1.30,
    "NEUTRAL_ROTATION": 1.10,
    "RISK_ON_CONCENTRATED": 0.90,
    "RISK_ON_DIFFUSION": 0.70,
    "STRESS": 0.0,
    "RECESSION": 0.0,
    "UNKNOWN": 1.0,
}

# E5c: inverse rotation
_E5C_ROTATION: dict[str, float] = {
    "REPAIR_WINDOW": 0.70,
    "NEUTRAL_ROTATION": 1.00,
    "RISK_ON_CONCENTRATED": 1.10,
    "RISK_ON_DIFFUSION": 1.30,
    "STRESS": 0.0,
    "RECESSION": 0.0,
    "UNKNOWN": 1.0,
}

_LIQUIDITY_FLOOR_CNY: float = 50_000_000_000.0
_LIQUIDITY_CRISIS_CNY: float = 20_000_000_000.0


def e5c_rotation_factor(market_regime: str) -> float:
    """Return the rotation multiplier for structure_repair."""
    return _STRUCTURE_ROTATION.get(market_regime, 1.0)


def e5c_rotation_factor_for_e5c(market_regime: str) -> float:
    """Return the rotation multiplier for E5c."""
    return _E5C_ROTATION.get(market_regime, 1.0)


def combined_rotation_factors(market_regime: str) -> dict[str, float]:
    """Return rotation factors for both structure_repair and e5c."""
    return {
        "structure_repair": e5c_rotation_factor(market_regime),
        "e5c": e5c_rotation_factor_for_e5c(market_regime),
    }


def e5c_rotation_from_features(
    median_ret_5d: float | None,
    limit_up_rate: float | None = None,
    limit_down_rate: float | None = None,
    total_amount_cny: float | None = None,
) -> float:
    """Compute rotation factor directly from market features.

    Alternative entry point that doesn't depend on the regime classifier.
    """
    if median_ret_5d is None:
        return 1.0

    # Repair environment: negative returns + limits recovering
    if median_ret_5d < -0.01 and limit_up_rate is not None and limit_down_rate is not None:
        if limit_up_rate > limit_down_rate:
            return 1.30

    # Diffusion environment: strong positive returns with broad limit-up
    if median_ret_5d > 0.02 and limit_up_rate is not None and limit_up_rate > 0.01:
        return 0.70

    # Stress: extreme negative returns
    if median_ret_5d < -0.03:
        return 0.0

    # Liquidity crisis
    if total_amount_cny is not None and total_amount_cny < _LIQUIDITY_CRISIS_CNY:
        return 0.0

    # Low liquidity
    if total_amount_cny is not None and total_amount_cny < _LIQUIDITY_FLOOR_CNY:
        return 0.50

    return 1.0
def rotation_summary(market_regime: str) -> dict:
    """Human-readable summary of the rotation decision."""
    factors = combined_rotation_factors(market_regime)
    rationale = {
        "REPAIR_WINDOW": "E5c weak zone -> boost structure_repair x1.30, reduce E5c x0.70",
        "RISK_ON_DIFFUSION": "E5c strong zone -> reduce structure_repair x0.70, boost E5c x1.30",
        "NEUTRAL_ROTATION": "Neutral -> slight structure_repair boost x1.10",
        "RISK_ON_CONCENTRATED": "Concentrated risk-on -> slight structure_repair reduction x0.90",
        "STRESS": "Systematic stress -> close both",
        "RECESSION": "Recession -> close both",
    }
    return {
        "market_regime": market_regime,
        "rotation_factors": factors,
        "rationale": rationale.get(market_regime, "No specific rotation rule"),
    }


def get_rotation_factor(strategy_id: str, market_regime: str) -> float:
    """Return the rotation factor for any strategy, including E5c variants.

    Supports:
    - "structure_repair" → structure rotation factor
    - "e5c" → base E5c factor
    - "e5c_*" → any E5c variant uses the same factor as "e5c"
    - all other strategies → 1.0 (no rotation)
    """
    factors = combined_rotation_factors(market_regime)
    if strategy_id in factors:
        return factors[strategy_id]
    if strategy_id.startswith("e5c_"):
        return factors.get("e5c", 1.0)
    return 1.0
