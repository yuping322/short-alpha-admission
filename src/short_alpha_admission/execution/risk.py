from __future__ import annotations

from typing import Any

import pandas as pd


def validate_risk_budget(
    holdings: pd.DataFrame,
    specs: list,
    trade_date: pd.Timestamp | None = None,
) -> dict[str, list[str]]:
    """Return per-strategy list of risk budget violations.

    Parameters
    ----------
    holdings : pd.DataFrame
        Holdings with columns (strategy_id, stock_code, weight, trade_date, industry...).
    specs : list
        List of RuntimeSpec objects (or objects with max_portfolio_weight,
        max_single_name_weight, max_industry_weight attributes).
    trade_date : pd.Timestamp, optional
        Trade date for validation.  When omitted, every holding date is
        checked; admission uses this mode so a violation cannot hide outside
        the final backtest date.

    Returns
    -------
    dict[str, list[str]]
        Map of strategy_id -> list of violation messages.
    """
    violations: dict[str, list[str]] = {}
    if holdings.empty:
        return violations

    holdings = holdings.copy()
    holdings["trade_date"] = pd.to_datetime(holdings["trade_date"])
    day_holdings = holdings if trade_date is None else holdings[holdings["trade_date"].eq(pd.Timestamp(trade_date))]

    if day_holdings.empty:
        return violations

    spec_map: dict[str, Any] = {}
    for spec in specs:
        sid = getattr(spec, "strategy_id", "")
        spec_map[str(sid)] = spec

    for sid, group in day_holdings.groupby("strategy_id"):
        s = spec_map.get(str(sid))
        if s is None:
            continue

        strategy_violations: list[str] = []

        # ``weight`` is the portfolio-scaled holding weight in admission
        # runs.  Enforce the Card's sleeve cap on every date, not only at
        # profile-load time or on the final date.
        max_portfolio = getattr(s, "max_portfolio_weight", None)
        if max_portfolio is not None and max_portfolio > 0:
            by_day = group.groupby("trade_date")["weight"].sum()
            over_days = by_day[by_day > max_portfolio + 1e-9]
            for date, value in over_days.items():
                strategy_violations.append(
                    f"portfolio_weight={value:.4f} > max={max_portfolio:.4f} on {pd.Timestamp(date).date()}"
                )

        # Single-name weight check
        max_single = getattr(s, "max_single_name_weight", None)
        if max_single is not None and max_single > 0:
            max_name_w = group["weight"].max()
            if max_name_w > max_single:
                strategy_violations.append(
                    f"single_name_weight={max_name_w:.4f} > max={max_single:.4f}"
                )

        # Industry weight check
        max_ind = getattr(s, "max_industry_weight", None)
        if max_ind is not None and max_ind > 0 and "industry" in group.columns:
            ind_weights = group.groupby("industry")["weight"].sum()
            over_limit = ind_weights[ind_weights > max_ind]
            for ind, w in over_limit.items():
                strategy_violations.append(
                    f"industry={ind} weight={w:.4f} > max={max_ind:.4f}"
                )

        if strategy_violations:
            violations[str(sid)] = strategy_violations

    return violations


def write_risk_budget_violations(
    violations: dict[str, list[str]],
    output_path: str,
) -> None:
    """Write risk budget violations to JSON for run staging."""
    import json

    rows = []
    for sid, vlist in violations.items():
        for v in vlist:
            rows.append({"strategy_id": sid, "violation": v})
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(
            {"schema_version": "risk_budget_violations/1.0", "violations": rows},
            f, indent=2, ensure_ascii=False,
        )
