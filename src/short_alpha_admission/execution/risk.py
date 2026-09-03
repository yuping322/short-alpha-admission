from __future__ import annotations

from typing import Any

import pandas as pd

from short_alpha_admission.market_data import DataRequest


def attach_pit_industry(holdings: pd.DataFrame, provider: object) -> pd.DataFrame:
    """Attach the industry known on each holding date without failing open."""
    if holdings.empty:
        return holdings.copy()
    out = holdings.drop(columns=["industry", "industry_data_issue"], errors="ignore").copy()
    dates = pd.to_datetime(out["trade_date"], errors="coerce")
    codes = sorted(out["stock_code"].dropna().astype(str).unique())
    try:
        industry = provider.read(
            "industry_pit",
            DataRequest.build(
                start=str(dates.min().date()),
                end=str(dates.max().date()),
                stock_codes=codes,
            ),
        )
        required = {"stock_code", "trade_date", "industry_l2"}
        if industry.empty or not required.issubset(industry.columns):
            raise ValueError("industry_pit is empty or missing required columns")
        industry = industry[["stock_code", "trade_date", "industry_l2"]].copy()
        industry["trade_date"] = pd.to_datetime(industry["trade_date"], errors="coerce")
        industry = industry.rename(columns={"industry_l2": "industry"})
        out["trade_date"] = dates
        out = out.merge(
            industry,
            on=["stock_code", "trade_date"],
            how="left",
            validate="many_to_one",
        )
        out["industry_data_issue"] = ""
    except ModuleNotFoundError:
        raise
    except Exception as exc:
        out["industry"] = pd.NA
        out["industry_data_issue"] = f"{type(exc).__name__}:{exc}"
    return out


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
        if max_portfolio is not None:
            by_day = group.groupby("trade_date")["weight"].sum()
            over_days = by_day[by_day > max_portfolio + 1e-9]
            for date, value in over_days.items():
                strategy_violations.append(
                    f"portfolio_weight={value:.4f} > max={max_portfolio:.4f} on {pd.Timestamp(date).date()}"
                )

        # Single-name weight check
        max_single = getattr(s, "max_single_name_weight", None)
        if max_single is not None:
            name_weights = group.groupby(["trade_date", "stock_code"])["weight"].sum()
            over_names = name_weights[name_weights > max_single + 1e-9]
            for (date, stock_code), max_name_w in over_names.items():
                strategy_violations.append(
                    f"stock_code={stock_code} single_name_weight={max_name_w:.4f} "
                    f"> max={max_single:.4f} on {pd.Timestamp(date).date()}"
                )

        # Industry weight check
        max_ind = getattr(s, "max_industry_weight", None)
        if max_ind is not None:
            if "industry" not in group.columns:
                strategy_violations.append("industry_weight_unverifiable:industry_column_missing")
            else:
                industry_text = group["industry"].astype("string").str.strip()
                missing_industry = industry_text.isna() | industry_text.eq("")
                if missing_industry.any():
                    details = ""
                    if "industry_data_issue" in group.columns:
                        details = ":" + ",".join(
                            sorted(set(group.loc[missing_industry, "industry_data_issue"].dropna().astype(str)))
                        )
                    strategy_violations.append(
                        f"industry_weight_unverifiable:missing_rows={int(missing_industry.sum())}{details}"
                    )
                valid = group.loc[~missing_industry].copy()
                valid["industry"] = industry_text.loc[~missing_industry]
                ind_weights = valid.groupby(["trade_date", "industry"])["weight"].sum()
                over_limit = ind_weights[ind_weights > max_ind + 1e-9]
                for (date, ind), w in over_limit.items():
                    strategy_violations.append(
                        f"industry={ind} weight={w:.4f} > max={max_ind:.4f} "
                        f"on {pd.Timestamp(date).date()}"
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
