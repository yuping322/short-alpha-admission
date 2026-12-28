from __future__ import annotations


import math

import numpy as np
import pandas as pd


_MARKET_PHASES = {
    "RISK_ON_DIFFUSION": ("EMOTION_DIFFUSION", "情绪扩散"),
    "RISK_ON_CONCENTRATED": ("EMOTION_CONCENTRATION", "情绪集中"),
    "NEUTRAL_ROTATION": ("CHOPPY_ROTATION", "震荡轮动"),
    "REPAIR_WINDOW": ("RETREAT_REPAIR", "退潮修复"),
    "STRESS": ("RISK_CONTRACTION", "风险收缩"),
    "UNKNOWN": ("UNKNOWN", "未知"),
}


def market_phase(status: str) -> tuple[str, str]:
    """Return a human-facing phase while keeping policy status stable."""
    return _MARKET_PHASES.get(str(status), _MARKET_PHASES["UNKNOWN"])


def _classify_regime(ret5: float, limit_up_rate: float, limit_down_rate: float, limit_data_available: bool) -> str:
    """Frozen v1 regime classifier shared by snapshot and history paths."""
    if pd.isna(ret5) or not np.isfinite(float(ret5)):
        return "UNKNOWN"
    if not limit_data_available:
        if ret5 <= -0.05:
            return "STRESS"
        if ret5 >= 0.03:
            return "RISK_ON_DIFFUSION"
        if ret5 >= 0.01:
            return "RISK_ON_CONCENTRATED"
        return "REPAIR_WINDOW" if ret5 <= -0.01 else "NEUTRAL_ROTATION"
    if limit_down_rate >= 0.02 and ret5 <= -0.02:
        return "STRESS"
    if ret5 >= 0.03 and limit_up_rate >= 0.01:
        return "RISK_ON_DIFFUSION"
    if ret5 >= 0.01 and limit_up_rate > 0:
        return "RISK_ON_CONCENTRATED"
    if ret5 <= -0.01 and limit_up_rate > limit_down_rate:
        return "REPAIR_WINDOW"
    return "NEUTRAL_ROTATION"


def market_snapshot(prices: pd.DataFrame, trade_date: str | None = None) -> dict:
    """Create an observable, non-fitted market snapshot from T data only."""
    if prices.empty:
        return {"schema_version": "market_regime/1.0", "status": "UNKNOWN", "reason": "no_price_data", "is_fitted": False}
    frame = prices.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    date = pd.Timestamp(trade_date) if trade_date else frame["trade_date"].max()
    frame = frame[frame.trade_date.le(date)].sort_values(["stock_code", "trade_date"])
    if frame.empty:
        return {"schema_version": "market_regime/1.0", "status": "UNKNOWN", "reason": "no_data_at_trade_date", "is_fitted": False}
    grouped = frame.groupby("stock_code", sort=False)
    frame["ret_5d"] = grouped["close"].pct_change(5, fill_method=None).replace([np.inf, -np.inf], np.nan)
    frame["ret_20d"] = grouped["close"].pct_change(20, fill_method=None).replace([np.inf, -np.inf], np.nan)
    latest = frame[frame.trade_date.eq(frame.trade_date.max())].copy()
    ret5 = float(latest["ret_5d"].median()) if latest["ret_5d"].notna().any() else np.nan
    ret20 = float(latest["ret_20d"].median()) if latest["ret_20d"].notna().any() else np.nan
    limit_data_available = (("up_limit" in latest and "down_limit" in latest)
                            or "is_limit_up" in latest or "is_limit_down" in latest)
    if "up_limit" in latest and "down_limit" in latest:
        latest["is_limit_up"] = latest["close"].ge(latest["up_limit"] * 0.999) & latest["up_limit"].notna()
        latest["is_limit_down"] = latest["close"].le(latest["down_limit"] * 1.001) & latest["down_limit"].notna()
    limit_up_rate = float(latest.get("is_limit_up", pd.Series(False, index=latest.index)).mean())
    limit_down_rate = float(latest.get("is_limit_down", pd.Series(False, index=latest.index)).mean())
    amount = float(pd.to_numeric(latest.get("amount_cny", pd.Series(dtype=float)), errors="coerce").sum()) if "amount_cny" in latest else np.nan
    status = _classify_regime(ret5, limit_up_rate, limit_down_rate, limit_data_available)
    phase, phase_label = market_phase(status)
    return {
        "schema_version": "market_regime/1.0", "model_version": "short_alpha_regime_v1",
        "status": status, "trade_date": str(latest.trade_date.max().date()),
        "market_phase": phase, "market_phase_label": phase_label,
        "known_at": (
            str(pd.to_datetime(latest["known_at"], errors="coerce").dropna().max().isoformat())
            if "known_at" in latest.columns and pd.to_datetime(latest["known_at"], errors="coerce").notna().any()
            else f"{latest.trade_date.max().date()}T18:00:00+08:00"
        ), "universe_names": int(latest.stock_code.nunique()),
        "median_ret_5d": ret5, "median_ret_20d": ret20, "limit_up_rate": limit_up_rate,
        "limit_down_rate": limit_down_rate, "total_amount_cny": amount,
        "limit_data_available": limit_data_available,
        "features": {"trend_score": ret5, "limit_ecology_score": limit_up_rate - limit_down_rate,
                      "liquidity_score": amount},
        "input_fingerprints": [], "is_fitted": False, "health_status": "PASS",
    }


def regime_history(
    provider,
    start: str,
    end: str,
    definitions: dict | None = None,
) -> pd.DataFrame:
    """Return per-trade-date regime features and status, using T data only.

    Output columns:
      trade_date, status, confidence(PASS/WARN/BLOCK),
      median_ret_5d, limit_up_rate, limit_down_rate, total_amount_cny,
      limit_ecology_score, trend_score, liquidity_score,
      feature_health(PASS/WARN/BLOCK)

    Uses CSI1000 benchmark as reference universe.
    """
    from short_alpha_admission.market_data.contracts import DataRequest

    benchmark = provider.read("benchmark_csi1000", DataRequest.build(start=start, end=end))

    if benchmark.empty:
        return pd.DataFrame()

    benchmark = benchmark.copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    benchmark = benchmark.sort_values("trade_date")

    # Use point-in-time CSI1000 membership across [start, end] with a warmup
    # buffer so ret_5d/ret_20d are populated from the first requested date and
    # terminal constituents never leak into historical regime snapshots.
    from short_alpha_admission_extensions.strategies.small_cap_universe import (
        apply_universe_history,
        load_universe,
    )

    warmup_start = (pd.Timestamp(start) - pd.Timedelta(days=35)).strftime("%Y-%m-%d")
    universe_codes, universe_history = load_universe(provider, "csi1000", warmup_start, end)
    if not universe_codes:
        raise RuntimeError("CSI1000 universe is empty for regime history")

    # Read the stock-level inputs once for the whole history.  The previous
    # implementation called ``stk_limit`` and ``stock_daily`` once per day,
    # which turned a five-year regime build into thousands of full cache scans.
    # Keeping the computation in memory also makes the regime snapshot and its
    # input fingerprint refer to one coherent data read.
    all_prices = provider.read("stock_daily", DataRequest.build(
        start=warmup_start, end=end, stock_codes=universe_codes,
        columns=("stock_code", "trade_date", "close", "amount_cny", "volume_shares"),
    ))
    all_limits = provider.read("stk_limit", DataRequest.build(
        start=warmup_start, end=end, stock_codes=universe_codes,
        columns=("stock_code", "trade_date", "up_limit", "down_limit"),
    ))

    if not all_prices.empty:
        all_prices = all_prices.copy()
        all_prices["trade_date"] = pd.to_datetime(all_prices["trade_date"], errors="coerce")
        all_prices = all_prices.dropna(subset=["stock_code", "trade_date"])
        all_prices = all_prices.sort_values(["stock_code", "trade_date"])
        grouped = all_prices.groupby("stock_code", sort=False)
        all_prices["ret_5d"] = grouped["close"].pct_change(5, fill_method=None).replace([np.inf, -np.inf], np.nan)
        all_prices["ret_20d"] = grouped["close"].pct_change(20, fill_method=None).replace([np.inf, -np.inf], np.nan)
        if not universe_history.empty:
            all_prices = apply_universe_history(all_prices, universe_history)
        if not all_limits.empty:
            all_limits = all_limits.copy()
            all_limits["trade_date"] = pd.to_datetime(all_limits["trade_date"], errors="coerce")
            keep = [c for c in ["stock_code", "trade_date", "up_limit", "down_limit"] if c in all_limits]
            all_prices = all_prices.merge(
                all_limits[keep].drop_duplicates(["stock_code", "trade_date"]),
                on=["stock_code", "trade_date"], how="left",
            )

    def snapshot_from_latest(latest: pd.DataFrame) -> dict:
        if latest.empty:
            return market_snapshot(pd.DataFrame(), None)
        ret5 = float(latest["ret_5d"].median()) if latest["ret_5d"].notna().any() else np.nan
        ret20 = float(latest["ret_20d"].median()) if latest["ret_20d"].notna().any() else np.nan
        limit_data_available = {"up_limit", "down_limit"}.issubset(latest.columns)
        if limit_data_available:
            up = pd.to_numeric(latest["up_limit"], errors="coerce")
            down = pd.to_numeric(latest["down_limit"], errors="coerce")
            close = pd.to_numeric(latest["close"], errors="coerce")
            is_up = close.ge(up * 0.999) & up.notna()
            is_down = close.le(down * 1.001) & down.notna()
            limit_up_rate = float(is_up.mean())
            limit_down_rate = float(is_down.mean())
        else:
            limit_up_rate = np.nan
            limit_down_rate = np.nan
        amount = float(pd.to_numeric(latest.get("amount_cny"), errors="coerce").sum()) if "amount_cny" in latest else np.nan
        status = _classify_regime(ret5, limit_up_rate, limit_down_rate, limit_data_available)
        return {
            "status": status, "median_ret_5d": ret5, "median_ret_20d": ret20,
            "limit_up_rate": limit_up_rate, "limit_down_rate": limit_down_rate,
            "total_amount_cny": amount,
            "features": {"limit_ecology_score": limit_up_rate - limit_down_rate,
                          "trend_score": ret5, "liquidity_score": amount},
        }

    rows = []
    trade_dates = sorted(benchmark["trade_date"].unique())
    for date in trade_dates:
        date_str = str(pd.Timestamp(date).date())
        latest = all_prices[all_prices["trade_date"].eq(pd.Timestamp(date))] if not all_prices.empty else pd.DataFrame()
        snapshot = snapshot_from_latest(latest)

        # Determine feature health
        feature_health = "PASS"
        confidence = "PASS"
        if snapshot.get("status") == "UNKNOWN":
            feature_health = "WARN" if snapshot.get("reason") != "no_price_data" else "BLOCK"

        phase, phase_label = market_phase(snapshot.get("status", "UNKNOWN"))
        rows.append({
            "trade_date": date_str,
            "status": snapshot.get("status", "UNKNOWN"),
            "market_phase": phase,
            "market_phase_label": phase_label,
            "confidence": confidence,
            "median_ret_5d": snapshot.get("median_ret_5d"),
            "limit_up_rate": snapshot.get("limit_up_rate"),
            "limit_down_rate": snapshot.get("limit_down_rate"),
            "total_amount_cny": snapshot.get("total_amount_cny"),
            "limit_ecology_score": snapshot.get("features", {}).get("limit_ecology_score"),
            "trend_score": snapshot.get("features", {}).get("trend_score"),
            "liquidity_score": snapshot.get("features", {}).get("liquidity_score"),
            "feature_health": feature_health,
        })

    result = pd.DataFrame(rows)
    if not result.empty:
        known_statuses = {"RISK_ON_DIFFUSION", "NEUTRAL_ROTATION", "STRESS", "UNKNOWN",
                          "RISK_ON_CONCENTRATED", "REPAIR_WINDOW"}
        unknown = result[~result["status"].isin(known_statuses)]
        if not unknown.empty:
            result.loc[unknown.index, "status"] = "UNKNOWN"
    return result


def _admission_satisfies(decision: object, minimum: str) -> bool:
    # ``decision_table`` still contains the historical labels, while the
    # immutable run manifest exposes the three-stage review contract.  Accept
    # both at this boundary, but keep NO_DECISION fail-closed.
    rank = {
        "Reject": 0, "DataBlocked": 0, "NO_DECISION": 0,
        "Watch": 1,
        "Promote": 2, "OK": 2,
    }
    threshold = {"watch": 1, "promote": 2, "admission_validated": 2}.get(str(minimum).lower(), 2)
    return rank.get(str(decision), 0) >= threshold


def activation_plan(snapshot: dict, decisions: pd.DataFrame, policy: dict | None = None,
                    health_status: str = "PASS", manual_disable: bool = False) -> pd.DataFrame:
    """Generate a deterministic, fail-closed activation plan.

    Both point-in-time and historical plans use this evaluator. A policy rule
    cannot enable a strategy unless admission, production eligibility, data
    health, and the market-state contract all agree.
    """
    policy = policy or {}
    strategy_policy = policy.get("strategies", {})
    status = snapshot.get("status", "UNKNOWN")
    rows = []
    for row in decisions.to_dict("records"):
        sid = row.get("strategy_id")
        strategy_rule = strategy_policy.get(sid, {})
        rule = strategy_rule.get("rules", {}).get(status, {}) if isinstance(strategy_rule, dict) else {}
        hard_blocks = []
        if manual_disable:
            hard_blocks.append("manual_observation_disabled")
        if health_status != "PASS":
            hard_blocks.append("market_data_incomplete")
        if status == "UNKNOWN":
            hard_blocks.append("regime_unknown_without_support")
        decision = row.get(
            "review_decision",
            row.get("admission_decision", row.get("decision")),
        )
        if not _admission_satisfies(decision, policy.get("minimum_admission_status", "Promote")):
            hard_blocks.append("admission_not_validated")
        if not bool(strategy_rule.get("current_production_eligible", False)):
            hard_blocks.append("production_not_eligible")
        try:
            raw_mult = float(rule.get("weight_multiplier", 0.0))
        except (TypeError, ValueError):
            raw_mult = float("nan")
        if not math.isfinite(raw_mult):
            hard_blocks.append("invalid_weight_multiplier")
            raw_mult = 0.0
        enabled = bool(rule.get("enabled", False)) and raw_mult > 0.0 and not hard_blocks
        # Recommendation is policy-derived; never encode a stale strategy
        # roster in the regime engine.
        if not bool(rule.get("enabled", False)) or raw_mult <= 0.0:
            recommended_action = "PAUSE" if status == "STRESS" else "WATCH"
        elif hard_blocks:
            recommended_action = "WATCH"
        else:
            recommended_action = "CANDIDATE"
        rows.append({
            "trade_date": snapshot.get("trade_date"),
            "strategy_id": sid, "strategy_version": row.get("strategy_version"),
            "market_status": status, "enabled": enabled,
            "recommended_action": recommended_action,
            "weight_multiplier": raw_mult if enabled else 0.0,
            "profile_id": rule.get("profile_id"), "hard_blocks": ";".join(hard_blocks),
            "reason_codes": "policy_enabled" if enabled else "default_disabled_or_blocked",
            "policy_version": policy.get("policy_version", "not_loaded"),
            "effective_from": snapshot.get("trade_date"),
        })
    return pd.DataFrame(rows)
