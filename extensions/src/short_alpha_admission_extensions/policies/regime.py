from __future__ import annotations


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
    if pd.isna(ret5):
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
    frame["ret_5d"] = grouped["close"].pct_change(5)
    frame["ret_20d"] = grouped["close"].pct_change(20)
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
        "known_at": f"{latest.trade_date.max().date()}T18:00:00+08:00", "universe_names": int(latest.stock_code.nunique()),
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

    # Get CSI1000 benchmark data
    try:
        benchmark = provider.read("benchmark_csi1000", DataRequest.build(start=start, end=end))
    except Exception:
        try:
            benchmark = provider.read("index.csi1000_daily", DataRequest.build(start=start, end=end))
        except Exception:
            return pd.DataFrame()

    if benchmark.empty:
        return pd.DataFrame()

    benchmark = benchmark.copy()
    benchmark["trade_date"] = pd.to_datetime(benchmark["trade_date"])
    benchmark = benchmark.sort_values("trade_date")

    # Get stock-level data for limit-up/down and amount
    universe_codes = []
    # Primary: use provider.universe() which reads from text snapshot files
    try:
        codes = provider.universe("csi1000", as_of=end or start)
        if codes:
            universe_codes = codes
    except Exception:
        pass
    # Fallback: use stock_basic table to get all A-share codes
    if not universe_codes:
        try:
            sb = provider.read("stock_basic", DataRequest.build())
            if not sb.empty and "stock_code" in sb.columns:
                universe_codes = sb["stock_code"].tolist()
        except Exception:
            pass

    # Read the stock-level inputs once for the whole history.  The previous
    # implementation called ``stk_limit`` and ``stock_daily`` once per day,
    # which turned a five-year regime build into thousands of full cache scans.
    # Keeping the computation in memory also makes the regime snapshot and its
    # input fingerprint refer to one coherent data read.
    try:
        all_prices = provider.read("stock_daily", DataRequest.build(
            start=start, end=end,
            stock_codes=universe_codes if universe_codes else None,
            columns=("stock_code", "trade_date", "close", "amount_cny", "volume_shares"),
        ))
    except Exception:
        all_prices = pd.DataFrame()
    try:
        all_limits = provider.read("stk_limit", DataRequest.build(
            start=start, end=end,
            stock_codes=universe_codes if universe_codes else None,
            columns=("stock_code", "trade_date", "up_limit", "down_limit"),
        ))
    except Exception:
        all_limits = pd.DataFrame()

    if not all_prices.empty:
        all_prices = all_prices.copy()
        all_prices["trade_date"] = pd.to_datetime(all_prices["trade_date"], errors="coerce")
        all_prices = all_prices.dropna(subset=["stock_code", "trade_date"])
        all_prices = all_prices.sort_values(["stock_code", "trade_date"])
        grouped = all_prices.groupby("stock_code", sort=False)
        all_prices["ret_5d"] = grouped["close"].pct_change(5)
        all_prices["ret_20d"] = grouped["close"].pct_change(20)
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
    rank = {"Reject": 0, "DataBlocked": 0, "Watch": 1, "Promote": 2}
    threshold = {"watch": 1, "promote": 2, "admission_validated": 2}.get(str(minimum).lower(), 2)
    return rank.get(str(decision), 0) >= threshold


def activation_plan(snapshot: dict, decisions: pd.DataFrame, policy: dict | None = None,
                    health_status: str = "PASS", kill_switch: bool = False) -> pd.DataFrame:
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
        if kill_switch:
            hard_blocks.append("live_kill_switch")
        if health_status != "PASS":
            hard_blocks.append("market_data_incomplete")
        if status == "UNKNOWN":
            hard_blocks.append("regime_unknown_without_support")
        decision = row.get("admission_decision", row.get("decision"))
        if not _admission_satisfies(decision, policy.get("minimum_admission_status", "Promote")):
            hard_blocks.append("admission_not_validated")
        if not bool(strategy_rule.get("current_production_eligible", False)):
            hard_blocks.append("production_not_eligible")
        enabled = bool(rule.get("enabled", False)) and not hard_blocks
        # Recommendation is policy-derived; never encode a stale strategy
        # roster in the regime engine.
        if not bool(rule.get("enabled", False)) or float(rule.get("weight_multiplier", 0.0)) <= 0:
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
            "weight_multiplier": float(rule.get("weight_multiplier", 0.0)) if enabled else 0.0,
            "profile_id": rule.get("profile_id"), "hard_blocks": ";".join(hard_blocks),
            "reason_codes": "policy_enabled" if enabled else "default_disabled_or_blocked",
            "policy_version": policy.get("policy_version", "not_loaded"),
            "effective_from": snapshot.get("trade_date"),
        })
    return pd.DataFrame(rows)



def daily_regime_weights(
    provider,
    start: str,
    end: str,
    strategies: list[str],
    policy_path,
    health_status: str = "PASS",
    decisions: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Compute per-trade-date weight_multiplier per strategy from regime policy.

    Uses batch data loading for efficiency (single stock_daily + stk_limit read),
    then computes market_snapshot per date to get regime status.

    Returns DataFrame with columns:
      trade_date, strategy_id, weight_multiplier, regime_status, enabled
    """
    from .activation import load_activation_policy
    from short_alpha_admission.market_data.contracts import DataRequest
    from datetime import timedelta

    # Load activation policy
    policy = load_activation_policy(policy_path) if policy_path else {}
    if decisions is None:
        decisions = pd.DataFrame([
            {"strategy_id": sid, "admission_decision": "Reject"} for sid in strategies
        ])

    # Get CSI1000 universe
    universe_codes = []
    # Primary: use provider.universe() which reads from text snapshot files
    try:
        codes = provider.universe("csi1000", as_of=end or start)
        if codes:
            universe_codes = codes
    except Exception:
        pass
    # Fallback: use stock_basic table to get all A-share codes
    if not universe_codes:
        try:
            sb = provider.read("stock_basic", DataRequest.build())
            if not sb.empty and "stock_code" in sb.columns:
                universe_codes = sb["stock_code"].tolist()
        except Exception:
            pass

    # Load stock_daily + limit data in batch for the full period
    # 20-session returns need a trading-session buffer. Forty calendar days
    # safely covers ordinary holiday stretches without relying on a 10-day
    # calendar approximation.
    prior_start = (pd.Timestamp(start) - timedelta(days=40)).strftime("%Y-%m-%d") if start else start
    request = DataRequest.build(
        start=prior_start or start, end=end,
        stock_codes=universe_codes if universe_codes else None,
    )
    prices = provider.read("stock_daily", request)
    if prices.empty:
        return pd.DataFrame()

    limits = provider.read("stk_limit", request)
    if not limits.empty:
        prices = prices.merge(
            limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
            on=["stock_code", "trade_date"], how="left",
        )

    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    prices = prices.sort_values(["stock_code", "trade_date"])

    # Compute per-date regime and map to weight_multipliers
    # Use the full prices DataFrame (includes prior days for rolling calcs)
    rows = []
    trade_dates = sorted(prices["trade_date"].unique())
    # Filter to requested date range
    start_ts = pd.Timestamp(start) if start else trade_dates[0]
    end_ts = pd.Timestamp(end) if end else trade_dates[-1]
    trade_dates = [d for d in trade_dates if start_ts <= d <= end_ts]

    for date in trade_dates:
        date_str = str(date.date())
        # Get data up to this date for snapshot (needed for rolling calcs)
        snapshot = market_snapshot(prices, date_str)
        status = snapshot.get("status", "UNKNOWN")

        daily = activation_plan(snapshot, decisions, policy=policy, health_status=health_status)
        if daily.empty:
            continue
        daily["trade_date"] = pd.Timestamp(date_str)
        daily["regime_status"] = status
        rows.extend(daily.to_dict("records"))

    result = pd.DataFrame(rows)
    if not result.empty:
        result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result
