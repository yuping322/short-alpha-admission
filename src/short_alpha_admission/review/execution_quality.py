from __future__ import annotations

import pandas as pd

from short_alpha_admission.review.core import metrics
from short_alpha_admission.review.periods import add_period_label


def execution_board(
    executions: pd.DataFrame,
    daily: pd.DataFrame,
    periods,
    *,
    holdings: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if executions.empty:
        return pd.DataFrame()
    e = executions.copy()
    e["period_label"] = e["signal_date"].map(periods.label)
    rows = []
    for keys, group in e.groupby(["strategy_id", "strategy_version", "scenario_id", "period_label"], dropna=False):
        sid, version, scenario, period = keys
        d = daily[(daily["strategy_id"] == sid) & (daily["strategy_version"] == version)]
        if "scenario_id" in d:
            d = d[d["scenario_id"].eq(scenario)]
        d = add_period_label(d, periods) if not d.empty else d
        d = d[d["period_label"].eq(period)] if not d.empty else d
        reject = group.loc[~group["can_enter"], "reject_reason"].value_counts().to_dict()
        row = {
            "strategy_id": sid, "strategy_version": version, "scenario_id": scenario, "period_label": period,
            "signal_count": int(len(group)), "tradable_signal_rate": float(group["can_enter"].mean()),
            "fill_ratio": float(group["fill_ratio"].fillna(0).mean()),
            "requested_notional": float(group["requested_notional"].sum()),
            "filled_notional": float(group["filled_notional"].sum()),
            "max_capital_usage": float(d["capital_usage"].max()) if not d.empty else 0.0,
            "mean_open_gap": float(group["open_gap"].mean()),
            "mean_entry_price": float(group["entry_price"].mean()),
            "reject_reasons": ";".join(f"{k}={v}" for k, v in sorted(reject.items())),
        }
        if holdings is not None and not holdings.empty and "exit_status" in holdings.columns:
            h = holdings[
                (holdings.get("strategy_id") == sid)
                & (holdings.get("strategy_version") == version)
            ]
            if "scenario_id" in h.columns:
                h = h[h["scenario_id"].eq(scenario)]
            if not h.empty and "tranche_id" in h.columns:
                tranches = h.drop_duplicates(subset=["tranche_id"])
                untradable_mask = tranches["exit_status"].astype(str).str.endswith("pending_untradable")
                total_w = float(pd.to_numeric(tranches["weight"], errors="coerce").fillna(0.0).sum())
                untradable_w = float(pd.to_numeric(tranches.loc[untradable_mask, "weight"], errors="coerce").fillna(0.0).sum())
                row["pending_untradable_count"] = int(untradable_mask.sum())
                row["pending_untradable_weight_pct"] = untradable_w / total_w if total_w > 0.0 else 0.0
            else:
                row["pending_untradable_count"] = 0
                row["pending_untradable_weight_pct"] = 0.0
        if not d.empty:
            row.update({f"pnl_{key}": value for key, value in metrics(d["net_return"]).items()})
        rows.append(row)
    return pd.DataFrame(rows)


def capacity_board(executions: pd.DataFrame, daily: pd.DataFrame, periods) -> pd.DataFrame:
    if executions.empty:
        return pd.DataFrame()
    rows = []
    group_cols = ["strategy_id"] + (["participation_rate"] if "participation_rate" in executions else [])
    for keys, group in executions.groupby(group_cols, dropna=False):
        if not isinstance(keys, tuple):
            keys = (keys,)
        row = dict(zip(group_cols, keys))
        filled_notional = float(group["filled_notional"].fillna(0).sum())
        requested_notional = (
            float(group["requested_notional"].fillna(0).sum())
            if "requested_notional" in group.columns
            else 0.0
        )
        weighted_fill = (
            filled_notional / requested_notional
            if requested_notional > 0
            else float(group["fill_ratio"].fillna(0).mean())
        )
        row.update({
            "strategy_count": 1,
            "signal_count": int(len(group)),
            "tradable_rate": float(group["can_enter"].mean()),
            "fill_ratio": weighted_fill,
            "filled_notional": filled_notional,
            "evidence_status": "ok" if len(group) > 0 else "insufficient_sample",
        })
        rows.append(row)
    return pd.DataFrame(rows)

def evaluate_capital_tier_execution(
    tier_results: dict[str, tuple[pd.DataFrame, pd.DataFrame]],
    *,
    gate_profile: str | object | None = None,
    min_fill_ratio: float | None = None,
    max_lot_too_small_rate: float | None = None,
    min_avg_capital_usage: float | None = None,
) -> pd.DataFrame:
    """Evaluate per-strategy execution penetration across capital tiers (e.g. 50w / 100w / 10M).

    Parameters
    ----------
    tier_results : dict[str, tuple[executions_df, daily_df]]
        Mapping from capital tier label (e.g. ``"50w"``, ``"100w"``, ``"10M"``)
        to ``(executions, daily)`` DataFrames produced by ``apply_execution`` /
        ``daily_pnl``.
    """
    if gate_profile is not None:
        from short_alpha_admission.review.gate_profiles import load_gate_profile

        prof = load_gate_profile(gate_profile)
        min_fill_ratio = prof.min_fill_ratio if min_fill_ratio is None else float(min_fill_ratio)
        max_lot_too_small_rate = (
            prof.max_lot_too_small_rate if max_lot_too_small_rate is None else float(max_lot_too_small_rate)
        )
        min_avg_capital_usage = (
            prof.min_avg_capital_usage if min_avg_capital_usage is None else float(min_avg_capital_usage)
        )
    else:
        min_fill_ratio = 0.50 if min_fill_ratio is None else float(min_fill_ratio)
        max_lot_too_small_rate = 0.30 if max_lot_too_small_rate is None else float(max_lot_too_small_rate)
        min_avg_capital_usage = 0.25 if min_avg_capital_usage is None else float(min_avg_capital_usage)

    cols = [
        "strategy_id",
        "capital_tier",
        "signal_count",
        "fill_ratio",
        "weighted_fill_ratio",
        "lot_too_small_rate",
        "avg_capital_usage",
        "max_capital_usage",
        "tier_passed",
        "fail_reasons",
    ]
    rows: list[dict[str, object]] = []
    for tier_label, pair in tier_results.items():
        executions, daily = pair
        if executions is None or executions.empty or "strategy_id" not in executions.columns:
            continue
        for sid, grp in executions.groupby("strategy_id", dropna=False):
            n_sig = int(len(grp))
            fill_r = float(pd.to_numeric(grp.get("fill_ratio"), errors="coerce").fillna(0.0).mean())
            req_n = float(pd.to_numeric(grp.get("requested_notional"), errors="coerce").fillna(0.0).sum())
            fill_n = float(pd.to_numeric(grp.get("filled_notional"), errors="coerce").fillna(0.0).sum())
            w_fill = fill_n / req_n if req_n > 0.0 else fill_r
            rej_col = grp.get("reject_reason", pd.Series("", index=grp.index)).astype(str)
            lot_rate = float(rej_col.eq("LOT_TOO_SMALL").mean()) if n_sig > 0 else 0.0

            avg_cu = 0.0
            max_cu = 0.0
            if daily is not None and not daily.empty and "strategy_id" in daily.columns:
                d = daily[daily["strategy_id"].eq(sid)]
                if not d.empty and "capital_usage" in d.columns:
                    cu = pd.to_numeric(d["capital_usage"], errors="coerce").fillna(0.0)
                    avg_cu = float(cu.mean())
                    max_cu = float(cu.max())

            reasons: list[str] = []
            if w_fill < float(min_fill_ratio):
                reasons.append("fill_ratio_below_floor")
            if lot_rate > float(max_lot_too_small_rate):
                reasons.append("lot_too_small_rate_exceeded")
            if avg_cu < float(min_avg_capital_usage):
                reasons.append("capital_usage_below_floor")

            rows.append(
                {
                    "strategy_id": str(sid),
                    "capital_tier": str(tier_label),
                    "signal_count": n_sig,
                    "fill_ratio": fill_r,
                    "weighted_fill_ratio": w_fill,
                    "lot_too_small_rate": lot_rate,
                    "avg_capital_usage": avg_cu,
                    "max_capital_usage": max_cu,
                    "tier_passed": len(reasons) == 0,
                    "fail_reasons": ";".join(reasons) if reasons else "ok",
                }
            )
    return pd.DataFrame(rows, columns=cols)


def summarize_capital_tier_gate(
    tier_board: pd.DataFrame,
    *,
    required_tiers: tuple[str, ...] | None = None,
) -> pd.DataFrame:
    """Aggregate capital-tier penetration results into a decision-gate board."""
    cols = [
        "strategy_id",
        "tiers_evaluated",
        "failed_tiers",
        "min_weighted_fill_ratio",
        "max_lot_too_small_rate",
        "min_avg_capital_usage",
        "capital_tier_passed",
        "reason",
    ]
    if tier_board is None or tier_board.empty or "strategy_id" not in tier_board.columns:
        return pd.DataFrame(columns=cols)
    df = tier_board.copy()
    if required_tiers:
        req = {str(t) for t in required_tiers}
        df = df[df["capital_tier"].astype(str).isin(req)]
    rows: list[dict[str, object]] = []
    for sid, grp in df.groupby("strategy_id", dropna=False):
        failed = grp.loc[~grp["tier_passed"].astype(bool), "capital_tier"].astype(str).tolist()
        reasons = [
            f"{t}:{r}"
            for t, r, ok in zip(grp["capital_tier"], grp["fail_reasons"], grp["tier_passed"])
            if not bool(ok)
        ]
        rows.append(
            {
                "strategy_id": str(sid),
                "tiers_evaluated": int(len(grp)),
                "failed_tiers": ";".join(failed),
                "min_weighted_fill_ratio": float(pd.to_numeric(grp["weighted_fill_ratio"], errors="coerce").min()),
                "max_lot_too_small_rate": float(pd.to_numeric(grp["lot_too_small_rate"], errors="coerce").max()),
                "min_avg_capital_usage": float(pd.to_numeric(grp["avg_capital_usage"], errors="coerce").min()),
                "capital_tier_passed": len(failed) == 0,
                "reason": ";".join(reasons) if reasons else "ok",
            }
        )
    return pd.DataFrame(rows, columns=cols)
