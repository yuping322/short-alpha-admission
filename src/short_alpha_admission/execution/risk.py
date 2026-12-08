from __future__ import annotations

import math
from typing import Any

import pandas as pd

from short_alpha_admission.market_data import DataRequest


def _append_reason(current: pd.Series, code: str) -> pd.Series:
    return current.astype(str).map(lambda value: code if not value else f"{value};{code}")


def project_account_intents(
    signals: pd.DataFrame,
    allocations: dict[str, float],
    *,
    max_total_weight: float,
    max_single_name_weight: float,
    max_industry_weight: float | None = None,
    existing_holdings: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Deterministically project merged strategy intents into account limits.

    Projection is proportional only within the breached risk bucket.  It does
    not optimize, re-rank, or redistribute clipped exposure; the residual is
    cash.  Duplicate stock intents therefore cannot silently exceed an
    account-level single-name cap.  When ``existing_holdings`` is provided,
    live carry-over exposure is deducted from each bucket's remaining budget
    before sizing new intents.
    """
    if signals.empty:
        return signals.copy(), pd.DataFrame(columns=[
            "signal_date", "requested_weight", "feasible_weight", "cash_weight",
            "single_name_breach_count", "industry_breach_count", "total_breached",
        ])
    required = {"strategy_id", "stock_code", "signal_date", "target_weight"}
    missing = sorted(required - set(signals.columns))
    if missing:
        raise ValueError(f"portfolio risk projection missing columns: {missing}")
    out = signals.copy()
    out["signal_date"] = pd.to_datetime(out["signal_date"], errors="coerce")
    out["original_sleeve_target_weight"] = pd.to_numeric(out["target_weight"], errors="coerce")
    out["strategy_allocation"] = out["strategy_id"].map(allocations)
    if out["signal_date"].isna().any() or out["strategy_allocation"].isna().any():
        raise ValueError("portfolio risk projection received an unknown strategy or invalid signal_date")
    if (out["strategy_allocation"] <= 0).any():
        raise ValueError("zero-allocation observations cannot enter account risk projection")
    out["requested_portfolio_weight"] = (
        out["original_sleeve_target_weight"] * out["strategy_allocation"]
    )
    if (~out["requested_portfolio_weight"].map(math.isfinite)).any() or (out["requested_portfolio_weight"] < 0).any():
        raise ValueError("portfolio risk projection weights must be finite and non-negative")

    existing_name_map: dict[str, float] = {}
    existing_industry_map: dict[str, float] = {}
    existing_total = 0.0
    if existing_holdings is not None and not existing_holdings.empty:
        existing = existing_holdings.copy()
        weight_col = "portfolio_weight" if "portfolio_weight" in existing.columns else "weight"
        if "stock_code" not in existing.columns or weight_col not in existing.columns:
            raise ValueError("existing_holdings must include stock_code and weight/portfolio_weight")
        existing["_w"] = pd.to_numeric(existing[weight_col], errors="coerce").fillna(0.0).clip(lower=0.0)
        existing_name_map = existing.groupby("stock_code")["_w"].sum().to_dict()
        existing_total = float(existing["_w"].sum())
        if max_industry_weight is not None:
            if "industry" not in existing.columns:
                raise ValueError("max_industry_weight requires point-in-time industry data on existing holdings")
            existing_ind = existing["industry"].astype("string").str.strip()
            if existing_ind.isna().any() or existing_ind.eq("").any():
                raise ValueError("max_industry_weight cannot be verified because existing holdings industry data is missing")
            existing_industry_map = existing.assign(_ind=existing_ind).groupby("_ind")["_w"].sum().to_dict()

    out["feasible_portfolio_weight"] = out["requested_portfolio_weight"]
    out["risk_reason_codes"] = ""
    single_breaches: dict[pd.Timestamp, int] = {}
    industry_breaches: dict[pd.Timestamp, int] = {}
    total_breached_dates: set[pd.Timestamp] = set()

    by_name = out.groupby(["signal_date", "stock_code"])["feasible_portfolio_weight"].transform("sum")
    remaining_single = (
        max_single_name_weight - out["stock_code"].map(existing_name_map).fillna(0.0)
    ).clip(lower=0.0)
    name_scale = (remaining_single / by_name.replace(0, pd.NA)).clip(lower=0.0, upper=1.0).fillna(1.0)
    name_mask = by_name.gt(1e-12) & name_scale.lt(1.0 - 1e-12)
    if name_mask.any():
        breached_names = out.loc[name_mask, ["signal_date", "stock_code"]].drop_duplicates()
        single_breaches = breached_names.groupby("signal_date").size().astype(int).to_dict()
        out.loc[name_mask, "feasible_portfolio_weight"] *= name_scale.loc[name_mask]
        out.loc[name_mask, "risk_reason_codes"] = _append_reason(
            out.loc[name_mask, "risk_reason_codes"], "SINGLE_NAME_CAP"
        )

    if max_industry_weight is not None:
        if "industry" not in out.columns:
            raise ValueError("max_industry_weight requires point-in-time industry data")
        industry = out["industry"].astype("string").str.strip()
        if industry.isna().any() or industry.eq("").any():
            raise ValueError("max_industry_weight cannot be verified because industry data is missing")
        by_industry = out.groupby(["signal_date", industry])["feasible_portfolio_weight"].transform("sum")
        remaining_industry = (
            max_industry_weight - industry.map(existing_industry_map).fillna(0.0)
        ).clip(lower=0.0)
        industry_scale = (
            remaining_industry / by_industry.replace(0, pd.NA)
        ).clip(lower=0.0, upper=1.0).fillna(1.0)
        industry_mask = by_industry.gt(1e-12) & industry_scale.lt(1.0 - 1e-12)
        if industry_mask.any():
            breached_industries = out.loc[industry_mask].assign(
                _industry=industry.loc[industry_mask]
            )[["signal_date", "_industry"]].drop_duplicates()
            industry_breaches = breached_industries.groupby("signal_date").size().astype(int).to_dict()
            out.loc[industry_mask, "feasible_portfolio_weight"] *= industry_scale.loc[industry_mask]
            out.loc[industry_mask, "risk_reason_codes"] = _append_reason(
                out.loc[industry_mask, "risk_reason_codes"], "INDUSTRY_CAP"
            )

    by_date = out.groupby("signal_date")["feasible_portfolio_weight"].transform("sum")
    remaining_total = max(0.0, float(max_total_weight) - existing_total)
    total_scale = (remaining_total / by_date.replace(0, pd.NA)).clip(lower=0.0, upper=1.0).fillna(1.0)
    total_mask = by_date.gt(1e-12) & total_scale.lt(1.0 - 1e-12)
    if total_mask.any():
        total_breached_dates = set(out.loc[total_mask, "signal_date"])
        out.loc[total_mask, "feasible_portfolio_weight"] *= total_scale.loc[total_mask]
        out.loc[total_mask, "risk_reason_codes"] = _append_reason(
            out.loc[total_mask, "risk_reason_codes"], "TOTAL_WEIGHT_CAP"
        )

    # apply_execution works in sleeve capital.  Convert the projected account
    # target back to a sleeve-relative target while retaining both audit views.
    out["target_weight"] = out["feasible_portfolio_weight"] / out["strategy_allocation"]
    summary = out.groupby("signal_date", as_index=False).agg(
        requested_weight=("requested_portfolio_weight", "sum"),
        feasible_weight=("feasible_portfolio_weight", "sum"),
    )
    summary["cash_weight"] = (1.0 - (summary["feasible_weight"] + existing_total)).clip(lower=0.0)
    summary["single_name_breach_count"] = summary["signal_date"].map(single_breaches).fillna(0).astype(int)
    summary["industry_breach_count"] = summary["signal_date"].map(industry_breaches).fillna(0).astype(int)
    summary["total_breached"] = summary["signal_date"].isin(total_breached_dates)
    return out, summary


def attach_pit_industry(holdings: pd.DataFrame, provider: object) -> pd.DataFrame:
    """Attach the industry known on each holding date without failing open.

    Supports both daily-expanded and compact change-event ``industry_pit``
    tables via backward ``merge_asof`` on ``trade_date`` by ``stock_code``.
    """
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
        if industry is None or industry.empty:
            raise ValueError("industry_pit is empty or missing required columns")
        ind = industry.copy()
        if "industry_l2" not in ind.columns:
            fallback = pd.Series(pd.NA, index=ind.index, dtype="object")
            if "l2_name" in ind.columns:
                fallback = fallback.fillna(ind["l2_name"])
            if "industry" in ind.columns:
                fallback = fallback.fillna(ind["industry"])
            if fallback.notna().any():
                ind["industry_l2"] = fallback
        required = {"stock_code", "trade_date", "industry_l2"}
        if not required.issubset(ind.columns):
            raise ValueError("industry_pit is empty or missing required columns")
        ind = ind[["stock_code", "trade_date", "industry_l2"]].copy()
        ind["trade_date"] = pd.to_datetime(ind["trade_date"], errors="coerce").astype("datetime64[ns]")
        ind = ind.dropna(subset=["stock_code", "trade_date"]).drop_duplicates(
            ["stock_code", "trade_date"], keep="last",
        )
        ind = ind.rename(columns={"industry_l2": "industry"})

        out["trade_date"] = dates.astype("datetime64[ns]")
        order_col = "__pit_ind_order__"
        out[order_col] = range(len(out))
        merged = pd.merge_asof(
            out.sort_values(["trade_date", "stock_code"]),
            ind.sort_values(["trade_date", "stock_code"]),
            on="trade_date",
            by="stock_code",
            direction="backward",
        )
        merged = merged.sort_values(order_col).drop(columns=[order_col])
        merged.index = holdings.index
        merged["industry_data_issue"] = ""
        out = merged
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
