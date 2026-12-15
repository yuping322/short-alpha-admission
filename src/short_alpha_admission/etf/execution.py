"""Fail-closed ETF budget scaling, ADR-0001 feasibility projection, and netted delta order planning.

This module wires FPE ``STRATEGY_BUDGET`` ETF sleeve allocations into SAA's paper
and execution planning pipeline without introducing a second optimizer (ADR-0001):

1. ``scale_etf_targets_by_budget`` scales ``saa_etf_target/1.0`` sleeve snapshots
   (which sum to 1.0 including ``CASH``) by each strategy's FPE budget, merges
   overlapping ETFs across sleeves, and separates tradable ETFs from explicit ``CASH``.
2. ``project_etf_feasibility`` performs deterministic, fail-closed pre-trade checks
   (suspension, valid price, 20-day ADV floor, cross-border NAV premium ceiling,
   and optional ADV participation cap). Any blocked or capped weight falls back
   strictly to ``CASH`` — never re-allocated to riskier ETFs.
3. ``plan_etf_netted_delta_orders`` produces unified, wash-trade-free 100-share
   board-lot netted delta orders (``BUY``, ``SELL``, ``HOLD``, ``LOT_TOO_SMALL``).
4. ``combine_stock_and_etf_portfolio_summary`` reconciles combined stock + ETF +
   cash allocations and verifies the exact sum-to-1.0 portfolio ledger invariant.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np
import pandas as pd

from short_alpha_admission.etf.defense import CASH, Market
from short_alpha_admission.etf.sources import PANIC_SNIPER_UNIVERSE, UNIVERSE

SCHEMA_ETF_TARGET = "saa_etf_target/1.0"
LOCAL_TZ = "Asia/Shanghai"

# Stable fail-closed feasibility reason codes (ADR-0001)
REASON_MISSING_MARKET_DATA = "ETF_MISSING_MARKET_DATA"
REASON_SUSPENDED = "ETF_SUSPENDED"
REASON_LIMIT_UP_LOCKED = "LIMIT_UP_LOCKED"
REASON_POLICY_BLOCKED = "ETF_POLICY_BLOCKED"
REASON_INSUFFICIENT_HISTORY = "ETF_INSUFFICIENT_HISTORY"
REASON_INVALID_PRICE = "ETF_INVALID_PRICE"
REASON_MISSING_ADV20 = "ETF_MISSING_ADV20"
REASON_LOW_LIQUIDITY_ADV20 = "ETF_LOW_LIQUIDITY_ADV20"
REASON_OVERSEAS_PREMIUM_MISSING = "ETF_OVERSEAS_PREMIUM_MISSING"
REASON_PREMIUM_TOO_HIGH = "ETF_PREMIUM_TOO_HIGH"
REASON_UNAVAILABLE = "ETF_UNAVAILABLE"
REASON_ADV_PARTICIPATION_CAPPED = "ETF_ADV_PARTICIPATION_CAPPED"

_ALL_ETF_GROUPS: dict[str, str] = {**PANIC_SNIPER_UNIVERSE, **UNIVERSE}
OVERSEAS_ETF_CODES: frozenset[str] = frozenset(
    code for code, group in _ALL_ETF_GROUPS.items() if group == "overseas"
)
RESERVE_ETF_CODES: frozenset[str] = frozenset(
    code for code, group in _ALL_ETF_GROUPS.items() if group == "reserve"
)
T0_ETF_GROUPS: frozenset[str] = frozenset({"overseas", "gold", "duration", "reserve"})
T0_ETF_CODES: frozenset[str] = frozenset(
    code for code, group in _ALL_ETF_GROUPS.items() if group in T0_ETF_GROUPS
)


def is_t0_etf(security_code: str) -> bool:
    """Return True if the ETF belongs to an A-share T+0 eligible category."""
    return str(security_code).strip().upper() in T0_ETF_CODES


@dataclass(frozen=True)
class ScaledETFTargets:
    """Budget-scaled ETF targets split cleanly between tradable ETFs and explicit CASH."""

    effective_date: pd.Timestamp
    etf_budget: float
    tradable_targets: pd.DataFrame
    cash_weight: float
    strategy_allocations: dict[str, float]
    sleeve_targets: pd.DataFrame


@dataclass(frozen=True)
class FeasibleETFTargets:
    """Deterministic post-feasibility ETF targets with strict CASH fallback accounting."""

    effective_date: pd.Timestamp
    etf_budget: float
    targets: pd.DataFrame
    invested_weight: float
    explicit_cash_weight: float
    fallback_cash_weight: float
    total_cash_weight: float
    blocked_count: int
    capped_count: int


def _normalize_date(value: pd.Timestamp | str) -> pd.Timestamp:
    ts = pd.Timestamp(value)
    if pd.isna(ts):
        raise ValueError("date value must not be NaT")
    if ts.tzinfo is not None:
        ts = ts.tz_convert(LOCAL_TZ).tz_localize(None)
    return ts.normalize()


def _extract_target_dates(frame: pd.DataFrame) -> pd.Series:
    if "effective_date" in frame.columns:
        raw = pd.to_datetime(frame["effective_date"], errors="raise")
        if getattr(raw.dt, "tz", None) is not None:
            raw = raw.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
        return raw.dt.normalize()
    if "effective_from" in frame.columns:
        raw = pd.to_datetime(frame["effective_from"], errors="raise")
        if getattr(raw.dt, "tz", None) is not None:
            raw = raw.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
        return raw.dt.normalize()
    raise ValueError("etf_targets must contain 'effective_date' or 'effective_from'")


def scale_etf_targets_by_budget(
    etf_targets: pd.DataFrame,
    etf_allocations: Mapping[str, float],
    *,
    effective_date: pd.Timestamp | str,
    cadence: str | None = None,
    exact_date: bool = False,
    known_at_cutoff: pd.Timestamp | str | None = None,
    weight_tolerance: float = 1e-6,
) -> ScaledETFTargets:
    """Scale ``saa_etf_target/1.0`` sleeve weights by FPE ETF budget allocations.

    Each allocated ETF strategy must provide a complete, unique, long-only snapshot
    whose weights (including any ``CASH`` rows) sum to ``1.0`` within ``weight_tolerance``.
    Sleeves are multiplied by their FPE budget, merged across strategies, and split
    into tradable ETF rows (``security_code != "CASH"``) and explicit ``cash_weight``.
    """
    eff_date = _normalize_date(effective_date)
    cleaned_allocs: dict[str, float] = {}
    for sid, raw_w in etf_allocations.items():
        w = float(raw_w)
        if not np.isfinite(w) or w < -1e-12:
            raise ValueError(f"invalid ETF budget allocation for {sid!r}: {raw_w!r}")
        if w > 1e-12:
            cleaned_allocs[str(sid)] = w

    total_budget = float(sum(cleaned_allocs.values()))
    if total_budget > 1.0 + weight_tolerance:
        raise ValueError(f"sum of etf_allocations ({total_budget:.6f}) exceeds 1.0")

    tradable_cols = [
        "effective_date",
        "security_code",
        "requested_weight",
        "contributing_strategy_count",
        "contributing_strategies",
        "sleeve_snapshot_date",
    ]
    sleeve_cols = [
        "strategy_id",
        "strategy_version",
        "cadence",
        "signal_date",
        "snapshot_effective_date",
        "effective_date",
        "security_code",
        "sleeve_weight",
        "budget_allocation",
        "portfolio_weight",
    ]
    if not cleaned_allocs:
        return ScaledETFTargets(
            effective_date=eff_date,
            etf_budget=0.0,
            tradable_targets=pd.DataFrame(columns=tradable_cols),
            cash_weight=0.0,
            strategy_allocations={},
            sleeve_targets=pd.DataFrame(columns=sleeve_cols),
        )

    if etf_targets is None or etf_targets.empty:
        raise ValueError("etf_targets is empty while non-zero etf_allocations were requested")

    required_cols = {"strategy_id", "security_code", "target_weight"}
    missing = required_cols - set(etf_targets.columns)
    if missing:
        raise ValueError(f"etf_targets missing required columns: {sorted(missing)}")

    work = etf_targets.copy()
    work["_eff_date"] = _extract_target_dates(work)
    if "schema_version" in work.columns:
        bad_schema = work["schema_version"].dropna().astype(str).ne(SCHEMA_ETF_TARGET)
        if bad_schema.any():
            raise ValueError(f"unsupported etf_targets schema_version; expected {SCHEMA_ETF_TARGET}")

    if known_at_cutoff is not None and "known_at" in work.columns:
        cutoff = pd.Timestamp(known_at_cutoff)
        known = pd.to_datetime(work["known_at"], errors="raise")
        if cutoff.tzinfo is None and getattr(known.dt, "tz", None) is not None:
            cutoff = cutoff.tz_localize(LOCAL_TZ)
        elif cutoff.tzinfo is not None and getattr(known.dt, "tz", None) is None:
            known = known.dt.tz_localize(LOCAL_TZ)
        work = work.loc[known <= cutoff].copy()

    if cadence is not None:
        if "cadence" not in work.columns:
            raise ValueError("cadence filter specified but etf_targets lacks 'cadence' column")
        work = work.loc[work["cadence"].astype(str).eq(cadence)].copy()

    sleeve_records: list[dict[str, Any]] = []
    for sid, alloc in sorted(cleaned_allocs.items()):
        sub = work.loc[work["strategy_id"].astype(str).eq(sid)].copy()
        if sub.empty:
            raise ValueError(f"missing ETF targets for allocated strategy {sid!r}")

        if cadence is None and "cadence" in sub.columns:
            cadences = sorted(sub["cadence"].dropna().astype(str).unique().tolist())
            if len(cadences) > 1:
                raise ValueError(
                    f"ambiguous cadences {cadences} for ETF strategy {sid!r}; pass cadence=..."
                )

        if "strategy_version" in sub.columns:
            versions = sorted(sub["strategy_version"].dropna().astype(str).unique().tolist())
            if len(versions) > 1:
                raise ValueError(f"multiple strategy_versions {versions} for ETF strategy {sid!r}")

        if exact_date:
            snap = sub.loc[sub["_eff_date"].eq(eff_date)].copy()
            if snap.empty:
                raise ValueError(
                    f"no exact ETF target snapshot for {sid!r} on {eff_date.strftime('%Y-%m-%d')}"
                )
            snap_date = eff_date
        else:
            eligible_snaps = sub.loc[sub["_eff_date"].le(eff_date)]
            if eligible_snaps.empty:
                raise ValueError(
                    f"no ETF target snapshot for {sid!r} on or before {eff_date.strftime('%Y-%m-%d')}"
                )
            snap_date = eligible_snaps["_eff_date"].max()
            snap = eligible_snaps.loc[eligible_snaps["_eff_date"].eq(snap_date)].copy()

        codes = snap["security_code"].astype(str)
        if codes.isna().any() or codes.str.strip().eq("").any() or codes.duplicated().any():
            raise ValueError(
                f"duplicate or blank security_code in ETF target snapshot for {sid!r} on {snap_date.date()}"
            )

        weights = pd.to_numeric(snap["target_weight"], errors="coerce")
        if not np.isfinite(weights).all() or weights.lt(-1e-12).any():
            raise ValueError(f"invalid negative or non-finite target_weight for {sid!r}")
        weight_sum = float(weights.sum())
        if not np.isclose(weight_sum, 1.0, atol=weight_tolerance):
            raise ValueError(
                f"ETF target weights for {sid!r} on {snap_date.date()} sum to {weight_sum:.8f}, expected 1.0"
            )

        version_val = (
            str(snap["strategy_version"].iloc[0])
            if "strategy_version" in snap.columns and pd.notna(snap["strategy_version"].iloc[0])
            else ""
        )
        cadence_val = (
            str(snap["cadence"].iloc[0])
            if "cadence" in snap.columns and pd.notna(snap["cadence"].iloc[0])
            else (cadence or "")
        )
        sig_date_val = (
            _normalize_date(snap["signal_date"].iloc[0])
            if "signal_date" in snap.columns and pd.notna(snap["signal_date"].iloc[0])
            else pd.NaT
        )

        for code, w in zip(codes.tolist(), weights.to_numpy(dtype=float), strict=True):
            if w <= 0.0:
                continue
            sleeve_records.append(
                {
                    "strategy_id": sid,
                    "strategy_version": version_val,
                    "cadence": cadence_val,
                    "signal_date": sig_date_val,
                    "snapshot_effective_date": snap_date,
                    "effective_date": eff_date,
                    "security_code": code,
                    "sleeve_weight": float(w),
                    "budget_allocation": float(alloc),
                    "portfolio_weight": float(w * alloc),
                }
            )

    sleeve_df = pd.DataFrame(sleeve_records, columns=sleeve_cols)
    cash_mask = sleeve_df["security_code"].eq(CASH)
    cash_weight = float(sleeve_df.loc[cash_mask, "portfolio_weight"].sum())

    tradable = sleeve_df.loc[~cash_mask].copy()
    if tradable.empty:
        tradable_df = pd.DataFrame(columns=tradable_cols)
    else:
        grouped_rows: list[dict[str, Any]] = []
        for code, grp in tradable.groupby("security_code", sort=True):
            strats = sorted(grp["strategy_id"].astype(str).unique().tolist())
            grouped_rows.append(
                {
                    "effective_date": eff_date,
                    "security_code": str(code),
                    "requested_weight": float(grp["portfolio_weight"].sum()),
                    "contributing_strategy_count": len(strats),
                    "contributing_strategies": ",".join(strats),
                    "sleeve_snapshot_date": grp["snapshot_effective_date"].max(),
                }
            )
        tradable_df = pd.DataFrame(grouped_rows, columns=tradable_cols)

    total_reconciled = float(tradable_df["requested_weight"].sum()) + cash_weight
    if not np.isclose(total_reconciled, total_budget, atol=weight_tolerance):
        raise ValueError(
            f"scaled ETF targets ({total_reconciled:.8f}) disagree with etf_budget ({total_budget:.8f})"
        )

    return ScaledETFTargets(
        effective_date=eff_date,
        etf_budget=total_budget,
        tradable_targets=tradable_df,
        cash_weight=cash_weight,
        strategy_allocations=cleaned_allocs,
        sleeve_targets=sleeve_df,
    )


def _reference_price_lookup(
    reference_prices: Mapping[str, float] | pd.DataFrame | Market | None,
    effective_date: pd.Timestamp | None = None,
) -> dict[str, float]:
    if reference_prices is None:
        return {}
    if isinstance(reference_prices, Market):
        cal = reference_prices.closes.index
        if cal.empty:
            return {}
        if effective_date is not None and effective_date in cal:
            series = reference_prices.opens.loc[effective_date].combine_first(
                reference_prices.closes.loc[effective_date]
            )
        else:
            prior = cal[cal <= effective_date] if effective_date is not None else cal
            if prior.empty:
                return {}
            series = reference_prices.closes.loc[prior[-1]]
        out: dict[str, float] = {}
        for code, val in series.items():
            px = float(val) if pd.notna(val) else np.nan
            if np.isfinite(px) and px > 0.0:
                out[str(code)] = px
        return out
    if isinstance(reference_prices, Mapping):
        out = {}
        for code, val in reference_prices.items():
            try:
                px = float(val)
                if np.isfinite(px) and px > 0.0:
                    out[str(code)] = px
            except (TypeError, ValueError):
                continue
        return out
    if reference_prices.empty:
        return {}
    df = reference_prices.copy()
    code_col = next((c for c in ("security_code", "ts_code", "stock_code") if c in df.columns), None)
    price_col = next((c for c in ("reference_price", "price", "open", "close", "vwap") if c in df.columns), None)
    if code_col is None or price_col is None:
        return {}
    date_col = next((c for c in ("trade_date", "effective_date", "signal_date") if c in df.columns), None)
    if date_col is not None:
        df["_dt"] = pd.to_datetime(df[date_col], errors="coerce")
        if effective_date is not None:
            df = df.loc[df["_dt"].le(effective_date)]
        df = df.sort_values("_dt")
    df["_px"] = pd.to_numeric(df[price_col], errors="coerce")
    df = df.dropna(subset=[code_col, "_px"])
    df = df.loc[df["_px"].gt(0.0)]
    if df.empty:
        return {}
    latest = df.groupby(df[code_col].astype(str))["_px"].last()
    return {str(k): float(v) for k, v in latest.items() if np.isfinite(v) and v > 0.0}


def _extract_market_facts(
    eligibility_or_market: Market | pd.DataFrame | Mapping[str, Mapping[str, Any]],
    *,
    effective_date: pd.Timestamp | None,
    allocated_strategies: set[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return per-security market/eligibility facts and whether a price source was present."""
    if isinstance(eligibility_or_market, Market):
        market = eligibility_or_market
        cal = market.closes.index
        if cal.empty:
            return {}, True
        if effective_date is None:
            eval_date = cal[-1]
            prior_dates = cal[cal < eval_date]
            signal_date = prior_dates[-1] if not prior_dates.empty else eval_date
            price_row = market.opens.loc[eval_date]
        elif effective_date in cal:
            eval_date = effective_date
            prior_dates = cal[cal < eval_date]
            signal_date = prior_dates[-1] if not prior_dates.empty else None
            price_row = market.opens.loc[eval_date]
        else:
            prior_dates = cal[cal < effective_date]
            if prior_dates.empty:
                return {}, True
            signal_date = prior_dates[-1]
            price_row = market.closes.loc[signal_date]

        if signal_date is None:
            adv_row = pd.Series(np.nan, index=market.closes.columns)
            prem_row = pd.Series(np.nan, index=market.closes.columns)
        else:
            adv_window = market.amount.loc[:signal_date].tail(20)
            adv_row = adv_window.mean(skipna=False) if len(adv_window) >= 20 else pd.Series(np.nan, index=market.closes.columns)
            prem_row = market.premium.loc[signal_date]

        facts: dict[str, dict[str, Any]] = {}
        for code in market.closes.columns:
            px_val = float(price_row.get(code, np.nan))
            adv_val = float(adv_row.get(code, np.nan))
            prem_val = float(prem_row.get(code, np.nan))
            is_susp = not (np.isfinite(px_val) and px_val > 0.0)
            facts[str(code)] = {
                "price": px_val,
                "adv20_cny": adv_val,
                "premium": prem_val,
                "is_suspended": is_susp,
                "policy_allowed": True,
                "history_ok": True,
                "available": True,
            }
        return facts, True

    if isinstance(eligibility_or_market, Mapping):
        facts = {}
        has_any_price = False
        for code, raw in eligibility_or_market.items():
            row = dict(raw)
            price_key = next((k for k in ("reference_price", "price", "open", "close") if k in row), None)
            if price_key is not None:
                has_any_price = True
            adv_key = next((k for k in ("adv20_cny", "adv_cny", "adv20") if k in row), None)
            prem_key = next((k for k in ("premium", "premium_guard") if k in row), None)
            susp_key = next((k for k in ("is_suspended", "suspended") if k in row), None)
            facts[str(code)] = {
                "price": float(row[price_key]) if price_key is not None and row[price_key] is not None else np.nan,
                "has_price_field": price_key is not None,
                "adv20_cny": float(row[adv_key]) if adv_key is not None and row[adv_key] is not None else np.nan,
                "premium": float(row[prem_key]) if prem_key is not None and row[prem_key] is not None else np.nan,
                "is_suspended": bool(row[susp_key]) if susp_key is not None else False,
                "policy_allowed": bool(row["policy_allowed"]) if "policy_allowed" in row and row["policy_allowed"] is not None else True,
                "history_ok": bool(row["history_ok"]) if "history_ok" in row and row["history_ok"] is not None else True,
                "available": bool(row["available"]) if "available" in row and row["available"] is not None else True,
                "is_overseas": bool(row["is_overseas"]) if "is_overseas" in row and row["is_overseas"] is not None else None,
                "up_limit": float(row["up_limit"]) if "up_limit" in row and row["up_limit"] is not None else np.nan,
            }
        return facts, has_any_price

    if isinstance(eligibility_or_market, pd.DataFrame):
        if eligibility_or_market.empty:
            return {}, False
        df = eligibility_or_market.copy()
        code_col = next((c for c in ("security_code", "ts_code", "stock_code") if c in df.columns), None)
        if code_col is None:
            raise ValueError("eligibility_or_market DataFrame must contain 'security_code' or 'ts_code'")

        if allocated_strategies and "strategy_id" in df.columns:
            matched = df.loc[df["strategy_id"].astype(str).isin(allocated_strategies)]
            if not matched.empty:
                df = matched.copy()

        date_col = next((c for c in ("trade_date", "signal_date", "effective_date") if c in df.columns), None)
        if date_col is not None:
            dt_series = pd.to_datetime(df[date_col], errors="raise")
            if getattr(dt_series.dt, "tz", None) is not None:
                dt_series = dt_series.dt.tz_convert(LOCAL_TZ).dt.tz_localize(None)
            df["_dt"] = dt_series.dt.normalize()
            if effective_date is not None:
                df = df.loc[df["_dt"].le(effective_date)].copy()
            if df.empty:
                return {}, False

        price_col = next((c for c in ("reference_price", "price", "open", "close") if c in df.columns), None)
        adv_col = next((c for c in ("adv20_cny", "adv_cny", "adv20") if c in df.columns), None)
        prem_col = next((c for c in ("premium", "premium_guard") if c in df.columns), None)
        susp_col = next((c for c in ("is_suspended", "suspended") if c in df.columns), None)
        up_col = next((c for c in ("up_limit", "upper_limit") if c in df.columns), None)

        facts = {}
        for code, grp in df.groupby(df[code_col].astype(str), sort=True):
            if "_dt" in grp.columns:
                latest_dt = grp["_dt"].max()
                grp = grp.loc[grp["_dt"].eq(latest_dt)]
            if price_col is not None:
                px_vals = pd.to_numeric(grp[price_col], errors="coerce")
                px = float(px_vals.min()) if px_vals.notna().all() else np.nan
            else:
                px = np.nan
            if adv_col is not None:
                adv_vals = pd.to_numeric(grp[adv_col], errors="coerce")
                adv = float(adv_vals.min()) if adv_vals.notna().all() else np.nan
            else:
                adv = np.nan
            if prem_col is not None:
                prem_vals = pd.to_numeric(grp[prem_col], errors="coerce")
                prem = float(prem_vals.max()) if prem_vals.notna().any() else np.nan
            else:
                prem = np.nan
            facts[str(code)] = {
                "price": px,
                "has_price_field": price_col is not None,
                "adv20_cny": adv,
                "premium": prem,
                "is_suspended": bool(grp[susp_col].fillna(True).astype(bool).any()) if susp_col is not None else False,
                "policy_allowed": bool(grp["policy_allowed"].fillna(False).astype(bool).all()) if "policy_allowed" in grp.columns else True,
                "history_ok": bool(grp["history_ok"].fillna(False).astype(bool).all()) if "history_ok" in grp.columns else True,
                "available": bool(grp["available"].fillna(False).astype(bool).all()) if "available" in grp.columns else True,
                "is_overseas": bool(grp["is_overseas"].fillna(False).astype(bool).any()) if "is_overseas" in grp.columns else None,
                "up_limit": float(pd.to_numeric(grp[up_col], errors="coerce").min()) if up_col is not None else np.nan,
            }
        return facts, price_col is not None

    raise TypeError(f"unsupported eligibility_or_market type: {type(eligibility_or_market)!r}")


def project_etf_feasibility(
    scaled_targets: ScaledETFTargets | pd.DataFrame,
    eligibility_or_market: Market | pd.DataFrame | Mapping[str, Mapping[str, Any]],
    *,
    max_adv_participation: float = 0.05,
    min_adv20_cny: float = 50_000_000.0,
    max_premium: float = 0.03,
    capital_base_cny: float | None = None,
    reference_prices: Mapping[str, float] | pd.DataFrame | Market | None = None,
    effective_date: pd.Timestamp | str | None = None,
    overseas_codes: set[str] | frozenset[str] | None = None,
) -> FeasibleETFTargets:
    """Apply fail-closed ETF execution feasibility checks with strict CASH fallback.

    Per ADR-0001, blocked or participation-capped ETF weight is NEVER redistributed
    to other ETFs — every reduced weight unit goes strictly into ``fallback_cash_weight``.
    """
    if not np.isfinite(max_adv_participation) or max_adv_participation <= 0.0:
        raise ValueError("max_adv_participation must be finite and positive")
    if not np.isfinite(min_adv20_cny) or min_adv20_cny < 0.0:
        raise ValueError("min_adv20_cny must be finite and non-negative")
    if not np.isfinite(max_premium) or max_premium < 0.0:
        raise ValueError("max_premium must be finite and non-negative")
    if capital_base_cny is not None and (not np.isfinite(capital_base_cny) or capital_base_cny <= 0.0):
        raise ValueError("capital_base_cny must be finite and positive when provided")

    overseas = OVERSEAS_ETF_CODES if overseas_codes is None else frozenset(overseas_codes)

    if isinstance(scaled_targets, ScaledETFTargets):
        eff_date = _normalize_date(effective_date) if effective_date is not None else scaled_targets.effective_date
        tradable_in = scaled_targets.tradable_targets.copy()
        explicit_cash = float(scaled_targets.cash_weight)
        etf_budget = float(scaled_targets.etf_budget)
        allocated_strategies = set(scaled_targets.strategy_allocations)
    else:
        df_in = scaled_targets.copy() if scaled_targets is not None else pd.DataFrame()
        if effective_date is not None:
            eff_date = _normalize_date(effective_date)
        elif not df_in.empty and "effective_date" in df_in.columns:
            eff_date = _normalize_date(df_in["effective_date"].iloc[0])
        else:
            eff_date = pd.NaT
        if df_in.empty:
            tradable_in = pd.DataFrame(columns=["security_code", "requested_weight"])
            explicit_cash = 0.0
            etf_budget = 0.0
        else:
            w_col = "requested_weight" if "requested_weight" in df_in.columns else "target_weight"
            if "security_code" not in df_in.columns or w_col not in df_in.columns:
                raise ValueError("scaled_targets DataFrame must contain 'security_code' and weight column")
            df_in["_w"] = pd.to_numeric(df_in[w_col], errors="raise")
            if not np.isfinite(df_in["_w"]).all() or df_in["_w"].lt(-1e-12).any():
                raise ValueError("scaled_targets weights must be finite and non-negative")
            cash_rows = df_in["security_code"].astype(str).eq(CASH)
            explicit_cash = float(df_in.loc[cash_rows, "_w"].sum())
            tradable = df_in.loc[~cash_rows].copy()
            if tradable.empty:
                tradable_in = pd.DataFrame(columns=["security_code", "requested_weight"])
            else:
                # Group by a real column. Pandas 2.3 drops a grouper that is not
                # one of the frame's columns; pandas 3.x keeps it.
                tradable["security_code"] = tradable["security_code"].astype(str)
                tradable_in = (
                    tradable.groupby("security_code", as_index=False)["_w"]
                    .sum()
                    .rename(columns={"_w": "requested_weight"})
                )
                if "contributing_strategy_count" in tradable.columns:
                    cnt_map = (
                        tradable.groupby("security_code")["contributing_strategy_count"]
                        .max()
                        .to_dict()
                    )
                    tradable_in["contributing_strategy_count"] = (
                        tradable_in["security_code"].map(cnt_map).fillna(1).astype(int)
                    )
            etf_budget = float(tradable_in["requested_weight"].sum()) + explicit_cash
        allocated_strategies = None

    out_cols = [
        "effective_date",
        "security_code",
        "requested_weight",
        "feasible_weight",
        "blocked_weight",
        "status",
        "reason_codes",
        "adv20_cny",
        "premium",
        "reference_price",
        "contributing_strategy_count",
    ]
    if tradable_in.empty:
        return FeasibleETFTargets(
            effective_date=eff_date,
            etf_budget=etf_budget,
            targets=pd.DataFrame(columns=out_cols),
            invested_weight=0.0,
            explicit_cash_weight=explicit_cash,
            fallback_cash_weight=0.0,
            total_cash_weight=explicit_cash,
            blocked_count=0,
            capped_count=0,
        )

    facts, source_has_price = _extract_market_facts(
        eligibility_or_market,
        effective_date=None if pd.isna(eff_date) else eff_date,
        allocated_strategies=allocated_strategies,
    )
    ext_prices = _reference_price_lookup(reference_prices, None if pd.isna(eff_date) else eff_date)
    check_price = source_has_price or (reference_prices is not None)

    rows: list[dict[str, Any]] = []
    blocked_count = 0
    capped_count = 0

    for _, row in tradable_in.sort_values("security_code").iterrows():
        code = str(row["security_code"])
        req_w = float(row["requested_weight"])
        strat_cnt = int(row["contributing_strategy_count"]) if "contributing_strategy_count" in row.index and pd.notna(row["contributing_strategy_count"]) else 1
        reasons: list[str] = []

        info = facts.get(code)
        if info is None:
            reasons.append(REASON_MISSING_MARKET_DATA)
            rows.append(
                {
                    "effective_date": eff_date,
                    "security_code": code,
                    "requested_weight": req_w,
                    "feasible_weight": 0.0,
                    "blocked_weight": req_w,
                    "status": "BLOCKED",
                    "reason_codes": ";".join(reasons),
                    "adv20_cny": np.nan,
                    "premium": np.nan,
                    "reference_price": ext_prices.get(code, np.nan),
                    "contributing_strategy_count": strat_cnt,
                }
            )
            blocked_count += 1
            continue

        adv20 = float(info.get("adv20_cny", np.nan))
        prem = float(info.get("premium", np.nan))
        market_px = float(info.get("price", np.nan))
        px = ext_prices[code] if code in ext_prices else market_px

        if bool(info.get("is_suspended", False)):
            reasons.append(REASON_SUSPENDED)
        up_lim = float(info.get("up_limit", np.nan))
        if np.isfinite(up_lim) and up_lim > 0.0 and np.isfinite(px) and px >= up_lim * 0.999:
            reasons.append(REASON_LIMIT_UP_LOCKED)
        if not bool(info.get("policy_allowed", True)):
            reasons.append(REASON_POLICY_BLOCKED)
        if not bool(info.get("history_ok", True)):
            reasons.append(REASON_INSUFFICIENT_HISTORY)

        row_has_price = bool(info.get("has_price_field", source_has_price)) or (reference_prices is not None)
        if check_price and row_has_price:
            market_px_invalid = bool(info.get("has_price_field", source_has_price)) and not (
                np.isfinite(market_px) and market_px > 0.0
            )
            if market_px_invalid or not (np.isfinite(px) and px > 0.0):
                reasons.append(REASON_INVALID_PRICE)

        if not np.isfinite(adv20):
            reasons.append(REASON_MISSING_ADV20)
        elif adv20 < float(min_adv20_cny):
            reasons.append(REASON_LOW_LIQUIDITY_ADV20)

        is_overseas = (
            bool(info["is_overseas"])
            if info.get("is_overseas") is not None
            else (code in overseas)
        )
        if is_overseas:
            if not np.isfinite(prem):
                reasons.append(REASON_OVERSEAS_PREMIUM_MISSING)
            elif prem > float(max_premium):
                reasons.append(REASON_PREMIUM_TOO_HIGH)
        elif np.isfinite(prem) and prem > float(max_premium):
            reasons.append(REASON_PREMIUM_TOO_HIGH)

        if not bool(info.get("available", True)) and not reasons:
            reasons.append(REASON_UNAVAILABLE)

        if reasons:
            feas_w = 0.0
            status = "BLOCKED"
            blocked_count += 1
        else:
            feas_w = req_w
            status = "FEASIBLE"
            if capital_base_cny is not None and np.isfinite(adv20):
                max_weight_by_adv = (float(max_adv_participation) * adv20) / float(capital_base_cny)
                if feas_w > max_weight_by_adv + 1e-12:
                    feas_w = max(0.0, max_weight_by_adv)
                    reasons.append(REASON_ADV_PARTICIPATION_CAPPED)
                    if feas_w <= 1e-12:
                        feas_w = 0.0
                        status = "BLOCKED"
                        blocked_count += 1
                    else:
                        status = "CAPPED"
                        capped_count += 1

        rows.append(
            {
                "effective_date": eff_date,
                "security_code": code,
                "requested_weight": req_w,
                "feasible_weight": feas_w,
                "blocked_weight": req_w - feas_w,
                "status": status,
                "reason_codes": ";".join(reasons),
                "adv20_cny": adv20,
                "premium": prem,
                "reference_price": px,
                "contributing_strategy_count": strat_cnt,
            }
        )

    out_df = pd.DataFrame(rows, columns=out_cols)
    invested_weight = float(out_df["feasible_weight"].sum())
    fallback_cash = float(out_df["blocked_weight"].sum())
    total_cash = explicit_cash + fallback_cash

    if not np.isclose(invested_weight + total_cash, etf_budget, atol=1e-9):
        raise ValueError(
            f"ETF feasibility ledger mismatch: invested({invested_weight:.8f}) + "
            f"cash({total_cash:.8f}) != budget({etf_budget:.8f})"
        )

    return FeasibleETFTargets(
        effective_date=eff_date,
        etf_budget=etf_budget,
        targets=out_df,
        invested_weight=invested_weight,
        explicit_cash_weight=explicit_cash,
        fallback_cash_weight=fallback_cash,
        total_cash_weight=total_cash,
        blocked_count=blocked_count,
        capped_count=capped_count,
    )


def plan_etf_netted_delta_orders(
    feasible_targets: FeasibleETFTargets | pd.DataFrame,
    current_etf_holdings: pd.DataFrame | None,
    *,
    capital_base_cny: float,
    reference_prices: Mapping[str, float] | pd.DataFrame | Market | None,
    lot_size: int = 100,
    effective_date: pd.Timestamp | str | None = None,
    weight_deadband: float = 0.0,
    min_order_notional_cny: float | None = None,
) -> pd.DataFrame:
    """Build unified, wash-trade-free 100-share board-lot netted delta ETF orders.

    Each ETF appears at most once with a single net action in
    ``{"BUY", "SELL", "HOLD", "LOT_TOO_SMALL"}``. Fails closed if any active target
    or held ETF lacks a valid finite positive reference price.
    """
    cap = float(capital_base_cny)
    if not np.isfinite(cap) or cap <= 0.0:
        raise ValueError(f"capital_base_cny must be finite and positive, got {capital_base_cny!r}")
    lot = int(lot_size)
    if lot <= 0:
        raise ValueError(f"lot_size must be positive, got {lot_size!r}")
    deadband = float(weight_deadband)
    if not np.isfinite(deadband) or deadband < 0.0:
        raise ValueError(f"weight_deadband must be finite and non-negative, got {weight_deadband!r}")
    min_ord_cny = (
        float(min_order_notional_cny)
        if (min_order_notional_cny is not None and float(min_order_notional_cny) > 0.0)
        else 0.0
    )

    columns = [
        "effective_date",
        "security_code",
        "contributing_strategy_count",
        "current_weight",
        "target_weight",
        "delta_weight",
        "current_notional",
        "target_notional",
        "delta_notional",
        "reference_price",
        "current_shares",
        "target_shares",
        "delta_shares",
        "order_shares",
        "order_notional",
        "rounding_residual_notional",
        "action",
    ]

    if isinstance(feasible_targets, FeasibleETFTargets):
        tdf = feasible_targets.targets.copy()
        inferred_eff = _normalize_date(effective_date) if effective_date is not None else feasible_targets.effective_date
    else:
        tdf = feasible_targets.copy() if feasible_targets is not None else pd.DataFrame()
        if effective_date is not None:
            inferred_eff = _normalize_date(effective_date)
        elif not tdf.empty and "effective_date" in tdf.columns:
            inferred_eff = _normalize_date(tdf["effective_date"].iloc[0])
        else:
            inferred_eff = pd.NaT

    target_map: dict[str, float] = {}
    strat_count_map: dict[str, int] = {}
    embedded_prices: dict[str, float] = {}

    if not tdf.empty:
        code_col = next((c for c in ("security_code", "ts_code", "stock_code") if c in tdf.columns), None)
        w_col = next(
            (c for c in ("feasible_weight", "target_weight", "requested_weight") if c in tdf.columns),
            None,
        )
        if code_col is None or w_col is None:
            raise ValueError("feasible_targets must contain security_code and feasible_weight/target_weight")
        tdf["_w"] = pd.to_numeric(tdf[w_col], errors="raise")
        if not np.isfinite(tdf["_w"]).all() or tdf["_w"].lt(-1e-12).any():
            raise ValueError("feasible_targets weights must be finite and non-negative")
        for code, grp in tdf.groupby(tdf[code_col].astype(str), sort=True):
            if code == CASH:
                continue
            w = float(grp["_w"].sum())
            if w > 1e-12:
                target_map[code] = w
            if "contributing_strategy_count" in grp.columns:
                strat_count_map[code] = int(
                    pd.to_numeric(grp["contributing_strategy_count"], errors="coerce").fillna(0).max()
                )
            else:
                strat_count_map[code] = 1
            if "reference_price" in grp.columns:
                px_vals = pd.to_numeric(grp["reference_price"], errors="coerce").dropna()
                px_vals = px_vals.loc[px_vals.gt(0.0)]
                if not px_vals.empty:
                    embedded_prices[code] = float(px_vals.iloc[-1])

    current_map: dict[str, float] = {}
    current_shares_explicit: dict[str, float] = {}
    if current_etf_holdings is not None and not current_etf_holdings.empty:
        hdf = current_etf_holdings.copy()
        h_code_col = next((c for c in ("security_code", "ts_code", "stock_code") if c in hdf.columns), None)
        if h_code_col is None:
            raise ValueError("current_etf_holdings must contain 'security_code', 'ts_code', or 'stock_code'")
        hw_col = next((c for c in ("portfolio_weight", "weight", "current_weight") if c in hdf.columns), None)
        has_shares = "shares" in hdf.columns
        if hw_col is None and not has_shares:
            raise ValueError("current_etf_holdings must contain weight or shares column")
        for code, grp in hdf.groupby(hdf[h_code_col].astype(str), sort=True):
            if code == CASH:
                continue
            if hw_col is not None:
                hw = float(pd.to_numeric(grp[hw_col], errors="coerce").fillna(0.0).clip(lower=0.0).sum())
                if hw > 1e-12:
                    current_map[code] = hw
            if has_shares:
                sh = float(pd.to_numeric(grp["shares"], errors="coerce").fillna(0.0).clip(lower=0.0).sum())
                if sh > 0.0:
                    current_shares_explicit[code] = sh

    all_codes = sorted(set(target_map) | set(current_map) | set(current_shares_explicit))
    if not all_codes:
        return pd.DataFrame(columns=columns)

    px_map = dict(embedded_prices)
    px_map.update(
        _reference_price_lookup(reference_prices, None if pd.isna(inferred_eff) else inferred_eff)
    )

    rows: list[dict[str, Any]] = []
    for code in all_codes:
        px = px_map.get(code, np.nan)
        if not (np.isfinite(px) and px > 0.0):
            raise ValueError(f"missing or invalid reference price for ETF {code!r}")

        tw = float(target_map.get(code, 0.0))
        if code in current_shares_explicit:
            c_shares = float(current_shares_explicit[code])
            c_notional = c_shares * px
            cw = current_map.get(code, c_notional / cap)
        else:
            cw = float(current_map.get(code, 0.0))
            c_notional = cw * cap
            c_shares = float(np.floor((c_notional / px) / lot) * lot)

        dw = tw - cw
        t_notional = tw * cap
        d_notional = dw * cap
        t_shares = float(np.floor((t_notional / px + 1e-9) / lot) * lot) if tw > 1e-12 else 0.0

        in_deadband = (
            deadband > 0.0
            and tw > 1e-12
            and cw > 1e-12
            and abs(dw) < deadband
        )
        if in_deadband:
            t_shares = c_shares
            d_shares = 0.0
        elif tw <= 1e-12 and c_shares > 0.0:
            # Full liquidation sells entire held balance (including any odd lot).
            d_shares = -c_shares
        else:
            raw_delta = t_shares - c_shares
            d_shares = float(np.sign(raw_delta) * np.floor(abs(raw_delta) / lot) * lot)

        if d_shares > 0.0:
            action = "BUY"
        elif d_shares < 0.0:
            action = "SELL"
        elif not in_deadband and c_shares <= 0.0 and tw > 1e-12:
            action = "LOT_TOO_SMALL"
        else:
            action = "HOLD"

        order_shares = abs(d_shares)
        order_notional = order_shares * px
        is_full_liquidation = action == "SELL" and tw <= 1e-12
        if (
            min_ord_cny > 0.0
            and action in {"BUY", "SELL"}
            and not is_full_liquidation
            and order_notional < min_ord_cny
        ):
            t_shares = c_shares
            d_shares = 0.0
            order_shares = 0.0
            order_notional = 0.0
            action = "HOLD"
        residual_notional = max(0.0, t_notional - (t_shares * px))

        rows.append(
            {
                "effective_date": inferred_eff,
                "security_code": code,
                "contributing_strategy_count": strat_count_map.get(code, 0),
                "current_weight": cw,
                "target_weight": tw,
                "delta_weight": dw,
                "current_notional": c_notional,
                "target_notional": t_notional,
                "delta_notional": d_notional,
                "reference_price": px,
                "current_shares": c_shares,
                "target_shares": t_shares,
                "delta_shares": d_shares,
                "order_shares": order_shares,
                "order_notional": order_notional,
                "rounding_residual_notional": residual_notional,
                "action": action,
            }
        )

    return pd.DataFrame(rows, columns=columns)


def combine_stock_and_etf_portfolio_summary(
    stock_targets: pd.DataFrame | None,
    etf_feasible_targets: FeasibleETFTargets | pd.DataFrame | None,
    *,
    stock_budget: float,
    etf_budget: float,
    tolerance: float = 1e-6,
) -> dict[str, Any]:
    """Verify combined stock + ETF + cash portfolio ledger sums strictly to 1.0.

    Returns total invested breakdown, full cash decomposition
    (``stock_unallocated_cash``, ``etf_reserve_cash``, ``unassigned_portfolio_cash``),
    and asset counts. Fails closed if any sleeve overspends its FPE budget or if
    ``stock_invested + etf_invested + total_cash`` deviates from ``1.0`` beyond ``tolerance``.
    """
    sb = float(stock_budget)
    eb = float(etf_budget)
    if not (np.isfinite(sb) and np.isfinite(eb)) or sb < -tolerance or eb < -tolerance:
        raise ValueError(f"invalid budgets: stock_budget={stock_budget!r}, etf_budget={etf_budget!r}")
    sb = max(0.0, sb)
    eb = max(0.0, eb)
    if sb + eb > 1.0 + tolerance:
        raise ValueError(f"stock_budget ({sb:.6f}) + etf_budget ({eb:.6f}) exceeds 1.0")

    # Stock invested weight
    stock_invested = 0.0
    stock_count = 0
    if stock_targets is not None and not stock_targets.empty:
        w_col = next(
            (c for c in ("feasible_weight", "feasible_portfolio_weight", "target_weight", "requested_weight") if c in stock_targets.columns),
            None,
        )
        if w_col is None:
            raise ValueError("stock_targets must contain a weight column")
        code_col = next((c for c in ("stock_code", "security_code", "ts_code") if c in stock_targets.columns), None)
        sdf = stock_targets.copy()
        if code_col is not None:
            sdf = sdf.loc[sdf[code_col].astype(str).ne(CASH)]
        weights = pd.to_numeric(sdf[w_col], errors="raise")
        if not np.isfinite(weights).all() or weights.lt(-1e-12).any():
            raise ValueError("stock_targets weights must be finite and non-negative")
        stock_invested = float(weights.sum())
        if code_col is not None:
            stock_count = int(sdf.loc[weights.gt(1e-12), code_col].nunique())
        else:
            stock_count = int(weights.gt(1e-12).sum())

    if stock_invested > sb + tolerance:
        raise ValueError(
            f"stock_invested ({stock_invested:.8f}) exceeds stock_budget ({sb:.8f})"
        )
    stock_unallocated_cash = max(0.0, sb - stock_invested)

    # ETF invested weight & cash decomposition
    etf_invested = 0.0
    etf_count = 0
    etf_explicit_cash = 0.0
    etf_fallback_cash = 0.0
    etf_money_market_etf_weight = 0.0
    if isinstance(etf_feasible_targets, FeasibleETFTargets):
        if not np.isclose(etf_feasible_targets.etf_budget, eb, atol=tolerance):
            raise ValueError(
                f"etf_feasible_targets.etf_budget ({etf_feasible_targets.etf_budget:.8f}) "
                f"disagrees with etf_budget ({eb:.8f})"
            )
        etf_invested = float(etf_feasible_targets.invested_weight)
        etf_explicit_cash = float(etf_feasible_targets.explicit_cash_weight)
        etf_fallback_cash = float(etf_feasible_targets.fallback_cash_weight)
        if not etf_feasible_targets.targets.empty:
            active_etf = etf_feasible_targets.targets.loc[
                etf_feasible_targets.targets["feasible_weight"].gt(1e-12)
            ]
            etf_count = int(active_etf["security_code"].nunique())
            etf_money_market_etf_weight = float(
                active_etf.loc[
                    active_etf["security_code"].isin(RESERVE_ETF_CODES),
                    "feasible_weight",
                ].sum()
            )
    elif etf_feasible_targets is not None and not etf_feasible_targets.empty:
        edf = etf_feasible_targets.copy()
        w_col = next(
            (c for c in ("feasible_weight", "target_weight", "requested_weight") if c in edf.columns),
            None,
        )
        if w_col is None:
            raise ValueError("etf_feasible_targets DataFrame must contain a weight column")
        code_col = next((c for c in ("security_code", "ts_code", "stock_code") if c in edf.columns), None)
        weights_all = pd.to_numeric(edf[w_col], errors="raise")
        if not np.isfinite(weights_all).all() or weights_all.lt(-1e-12).any():
            raise ValueError("etf_feasible_targets weights must be finite and non-negative")
        if code_col is not None:
            cash_mask = edf[code_col].astype(str).eq(CASH)
            etf_explicit_cash = float(weights_all.loc[cash_mask].sum())
            non_cash = edf.loc[~cash_mask]
            non_cash_w = weights_all.loc[~cash_mask]
            etf_invested = float(non_cash_w.sum())
            etf_count = int(non_cash.loc[non_cash_w.gt(1e-12), code_col].nunique())
            etf_money_market_etf_weight = float(
                non_cash_w.loc[non_cash[code_col].astype(str).isin(RESERVE_ETF_CODES)].sum()
            )
        else:
            etf_invested = float(weights_all.sum())
            etf_count = int(weights_all.gt(1e-12).sum())

    if etf_invested > eb + tolerance:
        raise ValueError(
            f"etf_invested ({etf_invested:.8f}) exceeds etf_budget ({eb:.8f})"
        )
    etf_reserve_cash = max(0.0, eb - etf_invested)
    if isinstance(etf_feasible_targets, FeasibleETFTargets):
        if not np.isclose(etf_reserve_cash, etf_feasible_targets.total_cash_weight, atol=tolerance):
            raise ValueError(
                f"etf_reserve_cash ({etf_reserve_cash:.8f}) disagrees with "
                f"FeasibleETFTargets.total_cash_weight ({etf_feasible_targets.total_cash_weight:.8f})"
            )

    unassigned_portfolio_cash = max(0.0, 1.0 - sb - eb)
    total_cash = stock_unallocated_cash + etf_reserve_cash + unassigned_portfolio_cash
    total_weight = stock_invested + etf_invested + total_cash

    if not np.isclose(total_weight, 1.0, atol=tolerance):
        raise ValueError(
            f"combined portfolio ledger does not sum to 1.0: "
            f"stock_invested({stock_invested:.8f}) + etf_invested({etf_invested:.8f}) + "
            f"total_cash({total_cash:.8f}) = {total_weight:.8f}"
        )

    return {
        "stock_budget": round(sb, 8),
        "etf_budget": round(eb, 8),
        "total_allocated_budget": round(sb + eb, 8),
        "stock_invested": round(stock_invested, 8),
        "etf_invested": round(etf_invested, 8),
        "total_invested": round(stock_invested + etf_invested, 8),
        "total_cash": round(total_cash, 8),
        "total_weight": round(total_weight, 8),
        "cash_decomposition": {
            "stock_unallocated_cash": round(stock_unallocated_cash, 8),
            "etf_reserve_cash": round(etf_reserve_cash, 8),
            "etf_explicit_cash": round(etf_explicit_cash, 8),
            "etf_fallback_cash": round(etf_fallback_cash, 8),
            "unassigned_portfolio_cash": round(unassigned_portfolio_cash, 8),
        },
        "etf_money_market_etf_weight": round(etf_money_market_etf_weight, 8),
        "stock_position_count": stock_count,
        "etf_position_count": etf_count,
        "ledger_balanced": True,
    }


__all__ = [
    "FeasibleETFTargets",
    "OVERSEAS_ETF_CODES",
    "REASON_ADV_PARTICIPATION_CAPPED",
    "REASON_INSUFFICIENT_HISTORY",
    "REASON_INVALID_PRICE",
    "REASON_LOW_LIQUIDITY_ADV20",
    "REASON_MISSING_ADV20",
    "REASON_MISSING_MARKET_DATA",
    "REASON_OVERSEAS_PREMIUM_MISSING",
    "REASON_POLICY_BLOCKED",
    "REASON_PREMIUM_TOO_HIGH",
    "REASON_SUSPENDED",
    "REASON_UNAVAILABLE",
    "RESERVE_ETF_CODES",
    "SCHEMA_ETF_TARGET",
    "ScaledETFTargets",
    "combine_stock_and_etf_portfolio_summary",
    "plan_etf_netted_delta_orders",
    "project_etf_feasibility",
    "scale_etf_targets_by_budget",
]
