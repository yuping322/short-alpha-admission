from __future__ import annotations

import math

import pandas as pd

from short_alpha_admission.review.trial_census import deflated_sharpe_ratio


def _rows(frame: pd.DataFrame | None, strategy_id: str) -> pd.DataFrame:
    if frame is None or frame.empty or "strategy_id" not in frame:
        return pd.DataFrame()
    return frame[frame["strategy_id"].eq(strategy_id)]


def _period_metrics_ready(frame: pd.DataFrame) -> bool:
    """Return whether one period has enough finite evidence for admission."""
    required = {"n_days", "mean", "sharpe", "max_drawdown"}
    if frame.empty or not required.issubset(frame.columns):
        return False
    values = pd.to_numeric(frame.iloc[0][list(required)], errors="coerce")
    if not (
        values.notna().all()
        and values.map(lambda value: math.isfinite(float(value))).all()
        and float(values["n_days"]) >= 60
    ):
        return False
    row0 = frame.iloc[0]
    if "active_days" in frame.columns:
        active_days = pd.to_numeric(row0["active_days"], errors="coerce")
        if pd.notna(active_days) and float(active_days) < 20:
            return False
    elif "active_day_rate" in frame.columns:
        active_rate = pd.to_numeric(row0["active_day_rate"], errors="coerce")
        if pd.notna(active_rate) and float(values["n_days"]) * float(active_rate) < 20:
            return False
    return True


def decision_table(
    strategy_board: pd.DataFrame,
    period_board: pd.DataFrame,
    engineering: pd.DataFrame,
    primary_scenario: str | None = None,
    *,
    combo_marginal: pd.DataFrame | None = None,
    capacity: pd.DataFrame | None = None,
    style_attribution: pd.DataFrame | None = None,
    forward_evidence: pd.DataFrame | None = None,
    risk_violations: pd.DataFrame | None = None,
    overlap_risk: pd.DataFrame | None = None,
    defer_return_gate: bool = False,
) -> pd.DataFrame:
    """Create a fail-closed admission view from already-generated evidence.

    This function intentionally never recomputes prices or edits allocation /
    production eligibility. Missing evidence is a Watch, not an implicit pass.
    """
    rows = []
    ids = set(strategy_board.get("strategy_id", pd.Series(dtype=object))) | set(engineering.get("strategy_id", pd.Series(dtype=object)))
    for sid in sorted(ids):
        board_rows = _rows(strategy_board, sid)
        row = board_rows.iloc[0] if not board_rows.empty else pd.Series({"strategy_id": sid, "strategy_version": None})
        eng = _rows(engineering, sid)
        eng_status = str(eng["engineering_status"].iloc[0]) if not eng.empty else "UNKNOWN"
        data_status = str(eng["data_status"].iloc[0]) if "data_status" in eng and not eng.empty else "PASS"
        data_issues = str(eng["data_issues"].iloc[0]) if "data_issues" in eng and not eng.empty else ""
        trial_status = str(eng["trial_census_status"].iloc[0]) if "trial_census_status" in eng and not eng.empty else "missing"
        periods = _rows(period_board, sid)
        if primary_scenario and "scenario_id" in periods:
            periods = periods[periods["scenario_id"].eq(primary_scenario)]
        lockbox = periods[periods["period_label"].eq("lockbox")] if not periods.empty else pd.DataFrame()
        validation = periods[periods["period_label"].eq("validation")] if not periods.empty else pd.DataFrame()
        reasons: list[str] = []
        if eng_status in {"FAILED", "DATA_BLOCKED", "RISK_BLOCKED"} or data_status == "BLOCK":
            decision = "DataBlocked"
            reasons.append("engineering_failed" if eng_status in {"FAILED", "DATA_BLOCKED", "RISK_BLOCKED"} else "data_blocked")
            if data_issues:
                reasons.append(data_issues)
        elif validation.empty or lockbox.empty:
            decision = "Watch"
            reasons.append("validation_or_lockbox_missing")
        elif not _period_metrics_ready(validation) or not _period_metrics_ready(lockbox):
            decision = "Watch"
            reasons.append("validation_or_lockbox_insufficient_sample")
        elif float(validation["mean"].iloc[0]) <= 0 or float(lockbox["mean"].iloc[0]) <= 0:
            decision = "Watch" if defer_return_gate else "Reject"
            reasons.append("historical_return_gate_deferred" if defer_return_gate else "validation_or_lockbox_mean_non_positive")
        elif float(lockbox["sharpe"].iloc[0]) <= 0.6 or float(lockbox["max_drawdown"].iloc[0]) <= -0.20:
            decision = "Watch"
            reasons.append("lockbox_risk_gate_failed")
        else:
            decision = "Promote"
            reasons.append("historical_gates_passed")

        if trial_status not in {"populated", "complete"}:
            reasons.append("trial_census_incomplete")
            decision = "Watch" if decision == "Promote" else decision
        elif "tested_variants" in eng and not eng.empty:
            raw_trials = pd.to_numeric(eng["tested_variants"].iloc[0], errors="coerce")
            if pd.notna(raw_trials) and math.isfinite(float(raw_trials)) and int(raw_trials) > 1 and _period_metrics_ready(lockbox):
                n_trials = int(raw_trials)
                dsr = deflated_sharpe_ratio(
                    float(lockbox["sharpe"].iloc[0]),
                    int(lockbox["n_days"].iloc[0]),
                    n_trials,
                )
                if not math.isfinite(dsr) or dsr < 0.95:
                    reasons.append("dsr_multiple_testing_failed")
                    decision = "Watch" if decision == "Promote" else decision

        combo = combo_marginal if combo_marginal is not None else pd.DataFrame()
        combo_rows = combo[combo.get("candidate_strategy_id", pd.Series(dtype=object)).eq(sid)] if not combo.empty else pd.DataFrame()
        if combo_rows.empty:
            reasons.append("combo_marginal_missing")
            decision = "Watch" if decision == "Promote" else decision
        else:
            passing_combo = combo_rows[
                combo_rows.get("delta_total_return_vs_base", pd.Series(index=combo_rows.index, dtype=float)).gt(0)
                & combo_rows.get("delta_sharpe_vs_base", pd.Series(index=combo_rows.index, dtype=float)).ge(0.05)
                & combo_rows.get("delta_max_drawdown", pd.Series(index=combo_rows.index, dtype=float)).ge(-0.02)
            ]
            if combo_rows.get("evidence_status", pd.Series(dtype=object)).eq("not_applicable_observation_only").any():
                reasons.append("combo_marginal_observation_only")
                decision = "Watch" if decision == "Promote" else decision
            elif passing_combo.empty:
                reasons.append("combo_marginal_gate_failed")
                decision = "Watch" if decision == "Promote" else decision

        # Overlap is a separate correctness gate.  A marginal table without
        # the pairwise risk board cannot support a same-source/two-choice
        # decision, even when standalone PnL looks attractive.
        overlap = overlap_risk if overlap_risk is not None else pd.DataFrame()
        if overlap.empty or not {"left_strategy_id", "right_strategy_id"}.issubset(overlap.columns):
            reasons.append("overlap_missing")
            decision = "Watch" if decision == "Promote" else decision
        else:
            overlap_rows = overlap[
                overlap["left_strategy_id"].eq(sid) | overlap["right_strategy_id"].eq(sid)
            ]
            if overlap_rows.empty:
                reasons.append("overlap_missing")
                decision = "Watch" if decision == "Promote" else decision
            elif "evidence_status" in overlap_rows and overlap_rows["evidence_status"].eq("insufficient_sample").all():
                reasons.append("overlap_evidence_insufficient")
                decision = "Watch" if decision == "Promote" else decision
            else:
                non_self = overlap_rows[
                    overlap_rows["right_strategy_id"].ne(overlap_rows["left_strategy_id"])
                ]
                if "same_experiment_family" in non_self.columns and "family_variant_corr" in non_self.columns:
                    high_same_family = non_self[
                        non_self["same_experiment_family"].fillna(False).astype(bool)
                        & pd.to_numeric(non_self["family_variant_corr"], errors="coerce").ge(0.90)
                    ]
                    if not high_same_family.empty:
                        reasons.append("same_family_overlap_high")
                        decision = "Watch" if decision == "Promote" else decision
                high_cross_corr = (
                    pd.to_numeric(non_self["pnl_corr"], errors="coerce").ge(0.75)
                    if "pnl_corr" in non_self.columns
                    else pd.Series(False, index=non_self.index)
                )
                high_crash = (
                    pd.to_numeric(non_self["same_crash_jaccard"], errors="coerce").ge(0.50)
                    if "same_crash_jaccard" in non_self.columns
                    else pd.Series(False, index=non_self.index)
                )
                if not non_self[high_cross_corr | high_crash].empty:
                    reasons.append("cross_strategy_overlap_high")
                    decision = "Watch" if decision == "Promote" else decision

        capacity_rows = _rows(capacity, sid)
        if capacity_rows.empty or "fill_ratio" not in capacity_rows:
            reasons.append("capacity_missing")
            decision = "Watch" if decision == "Promote" else decision
        elif float(capacity_rows["fill_ratio"].min()) < 0.30:
            reasons.append("capacity_fill_ratio_failed")
            decision = "Watch" if decision == "Promote" else decision

        style_rows = _rows(style_attribution, sid)
        if style_rows.empty:
            reasons.append("style_attribution_missing")
            decision = "Watch" if decision == "Promote" else decision
        elif style_rows.get("exposure_status", pd.Series(dtype=object)).eq("NOT_APPLICABLE_OBSERVATION_ONLY").any():
            reasons.append("style_attribution_observation_only")
            decision = "Watch" if decision == "Promote" else decision
        elif style_rows.get("exposure_status", pd.Series(dtype=object)).eq("UNAVAILABLE").any():
            reasons.append("style_attribution_missing")
            decision = "Watch" if decision == "Promote" else decision

        forward_rows = _rows(forward_evidence, sid)
        if forward_rows.empty or "complete_sessions" not in forward_rows:
            reasons.append("forward_evidence_missing")
            decision = "Watch" if decision == "Promote" else decision
        elif int(forward_rows["complete_sessions"].max()) < 60:
            reasons.append("forward_sessions_lt_60")
            decision = "Watch" if decision == "Promote" else decision

        violations = _rows(risk_violations, sid)
        if not violations.empty:
            reasons.append("risk_budget_violation")
            decision = "DataBlocked"
        rows.append({"strategy_id": sid, "strategy_version": row.get("strategy_version"),
                     "engineering_status": eng_status, "data_status": data_status,
                     "trial_census_status": trial_status, "admission_decision": decision,
                     "decision_reason": ";".join(dict.fromkeys(reasons))})
    return pd.DataFrame(rows)
