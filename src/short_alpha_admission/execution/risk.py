from __future__ import annotations

import logging

import math
from pathlib import Path
from typing import Any, Sequence

import pandas as pd

from short_alpha_admission.infrastructure.files import canonical_json_dumps, atomic_write_text
from short_alpha_admission.market_data import DataRequest


def _append_reason(current: pd.Series, code: str) -> pd.Series:
    return current.astype(str).map(lambda value: code if not value else f"{value};{code}")


def _style_bucket_mask(values: pd.Series, operator: str, threshold: float) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    if operator == "lte":
        return numeric <= threshold
    if operator == "lt":
        return numeric < threshold
    if operator == "gte":
        return numeric >= threshold
    if operator == "gt":
        return numeric > threshold
    raise ValueError(f"unsupported style bucket operator: {operator!r}")


def project_account_intents(
    signals: pd.DataFrame,
    allocations: dict[str, float],
    *,
    max_total_weight: float,
    max_single_name_weight: float,
    max_industry_weight: float | None = None,
    style_bucket_limits: Sequence[Any] | None = None,
    existing_holdings: pd.DataFrame | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Deterministically project merged strategy intents into account limits.

    Projection is proportional only within the breached risk bucket.  It does
    not optimize, re-rank, or redistribute clipped exposure; the residual is
    cash.  Duplicate stock intents therefore cannot silently exceed an
    account-level single-name cap.  When ``existing_holdings`` is provided,
    live carry-over exposure is deducted from each bucket's remaining budget
    before sizing new intents.  Optional ``style_bucket_limits`` apply coarse
    PIT style-bucket caps after industry caps and before total-weight caps.
    """
    if not math.isfinite(float(max_total_weight)) or float(max_total_weight) < 0.0:
        raise ValueError(f"max_total_weight must be finite and non-negative: {max_total_weight!r}")
    if not math.isfinite(float(max_single_name_weight)) or float(max_single_name_weight) < 0.0:
        raise ValueError(f"max_single_name_weight must be finite and non-negative: {max_single_name_weight!r}")
    if max_industry_weight is not None and (
        not math.isfinite(float(max_industry_weight)) or float(max_industry_weight) < 0.0
    ):
        raise ValueError(f"max_industry_weight must be finite and non-negative: {max_industry_weight!r}")
    active_style_limits = tuple(style_bucket_limits or ())
    seen_style_buckets: set[str] = set()
    for limit in active_style_limits:
        bid = str(getattr(limit, "bucket_id", "")).strip()
        if not bid or bid in seen_style_buckets:
            raise ValueError(f"style_bucket_limits requires unique non-empty bucket_id: {bid!r}")
        seen_style_buckets.add(bid)
        op = str(getattr(limit, "operator", "")).strip()
        if op not in {"lte", "lt", "gte", "gt"}:
            raise ValueError(f"unsupported style bucket operator: {op!r}")
        raw_thresh = getattr(limit, "threshold", None)
        raw_max = getattr(limit, "max_weight", None)
        if isinstance(raw_thresh, bool) or isinstance(raw_max, bool) or raw_thresh is None or raw_max is None:
            raise ValueError(f"style bucket {bid!r} requires numeric threshold and max_weight")
        thresh_val = float(raw_thresh)
        max_w_val = float(raw_max)
        if not math.isfinite(thresh_val):
            raise ValueError(f"style bucket threshold must be finite for {bid!r}")
        if not math.isfinite(max_w_val) or max_w_val <= 0.0 or max_w_val > 1.0:
            raise ValueError(f"style bucket max_weight must be in (0, 1] for {bid!r}")
    if signals.empty:
        return signals.copy(), pd.DataFrame(columns=[
            "signal_date", "requested_weight", "feasible_weight", "cash_weight",
            "single_name_breach_count", "industry_breach_count",
            "style_bucket_breach_count", "style_clipped_weight",
            "utilization_ratio", "style_bucket_exposures_json", "total_breached",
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
    existing_style_bucket_map: dict[str, float] = {}
    existing_total = 0.0
    if existing_holdings is not None and not existing_holdings.empty:
        existing = existing_holdings.copy()
        weight_col = "portfolio_weight" if "portfolio_weight" in existing.columns else "weight"
        if "stock_code" not in existing.columns or weight_col not in existing.columns:
            raise ValueError("existing_holdings must include stock_code and weight/portfolio_weight")
        raw_existing_w = pd.to_numeric(existing[weight_col], errors="coerce")
        if raw_existing_w.notna().any() and (~raw_existing_w.dropna().map(math.isfinite)).any():
            raise ValueError("existing_holdings weights must be finite")
        existing["_w"] = raw_existing_w.fillna(0.0).clip(lower=0.0)
        existing_name_map = existing.groupby("stock_code")["_w"].sum().to_dict()
        existing_total = float(existing["_w"].sum())
        if max_industry_weight is not None:
            if "industry" not in existing.columns:
                raise ValueError("max_industry_weight requires point-in-time industry data on existing holdings")
            existing_ind = existing["industry"].astype("string").str.strip()
            if existing_ind.isna().any() or existing_ind.eq("").any():
                raise ValueError(
                    "max_industry_weight cannot be verified because existing holdings industry data is missing"
                )
            existing_industry_map = existing.assign(_ind=existing_ind).groupby("_ind")["_w"].sum().to_dict()
        for limit in active_style_limits:
            metric = str(limit.metric)
            if metric not in existing.columns:
                raise ValueError(
                    f"style_bucket_limits ({limit.bucket_id}) requires point-in-time {metric} on existing holdings"
                )
            metric_vals = pd.to_numeric(existing[metric], errors="coerce")
            if metric_vals.isna().any() or (~metric_vals.map(math.isfinite)).any():
                raise ValueError(
                    f"style_bucket_limits ({limit.bucket_id}) cannot be verified because existing holdings "
                    f"{metric} data is missing"
                )
            mask = _style_bucket_mask(metric_vals, str(limit.operator), float(limit.threshold))
            existing_style_bucket_map[str(limit.bucket_id)] = float(existing.loc[mask, "_w"].sum())

    out["feasible_portfolio_weight"] = out["requested_portfolio_weight"]
    out["risk_reason_codes"] = ""
    single_breaches: dict[pd.Timestamp, int] = {}
    industry_breaches: dict[pd.Timestamp, int] = {}
    style_breaches: dict[pd.Timestamp, int] = {}
    style_clipped: dict[pd.Timestamp, float] = {}
    style_exposures_by_date: dict[pd.Timestamp, dict[str, dict[str, float]]] = {}
    total_breached_dates: set[pd.Timestamp] = set()

    by_name = out.groupby(["signal_date", "stock_code"])["feasible_portfolio_weight"].transform("sum")
    remaining_single = (
        max_single_name_weight - out["stock_code"].map(existing_name_map).fillna(0.0)
    ).clip(lower=0.0)
    name_scale = (remaining_single / by_name.replace(0, float("nan"))).clip(lower=0.0, upper=1.0).fillna(1.0)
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
        missing_ind = industry.isna() | industry.eq("")
        if missing_ind.all():
            raise ValueError("max_industry_weight cannot be verified because industry data is missing")
        if missing_ind.any():
            out.loc[missing_ind, "feasible_portfolio_weight"] = 0.0
            out.loc[missing_ind, "risk_reason_codes"] = _append_reason(
                out.loc[missing_ind, "risk_reason_codes"], "MISSING_INDUSTRY_BLOCKED"
            )
        valid_industry = industry.where(~missing_ind, "__MISSING_INDUSTRY__")
        by_industry = out.groupby(["signal_date", valid_industry])["feasible_portfolio_weight"].transform("sum")
        remaining_industry = (
            max_industry_weight - valid_industry.map(existing_industry_map).fillna(0.0)
        ).clip(lower=0.0)
        industry_scale = (
            remaining_industry / by_industry.replace(0, float("nan"))
        ).clip(lower=0.0, upper=1.0).fillna(1.0)
        industry_mask = (~missing_ind) & by_industry.gt(1e-12) & industry_scale.lt(1.0 - 1e-12)
        if industry_mask.any():
            breached_industries = out.loc[industry_mask].assign(
                _industry=valid_industry.loc[industry_mask]
            )[["signal_date", "_industry"]].drop_duplicates()
            industry_breaches = breached_industries.groupby("signal_date").size().astype(int).to_dict()
            out.loc[industry_mask, "feasible_portfolio_weight"] *= industry_scale.loc[industry_mask]
            out.loc[industry_mask, "risk_reason_codes"] = _append_reason(
                out.loc[industry_mask, "risk_reason_codes"], "INDUSTRY_CAP"
            )

    if active_style_limits:
        pre_style_by_date = out.groupby("signal_date")["feasible_portfolio_weight"].sum().to_dict()
        bucket_masks: dict[str, pd.Series] = {}
        for limit in active_style_limits:
            bucket_id = str(limit.bucket_id)
            metric = str(limit.metric)
            if metric not in out.columns:
                raise ValueError(f"style_bucket_limits ({bucket_id}) requires point-in-time {metric} data")
            metric_vals = pd.to_numeric(out[metric], errors="coerce")
            missing_metric = metric_vals.isna() | ~metric_vals.map(
                lambda v: math.isfinite(v) if pd.notna(v) else False
            )
            if missing_metric.all():
                raise ValueError(
                    f"style_bucket_limits ({bucket_id}) cannot be verified because {metric} data is missing"
                )
            if missing_metric.any():
                out.loc[missing_metric, "feasible_portfolio_weight"] = 0.0
                out.loc[missing_metric, "risk_reason_codes"] = _append_reason(
                    out.loc[missing_metric, "risk_reason_codes"], f"MISSING_STYLE_METRIC:{metric}"
                )
            mask = _style_bucket_mask(
                metric_vals.fillna(0.0), str(limit.operator), float(limit.threshold)
            ) & (~missing_metric)
            bucket_masks[bucket_id] = mask
            existing_bucket = existing_style_bucket_map.get(bucket_id, 0.0)
            remaining_bucket = max(0.0, float(limit.max_weight) - existing_bucket)

            bucket_weights = out["feasible_portfolio_weight"].where(mask, 0.0)
            by_bucket = bucket_weights.groupby(out["signal_date"]).transform("sum")
            bucket_scale = (
                remaining_bucket / by_bucket.replace(0, float("nan"))
            ).clip(lower=0.0, upper=1.0).fillna(1.0)
            breach_mask = mask & by_bucket.gt(1e-12) & bucket_scale.lt(1.0 - 1e-12)
            if breach_mask.any():
                for dt in out.loc[breach_mask, "signal_date"].unique():
                    style_breaches[dt] = style_breaches.get(dt, 0) + 1
                out.loc[breach_mask, "feasible_portfolio_weight"] *= bucket_scale.loc[breach_mask]
                out.loc[breach_mask, "risk_reason_codes"] = _append_reason(
                    out.loc[breach_mask, "risk_reason_codes"], f"STYLE_BUCKET_CAP:{bucket_id}"
                )

        post_style_by_date = out.groupby("signal_date")["feasible_portfolio_weight"].sum().to_dict()
        for dt, pre_val in pre_style_by_date.items():
            style_clipped[dt] = max(0.0, float(pre_val) - float(post_style_by_date.get(dt, 0.0)))

    by_date = out.groupby("signal_date")["feasible_portfolio_weight"].transform("sum")
    remaining_total = max(0.0, float(max_total_weight) - existing_total)
    total_scale = (remaining_total / by_date.replace(0, float("nan"))).clip(lower=0.0, upper=1.0).fillna(1.0)
    total_mask = by_date.gt(1e-12) & total_scale.lt(1.0 - 1e-12)
    if total_mask.any():
        total_breached_dates = set(out.loc[total_mask, "signal_date"])
        out.loc[total_mask, "feasible_portfolio_weight"] *= total_scale.loc[total_mask]
        out.loc[total_mask, "risk_reason_codes"] = _append_reason(
            out.loc[total_mask, "risk_reason_codes"], "TOTAL_WEIGHT_CAP"
        )

    if active_style_limits:
        for dt, group in out.groupby("signal_date"):
            date_exposures: dict[str, dict[str, float]] = {}
            for limit in active_style_limits:
                bucket_id = str(limit.bucket_id)
                mask = bucket_masks[bucket_id].loc[group.index]
                existing_w = existing_style_bucket_map.get(bucket_id, 0.0)
                requested_new_w = float(group.loc[mask, "requested_portfolio_weight"].sum())
                feasible_new_w = float(group.loc[mask, "feasible_portfolio_weight"].sum())
                date_exposures[bucket_id] = {
                    "existing_weight": round(existing_w, 6),
                    "requested_new_weight": round(requested_new_w, 6),
                    "feasible_new_weight": round(feasible_new_w, 6),
                    "post_trade_total_weight": round(existing_w + feasible_new_w, 6),
                    "max_weight": float(limit.max_weight),
                }
            style_exposures_by_date[dt] = date_exposures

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
    summary["style_bucket_breach_count"] = summary["signal_date"].map(style_breaches).fillna(0).astype(int)
    summary["style_clipped_weight"] = summary["signal_date"].map(style_clipped).fillna(0.0).astype(float)
    summary["utilization_ratio"] = summary.apply(
        lambda row: (
            float(row["feasible_weight"]) / float(row["requested_weight"])
            if float(row["requested_weight"]) > 1e-12
            else 1.0
        ),
        axis=1,
    )
    summary["style_bucket_exposures_json"] = summary["signal_date"].map(
        lambda dt: canonical_json_dumps(style_exposures_by_date.get(dt, {}), sort_keys=True, separators=(",", ":"), sanitize_non_finite=True)
    )
    summary["total_breached"] = summary["signal_date"].isin(total_breached_dates)
    return out, summary


def attach_pit_industry(holdings: pd.DataFrame, provider: Any) -> pd.DataFrame:
    """Attach the industry known on each holding date without failing open.

    Supports both daily-expanded and compact change-event ``industry_pit``
    tables via backward ``merge_asof`` on ``trade_date`` by ``stock_code``.
    """
    if holdings.empty:
        return holdings.copy()
    out = holdings.drop(columns=["industry", "industry_data_issue"], errors="ignore").copy()
    dates = pd.to_datetime(out["trade_date"], errors="coerce")
    codes = sorted(out["stock_code"].dropna().astype(str).unique())
    if dates.isna().all() or not codes:
        out["industry"] = "UNKNOWN"
        out["industry_data_issue"] = "invalid_or_empty_trade_dates"
        return out
    try:
        industry = provider.read(
            "industry_pit",
            DataRequest.build(
                start=str(dates.min().date()),
                end=str(dates.max().date()),
                stock_codes=codes,
            ),
        )
        missing_codes = (
            set(codes) - set(industry["stock_code"].dropna().astype(str))
            if (industry is not None and not industry.empty and "stock_code" in industry.columns)
            else set(codes)
        )
        if missing_codes:
            try:
                full_ind = provider.read(
                    "industry_pit",
                    DataRequest.build(
                        start=None,
                        end=str(dates.max().date()),
                        stock_codes=codes,
                    ),
                )
                if full_ind is not None and not full_ind.empty:
                    industry = full_ind
            except Exception as exc:
                logging.getLogger(__name__).warning("industry_pit broaden-read failed: %s: %s", type(exc).__name__, exc)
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
        ind["stock_code"] = ind["stock_code"].astype("string")
        ind["trade_date"] = pd.to_datetime(ind["trade_date"], errors="coerce").astype("datetime64[ns]")
        ind = ind.dropna(subset=["stock_code", "trade_date"]).drop_duplicates(
            ["stock_code", "trade_date"], keep="last",
        )
        ind = ind.rename(columns={"industry_l2": "industry"})

        out["trade_date"] = dates.astype("datetime64[ns]")
        out["stock_code"] = out["stock_code"].astype("string")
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
        ind_str = merged["industry"].astype("string").str.strip()
        missing_ind = ind_str.isna() | ind_str.eq("")
        merged["industry_data_issue"] = pd.Series("", index=merged.index, dtype="object").where(
            ~missing_ind, "missing_industry_pit"
        )
        out = merged
    except ModuleNotFoundError:
        raise
    except Exception as exc:
        out["industry"] = pd.NA
        out["industry_data_issue"] = f"{type(exc).__name__}:{exc}"
    return out


def attach_pit_style_metrics(
    holdings: pd.DataFrame,
    provider: Any,
    style_bucket_limits: Sequence[Any],
) -> pd.DataFrame:
    """Attach PIT coarse style metrics needed by ``style_bucket_limits``.

    Reads only ``daily_basic`` (``circ_mv_cny``, ``turnover_rate_f_pct``, ``pb``)
    and/or ``stock_daily`` (for 20-day annualized realized volatility ``vol20``)
    up to each holding's ``trade_date``. Missing data leaves NA values and
    records ``style_data_issue`` so ``project_account_intents`` fails closed.
    """
    limits = tuple(style_bucket_limits or ())
    if holdings.empty or not limits:
        return holdings.copy()
    needed = sorted({str(limit.metric) for limit in limits})
    out = holdings.drop(columns=[*needed, "style_data_issue"], errors="ignore").copy()
    dates = pd.to_datetime(out["trade_date"], errors="coerce")
    out["trade_date"] = dates
    codes = sorted(out["stock_code"].dropna().astype(str).unique())
    if dates.isna().all() or not codes:
        for col in needed:
            out[col] = pd.NA
        out["style_data_issue"] = "invalid_or_empty_trade_dates"
        return out
    issues: list[str] = []

    daily_basic_cols = [col for col in ("circ_mv_cny", "turnover_rate_f_pct", "pb") if col in needed]
    if daily_basic_cols:
        try:
            basic = provider.read(
                "daily_basic",
                DataRequest.build(
                    start=str(dates.min().date()),
                    end=str(dates.max().date()),
                    stock_codes=codes,
                ),
            )
            required = {"stock_code", "trade_date", *daily_basic_cols}
            if basic.empty or not required.issubset(basic.columns):
                raise ValueError(f"daily_basic is empty or missing required columns: {sorted(required)}")
            basic = basic[["stock_code", "trade_date", *daily_basic_cols]].copy()
            basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce")
            basic = basic.drop_duplicates(subset=["stock_code", "trade_date"], keep="last")
            out = out.merge(
                basic,
                on=["stock_code", "trade_date"],
                how="left",
                validate="many_to_one",
            )
        except ModuleNotFoundError:
            raise
        except Exception as exc:
            for col in daily_basic_cols:
                out[col] = pd.NA
            issues.append(f"daily_basic:{type(exc).__name__}:{exc}")

    if "vol20" in needed:
        try:
            lookback_start = (dates.min() - pd.Timedelta(days=60)).date()
            prices = provider.read(
                "stock_daily",
                DataRequest.build(
                    start=str(lookback_start),
                    end=str(dates.max().date()),
                    stock_codes=codes,
                ),
            )
            required = {"stock_code", "trade_date", "close"}
            if prices.empty or not required.issubset(prices.columns):
                raise ValueError("stock_daily is empty or missing close for vol20 calculation")
            px = prices[["stock_code", "trade_date", "close"]].copy()
            px["trade_date"] = pd.to_datetime(px["trade_date"], errors="coerce")
            px["close"] = pd.to_numeric(px["close"], errors="coerce")
            px["close"] = px["close"].where(px["close"] > 0.0)
            px = px.sort_values(["stock_code", "trade_date"]).drop_duplicates(
                subset=["stock_code", "trade_date"], keep="last"
            )
            px["_ret"] = px.groupby("stock_code")["close"].pct_change(fill_method=None).replace([float("inf"), float("-inf")], pd.NA)
            px["vol20"] = (
                px.groupby("stock_code")["_ret"]
                .transform(lambda s: s.rolling(20, min_periods=20).std(ddof=1) * math.sqrt(252.0))
            )
            vol_frame = px[["stock_code", "trade_date", "vol20"]]
            out = out.merge(
                vol_frame,
                on=["stock_code", "trade_date"],
                how="left",
                validate="many_to_one",
            )
        except ModuleNotFoundError:
            raise
        except Exception as exc:
            out["vol20"] = pd.NA
            issues.append(f"vol20:{type(exc).__name__}:{exc}")

    row_issues = pd.Series(";".join(issues), index=out.index, dtype="object")
    for col in needed:
        vals = pd.to_numeric(out[col], errors="coerce")
        miss = vals.isna() | ~vals.map(lambda v: math.isfinite(v) if pd.notna(v) else False)
        if miss.any():
            tag = f"missing_style:{col}"
            row_issues = row_issues.where(
                ~miss,
                row_issues.where(row_issues.eq(""), row_issues + ";") + tag,
            )
    out["style_data_issue"] = row_issues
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

        w_numeric = pd.to_numeric(group["weight"], errors="coerce")
        bad_weight_mask = w_numeric.isna() | ~w_numeric.map(lambda v: math.isfinite(v) if pd.notna(v) else False)
        if bad_weight_mask.any():
            strategy_violations.append(f"non_finite_weight:rows={int(bad_weight_mask.sum())}")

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
    rows = []
    for sid, vlist in violations.items():
        for v in vlist:
            rows.append({"strategy_id": sid, "violation": v})
    atomic_write_text(
        Path(output_path),
        canonical_json_dumps(
            {"schema_version": "risk_budget_violations/1.0", "violations": rows},
            indent=2,
            ensure_ascii=False, sanitize_non_finite=True),
    )
