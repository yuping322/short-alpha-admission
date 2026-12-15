from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission.review.core import metrics
from short_alpha_admission.paper.evidence import is_qualifying_forward_session


def gate_board(
    strategy_daily: pd.DataFrame,
    gate_signals: pd.DataFrame | None = None,
    periods: list[dict] | None = None,
) -> pd.DataFrame:
    """Build gate review board.

    For each gate evaluated, compute on/off return, hit rate, FP/FN.
    When no gate_signals are available (first release), output skeleton.

    Parameters
    ----------
    strategy_daily : pd.DataFrame
        Daily PnL with columns (strategy_id, trade_date, net_return, ...).
    gate_signals : pd.DataFrame | None
        Gate on/off signals with columns (gate_id, gate_version, target_strategy_id,
        trade_date, gate_on, gate_strength). If None, output skeleton.
    periods : list[dict] | None
        Period definitions with label, start, end.
    """
    if gate_signals is None or gate_signals.empty:
        skeleton = _skeleton_board(strategy_daily, periods)
        return skeleton

    gate_signals = gate_signals.copy()
    gate_signals["trade_date"] = pd.to_datetime(gate_signals["trade_date"])
    strategy_daily = strategy_daily.copy()
    strategy_daily["trade_date"] = pd.to_datetime(strategy_daily["trade_date"])

    rows: list[dict] = []
    period_defs = _normalize_periods(periods)

    for (gate_id, gate_version, target_sid), gate_group in gate_signals.groupby(
        ["gate_id", "gate_version", "target_strategy_id"]
    ):
        strategy_returns = strategy_daily[
            strategy_daily["strategy_id"].eq(target_sid)
        ].set_index("trade_date")["net_return"]

        for period in period_defs:
            period_mask = (gate_group["trade_date"] >= period["start"]) & (
                gate_group["trade_date"] <= period["end"]
            )
            p_gate = gate_group[period_mask].copy()
            if p_gate.empty:
                continue

            p_ret = strategy_returns.loc[
                strategy_returns.index.isin(p_gate["trade_date"])
            ].reindex(p_gate["trade_date"])

            on_mask = p_gate["gate_on"].astype(bool)
            off_mask = ~on_mask

            on_ret = p_ret[on_mask.values] if on_mask.any() else pd.Series(dtype=float)
            off_ret = p_ret[off_mask.values] if off_mask.any() else pd.Series(dtype=float)

            on_days = int(on_mask.sum())
            off_days = int(off_mask.sum())

            on_return = float(on_ret.mean() * 252) if len(on_ret) > 0 else np.nan
            off_return = float(off_ret.mean() * 252) if len(off_ret) > 0 else np.nan
            on_minus_off = (
                (on_return - off_return) if not (np.isnan(on_return) or np.isnan(off_return)) else np.nan
            )

            hit_rate = float(on_mask.mean()) if len(p_gate) > 0 else np.nan

            # FP: gate_on=1 but return <= 0 (wrong-side activation)
            # FN: gate_on=0 but return > 0 (missed opportunity)
            ret_values = p_ret.to_numpy(dtype=float)
            on_values = on_mask.to_numpy(dtype=bool)
            valid_ret = ~np.isnan(ret_values)
            valid_on_days = int((on_values & valid_ret).sum()) if len(ret_values) > 0 else 0
            valid_off_days = int((~on_values & valid_ret).sum()) if len(ret_values) > 0 else 0
            fp = int((on_values & valid_ret & (ret_values <= 0)).sum()) if len(ret_values) > 0 else 0
            fn = int((~on_values & valid_ret & (ret_values > 0)).sum()) if len(ret_values) > 0 else 0
            fpr = fp / valid_on_days if valid_on_days > 0 else np.nan
            fnr = fn / valid_off_days if valid_off_days > 0 else np.nan

            rows.append(
                {
                    "gate_id": gate_id,
                    "gate_version": gate_version,
                    "target_strategy_id": target_sid,
                    "period_label": period["label"],
                    "gate_on_days": on_days,
                    "gate_off_days": off_days,
                    "on_return": on_return,
                    "off_return": off_return,
                    "on_minus_off": on_minus_off,
                    "hit_rate": hit_rate,
                    "false_positive_rate": fpr,
                    "false_negative_rate": fnr,
                    "yearly_on_minus_off": on_minus_off,
                    "counterfactual_status": "observational_on_off",
                    "evidence_status": "ok" if min(valid_on_days, valid_off_days) >= 20 else "small_sample",
                }
            )

    if not rows:
        return _skeleton_board(strategy_daily, periods)
    return pd.DataFrame(rows)


def _skeleton_board(
    strategy_daily: pd.DataFrame,
    periods: list[dict] | None = None,
) -> pd.DataFrame:
    """Return skeleton gate review board when no gates are evaluated."""
    period_defs = _normalize_periods(periods) if periods else [
        {"label": "total", "start": strategy_daily["trade_date"].min(), "end": strategy_daily["trade_date"].max()}
    ] if not strategy_daily.empty else [{"label": "total", "start": None, "end": None}]

    sids = strategy_daily["strategy_id"].unique() if not strategy_daily.empty else ["not_evaluated"]
    rows = []
    for sid in sids:
        for period in period_defs:
            rows.append({
                "gate_id": "not_evaluated", "gate_version": "",
                "target_strategy_id": str(sid), "period_label": str(period.get("label", "unknown")),
                "gate_on_days": 0, "gate_off_days": 0,
                "on_return": None, "off_return": None, "on_minus_off": None,
                "hit_rate": None, "false_positive_rate": None, "false_negative_rate": None,
                "yearly_on_minus_off": None, "evidence_status": "not_applicable",
                "counterfactual_status": "not_evaluated",
            })
    return pd.DataFrame(rows)


def _normalize_periods(periods: list[dict] | None) -> list[dict]:
    if not periods:
        return [{"label": "total", "start": pd.Timestamp.min, "end": pd.Timestamp.max}]
    if hasattr(periods, "research"):
        periods = [
            {"label": name, "start": getattr(periods, name)[0], "end": getattr(periods, name)[1]}
            for name in ("research", "validation", "lockbox")
        ]
    out = []
    for p in periods:
        out.append({
            "label": str(p.get("label", "unknown")),
            "start": pd.to_datetime(p.get("start", pd.Timestamp.min)),
            "end": pd.to_datetime(p.get("end", pd.Timestamp.max)),
        })
    return out


def activation_gate_board(strategy_daily: pd.DataFrame, activation_daily: pd.DataFrame, periods=None) -> pd.DataFrame:
    """Audit the actual enable/weight plan by regime and OOS period.

    This is intentionally separate from ``gate_board`` because activation is a
    multiplier plan rather than a single research gate signal. It answers the
    minimum question: did the strategy do better on days the policy allowed it
    to run, and does that remain true outside the research period?
    """
    if strategy_daily.empty:
        return pd.DataFrame()
    if activation_daily.empty:
        # Activation evidence is not required for every research profile. Keep
        # an explicit not-applicable board instead of writing an ambiguous CSV.
        return _skeleton_board(strategy_daily, periods)
    daily = strategy_daily.copy()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"])
    plan = activation_daily.copy()
    plan["trade_date"] = pd.to_datetime(plan["trade_date"])
    columns = [c for c in ["trade_date", "strategy_id", "weight_multiplier", "regime_status", "enabled",
                           "gate_mode", "policy_version"] if c in plan]
    merged = daily.merge(plan[columns], on=["trade_date", "strategy_id"], how="inner")
    if merged.empty:
        return pd.DataFrame()
    merged["gate_on"] = pd.to_numeric(merged["weight_multiplier"], errors="coerce").fillna(0).gt(0) & merged["enabled"].fillna(False).astype(bool)
    if periods is None:
        merged["period_label"] = "total"
    else:
        merged["period_label"] = merged["trade_date"].map(periods.label) if hasattr(periods, "label") else "total"
    rows = []
    for (sid, regime, period), group in merged.groupby(["strategy_id", "regime_status", "period_label"], dropna=False):
        on = group.loc[group["gate_on"], "net_return"]
        off = group.loc[~group["gate_on"], "net_return"]
        # The standalone strategy PnL is the neutral counterfactual.  Applying
        # the recorded allocation multiplier to the exact same daily returns
        # gives the policy path, so this comparison is not confused with an
        # observational comparison of different market days.
        neutral = pd.to_numeric(group["net_return"], errors="coerce").fillna(0.0)
        multiplier = pd.to_numeric(group["weight_multiplier"], errors="coerce").fillna(0.0)
        policy = neutral * multiplier
        on_mean = float(on.mean() * 252) if not on.empty else None
        off_mean = float(off.mean() * 252) if not off.empty else None
        neutral_metrics = metrics(neutral)
        policy_metrics = metrics(policy)
        rows.append({
            "gate_id": "activation_policy",
            "target_strategy_id": sid,
            "regime_status": regime,
            "period_label": period,
            "gate_on_days": int(len(on)),
            "gate_off_days": int(len(off)),
            "on_return": on_mean,
            "off_return": off_mean,
            "on_minus_off": on_mean - off_mean if on_mean is not None and off_mean is not None else None,
            "mean_weight_multiplier": float(group["weight_multiplier"].mean()),
            "gate_on_rate": float(group["gate_on"].mean()),
            "neutral_ann_return": neutral_metrics["ann_return"],
            "policy_ann_return": policy_metrics["ann_return"],
            "policy_minus_neutral_ann": policy_metrics["ann_return"] - neutral_metrics["ann_return"],
            "neutral_total_return": neutral_metrics["total_return"],
            "policy_total_return": policy_metrics["total_return"],
            "neutral_max_drawdown": neutral_metrics["max_drawdown"],
            "policy_max_drawdown": policy_metrics["max_drawdown"],
            "gate_mode": str(group["gate_mode"].dropna().iloc[0]) if "gate_mode" in group and group["gate_mode"].notna().any() else "recorded_activation",
            "policy_version": str(group["policy_version"].dropna().iloc[0]) if "policy_version" in group and group["policy_version"].notna().any() else "",
            "counterfactual_status": "same_days_neutral_vs_policy",
            "evidence_status": "ok" if (len(group) >= 20 and (len(on) == 0 or len(off) == 0 or min(len(on), len(off)) >= 5)) else "small_sample",
        })
    return pd.DataFrame(rows)


def research_activation_plan(
    regime_history: pd.DataFrame,
    strategy_versions: dict[str, str],
    policy_path: Path | dict,
) -> pd.DataFrame:
    """Build a historical, research-only activation plan from regime history.

    This deliberately ignores admission and production eligibility. Those
    controls are evaluated by the paper observation policy, but would make
    every historical row disabled while the strategies are still under review. The output is a
    counterfactual policy path for gate audit only and is never fed back into
    the source strategy PnL.
    """
    if regime_history.empty:
        return pd.DataFrame()
    policy = (
        dict(policy_path)
        if isinstance(policy_path, dict)
        else yaml.safe_load(policy_path.read_text(encoding="utf-8")) if policy_path.exists() else {}
    )
    policy = policy or {}
    strategies = policy.get("strategies", {}) or {}
    evidence_class = str(policy.get("evidence_class", "research_counterfactual"))
    gate_mode = "forward_holdout_candidate" if evidence_class == "forward_holdout_candidate" else "research_counterfactual"
    regime = regime_history.copy()
    regime["trade_date"] = pd.to_datetime(regime["trade_date"], errors="coerce")
    regime = regime.dropna(subset=["trade_date"]).sort_values("trade_date")
    rows = []
    for date, status in regime[["trade_date", "status"]].itertuples(index=False):
        for sid, version in strategy_versions.items():
            strategy_rule = strategies.get(sid, {}) or {}
            rule = (strategy_rule.get("rules", {}) or {}).get(str(status), {}) or {}
            enabled = bool(rule.get("enabled", False))
            rows.append({
                "trade_date": date,
                "strategy_id": sid,
                "strategy_version": version,
                "weight_multiplier": float(rule.get("weight_multiplier", 0.0)) if enabled else 0.0,
                "regime_status": str(status),
                "enabled": enabled,
                "gate_mode": gate_mode,
                "policy_version": policy.get("policy_version", "unknown"),
            })
    return pd.DataFrame(rows)


def gate_evidence_status_board(
    activation_daily: pd.DataFrame,
    periods=None,
    *,
    policy_frozen_before: str | None = None,
    forward_paper_days: int | dict[str, int] = 0,
    min_lockbox_days: int = 20,
    min_forward_days: int = 60,
) -> pd.DataFrame:
    """Declare whether an activation policy has independent evidence.

    ``activation_gate_board`` measures the counterfactual performance of a
    policy.  This companion board answers the governance question that
    performance numbers cannot answer: was the policy frozen before the
    claimed holdout, and has there been forward paper evidence?  A research
    counterfactual is deliberately marked ``NOT_INDEPENDENT`` until both
    conditions are explicit.
    """
    columns = [
        "strategy_id", "policy_version", "gate_mode", "research_days",
        "validation_days", "lockbox_days", "forward_paper_days",
        "policy_frozen_before", "independent_holdout_status", "reason",
    ]
    if activation_daily is None or activation_daily.empty:
        return pd.DataFrame(columns=columns)
    plan = activation_daily.copy()
    plan["trade_date"] = pd.to_datetime(plan["trade_date"], errors="coerce")
    plan = plan.dropna(subset=["trade_date"])
    if periods is None:
        labels = pd.Series("total", index=plan.index)
    else:
        labels = plan["trade_date"].map(periods.label)
    plan["period_label"] = labels
    rows = []
    for sid, group in plan.groupby("strategy_id", dropna=False):
        strategy_forward_days = (
            int(forward_paper_days.get(str(sid), 0))
            if isinstance(forward_paper_days, dict)
            else int(forward_paper_days)
        )
        counts = group["period_label"].value_counts()
        version = str(group["policy_version"].dropna().iloc[0]) if "policy_version" in group and group["policy_version"].notna().any() else ""
        mode = str(group["gate_mode"].dropna().iloc[0]) if "gate_mode" in group and group["gate_mode"].notna().any() else "unknown"
        frozen = str(policy_frozen_before or "")
        frozen_date = pd.to_datetime(frozen, errors="coerce") if frozen else pd.NaT
        lockbox_dates = group.loc[group["period_label"].eq("lockbox"), "trade_date"]
        eval_start = lockbox_dates.min() if not lockbox_dates.empty else group["trade_date"].min()
        frozen_ok = pd.notna(frozen_date) and frozen_date < eval_start
        has_lockbox = int(counts.get("lockbox", 0)) >= int(min_lockbox_days)
        has_forward = strategy_forward_days >= int(min_forward_days)
        independent = frozen_ok and has_lockbox and has_forward and mode not in {"research_counterfactual", "unknown"}
        if mode == "research_counterfactual":
            reason = "research_counterfactual policy; no independent frozen holdout"
        elif not frozen_ok:
            reason = "policy_frozen_before is missing or not before evaluation data"
        elif not has_lockbox:
            reason = "lockbox period has no observations"
        elif not has_forward:
            reason = "forward paper has no recorded days"
        else:
            reason = "independent holdout and forward paper evidence declared"
        rows.append({
            "strategy_id": sid,
            "policy_version": version,
            "gate_mode": mode,
            "research_days": int(counts.get("research", 0)),
            "validation_days": int(counts.get("validation", 0)),
            "lockbox_days": int(counts.get("lockbox", 0)),
            "forward_paper_days": strategy_forward_days,
            "policy_frozen_before": frozen,
            "independent_holdout_status": "PASS" if independent else "NOT_INDEPENDENT",
            "reason": reason,
        })
    return pd.DataFrame(rows, columns=columns)


def forward_gate_board(paper_daily: pd.DataFrame, book_dir) -> pd.DataFrame:
    """Evaluate a frozen candidate policy against same-day forward paper PnL."""
    if paper_daily is None or paper_daily.empty or book_dir is None:
        return pd.DataFrame()
    sessions_dir = book_dir / "sessions"
    if not sessions_dir.exists():
        return pd.DataFrame()
    parts = []
    for session in sorted(sessions_dir.glob("trade_date=*")):
        if not is_qualifying_forward_session(session):
            continue
        plan_path = session / "activation_candidate_plan.csv"
        if plan_path.exists():
            parts.append(pd.read_csv(plan_path))
    if not parts:
        return pd.DataFrame()
    activation = pd.concat(parts, ignore_index=True)
    board = activation_gate_board(paper_daily, activation, periods=None)
    if not board.empty:
        board["period_label"] = "forward_paper"
        board["counterfactual_status"] = "same_days_neutral_vs_forward_policy"
    return board


def forward_gate_evidence_status_board(
    book_dir,
    *,
    policy_frozen_before: str | None,
    forward_paper_days: int | dict[str, int],
    min_forward_days: int = 60,
) -> pd.DataFrame:
    """Governance status for the frozen candidate policy's forward evidence.

    Historical research counterfactuals are intentionally never promoted by
    this function. Only activation plans persisted beside real forward
    sessions can enter this board, and they must be dated after the policy
    freeze and reach the configured observation threshold.
    """
    columns = [
        "strategy_id", "policy_version", "gate_mode", "forward_paper_days",
        "policy_frozen_before", "first_forward_plan_date", "last_forward_plan_date",
        "independent_holdout_status", "reason", "evidence_scope",
    ]
    if book_dir is None:
        return pd.DataFrame(columns=columns)
    sessions_dir = Path(book_dir) / "sessions"
    plans = []
    for session in sorted(sessions_dir.glob("trade_date=*") if sessions_dir.exists() else []):
        if not is_qualifying_forward_session(session):
            continue
        path = session / "activation_candidate_plan.csv"
        if path.exists():
            frame = pd.read_csv(path)
            if not frame.empty:
                plans.append(frame)
    if not plans:
        return pd.DataFrame(columns=columns)
    plan = pd.concat(plans, ignore_index=True)
    plan["trade_date"] = pd.to_datetime(plan.get("trade_date"), errors="coerce")
    plan = plan.dropna(subset=["trade_date"])
    rows = []
    frozen = pd.to_datetime(policy_frozen_before, errors="coerce") if policy_frozen_before else pd.NaT
    for sid, group in plan.groupby("strategy_id", dropna=False):
        strategy_forward_days = (
            int(forward_paper_days.get(str(sid), 0))
            if isinstance(forward_paper_days, dict)
            else int(forward_paper_days)
        )
        first_date = group["trade_date"].min()
        last_date = group["trade_date"].max()
        modes = set(group.get("gate_mode", pd.Series(dtype="object")).dropna().astype(str))
        versions = group.get("policy_version", pd.Series(dtype="object")).dropna().astype(str)
        frozen_ok = pd.notna(frozen) and first_date > frozen
        candidate_ok = modes == {"forward_holdout_candidate"}
        enough_days = strategy_forward_days >= int(min_forward_days)
        independent = bool(frozen_ok and candidate_ok and enough_days)
        if not frozen_ok:
            reason = "policy_frozen_before is missing or not before forward plans"
        elif not candidate_ok:
            reason = "forward plans are not marked forward_holdout_candidate"
        elif not enough_days:
            reason = f"forward paper has {strategy_forward_days} days; {min_forward_days} required"
        else:
            reason = "frozen policy has sufficient independent forward evidence"
        rows.append({
            "strategy_id": sid,
            "policy_version": ",".join(sorted(versions.unique())),
            "gate_mode": ",".join(sorted(modes)),
            "forward_paper_days": strategy_forward_days,
            "policy_frozen_before": str(policy_frozen_before or ""),
            "first_forward_plan_date": str(first_date.date()),
            "last_forward_plan_date": str(last_date.date()),
            "independent_holdout_status": "PASS" if independent else "NOT_INDEPENDENT",
            "reason": reason,
            "evidence_scope": "forward_holdout",
        })
    return pd.DataFrame(rows, columns=columns)
