from __future__ import annotations

import math
from pathlib import Path

import pandas as pd

from short_alpha_admission.review.gate_profiles import EvaluationGateProfile, load_gate_profile
from short_alpha_admission.review.ledger import record_evaluation_trials

from short_alpha_admission.review.trial_census import deflated_sharpe_ratio


def _rows(frame: pd.DataFrame | None, strategy_id: str) -> pd.DataFrame:
    if frame is None or frame.empty or "strategy_id" not in frame:
        return pd.DataFrame()
    return frame[frame["strategy_id"].eq(strategy_id)]


def _finite_float(frame: pd.DataFrame, col: str, default: float) -> float:
    if frame.empty or col not in frame.columns:
        return default
    val = pd.to_numeric(frame[col].iloc[0], errors="coerce")
    return float(val) if pd.notna(val) and math.isfinite(float(val)) else default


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
    causality_board: pd.DataFrame | None = None,
    pure_alpha_board: pd.DataFrame | None = None,
    stress_period_board: pd.DataFrame | None = None,
    health_board: pd.DataFrame | None = None,
    pbo_fdr_board: pd.DataFrame | None = None,
    robustness_board: pd.DataFrame | None = None,
    paper_deviation_board: pd.DataFrame | None = None,
    capital_tier_board: pd.DataFrame | None = None,
    execution_summary: pd.DataFrame | None = None,
    strict_gates: bool = False,
    gate_profile: str | EvaluationGateProfile | None = None,
    trial_ledger_path: str | Path | None = None,
    experiment_family: str = "default",
    max_annual_turnover: float | None = None,
    max_concentration: float | None = None,
    max_untradable_weight_pct: float | None = None,
    min_stress_2x_retention: float | None = None,
    min_stress_open_retention: float | None = None,
) -> pd.DataFrame:
    """Create a fail-closed admission view from already-generated evidence.

    This function intentionally never recomputes prices or edits allocation /
    production eligibility. Missing evidence is a Watch, not an implicit pass.
    """
    resolved_profile = load_gate_profile(gate_profile) if gate_profile is not None else None
    max_annual_turnover = (
        float(max_annual_turnover)
        if max_annual_turnover is not None
        else (resolved_profile.max_annual_turnover if resolved_profile is not None else 24.0)
    )
    max_concentration = (
        float(max_concentration)
        if max_concentration is not None
        else (resolved_profile.max_concentration if resolved_profile is not None else 0.60)
    )
    max_untradable_weight_pct = (
        float(max_untradable_weight_pct)
        if max_untradable_weight_pct is not None
        else (resolved_profile.max_untradable_weight_pct if resolved_profile is not None else 0.02)
    )
    min_stress_2x_retention = (
        float(min_stress_2x_retention)
        if min_stress_2x_retention is not None
        else (resolved_profile.min_stress_2x_retention if resolved_profile is not None else 0.50)
    )
    min_stress_open_retention = (
        float(min_stress_open_retention)
        if min_stress_open_retention is not None
        else (resolved_profile.min_stress_open_retention if resolved_profile is not None else 0.65)
    )

    ledger_chain_valid: bool | None = None
    ledger_family_count: int | None = None
    if trial_ledger_path is not None:
        ledger_chain_valid, fam_counts = record_evaluation_trials(
            trial_ledger_path,
            experiment_family=experiment_family,
            period_board=period_board,
        )
        ledger_family_count = int(fam_counts.get(experiment_family, 0))

    rows = []
    ids = set(strategy_board.get("strategy_id", pd.Series(dtype=object))) | set(
        engineering.get("strategy_id", pd.Series(dtype=object))
    )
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

        # Causality & 0-seed determinism gate (hard DataBlocked on leak)
        causal_rows = _rows(causality_board, sid)
        if not causal_rows.empty:
            c_status = str(causal_rows["status"].iloc[0])
            if c_status != "PASS":
                c_reason = str(causal_rows.get("reason", pd.Series(["causality_failed"])).iloc[0])
                reasons.append(c_reason)
                decision = "DataBlocked"

        # DSR multiple-testing gate with actual skew, kurtosis, and Newey-West n_eff
        if trial_status not in {"populated", "complete"}:
            reasons.append("trial_census_incomplete")
            decision = "Watch" if decision == "Promote" else decision
        elif "tested_variants" in eng and not eng.empty:
            raw_trials = pd.to_numeric(eng["tested_variants"].iloc[0], errors="coerce")
            if pd.notna(raw_trials) and math.isfinite(float(raw_trials)) and int(raw_trials) > 1 and _period_metrics_ready(lockbox):
                n_trials = int(raw_trials)
                n_obs_raw = int(lockbox["n_days"].iloc[0])
                n_eff = int(round(_finite_float(lockbox, "n_eff", float(n_obs_raw))))
                skew_val = _finite_float(lockbox, "skew", 0.0)
                kurt_val = _finite_float(lockbox, "kurtosis", 3.0)
                dsr = deflated_sharpe_ratio(
                    float(lockbox["sharpe"].iloc[0]),
                    max(n_eff, 2),
                    n_trials,
                    skew=skew_val,
                    kurtosis=kurt_val,
                )
                if not math.isfinite(dsr) or dsr < 0.95:
                    reasons.append("dsr_multiple_testing_failed")
                    decision = "Watch" if decision == "Promote" else decision

        # Strict excess return, profit concentration, and turnover gates
        if strict_gates and not validation.empty and not lockbox.empty:
            if "full_excess_total" in validation.columns and "full_excess_total" in lockbox.columns:
                has_bm_val = bool(validation["has_benchmark_excess"].iloc[0]) if "has_benchmark_excess" in validation.columns else True
                has_bm_lkb = bool(lockbox["has_benchmark_excess"].iloc[0]) if "has_benchmark_excess" in lockbox.columns else True
                if has_bm_val and has_bm_lkb:
                    val_ex = _finite_float(validation, "full_excess_total", float("nan"))
                    lkb_ex = _finite_float(lockbox, "full_excess_total", float("nan"))
                    if (math.isfinite(val_ex) and val_ex <= 0.0) or (math.isfinite(lkb_ex) and lkb_ex <= 0.0):
                        reasons.append("benchmark_excess_non_positive")
                        decision = "Watch" if decision == "Promote" else decision
            if "total_turnover" in lockbox.columns and "n_days" in lockbox.columns:
                lkb_days = _finite_float(lockbox, "n_days", 0.0)
                lkb_to = _finite_float(lockbox, "total_turnover", 0.0)
                if lkb_days > 0:
                    ann_to = lkb_to * (252.0 / lkb_days)
                    if ann_to > max_annual_turnover:
                        reasons.append("turnover_cap_failed")
                        decision = "Watch" if decision == "Promote" else decision
            if not board_rows.empty:
                ex_best_yr = _finite_float(board_rows, "ex_best_year_return", float("nan"))
                top5_day = _finite_float(board_rows, "top_5_day_contribution", float("nan"))
                top10_name = _finite_float(board_rows, "top_10_name_contribution", float("nan"))
                if (
                    (math.isfinite(ex_best_yr) and ex_best_yr <= 0.0)
                    or (math.isfinite(top5_day) and top5_day > max_concentration)
                    or (math.isfinite(top10_name) and top10_name > max_concentration)
                ):
                    reasons.append("profit_concentration_failed")
                    decision = "Watch" if decision == "Promote" else decision

        # Pure-alpha 5-factor Newey-West gate
        pa_rows = _rows(pure_alpha_board, sid)
        if not pa_rows.empty:
            fa_status = str(pa_rows.get("factor_alpha_status", pd.Series(["UNAVAILABLE"])).iloc[0])
            fa_passed = bool(pa_rows.get("factor_alpha_passed", pd.Series([False])).iloc[0])
            if fa_status == "READY" and not fa_passed:
                reasons.append("pure_alpha_5factor_failed")
                decision = "Watch" if decision == "Promote" else decision

        # Stress scenario gates (2x cost & next_open execution lag)
        stress_rows = _rows(stress_period_board, sid)
        if not stress_rows.empty and not lockbox.empty and _period_metrics_ready(lockbox):
            base_mean = float(lockbox["mean"].iloc[0])
            stress_lkb = stress_rows[stress_rows["period_label"].eq("lockbox")] if "period_label" in stress_rows.columns else stress_rows
            if "scenario_id" in stress_lkb.columns and base_mean > 0.0:
                s2x = stress_lkb[stress_lkb["scenario_id"].astype(str).str.contains("2x_cost", case=False, na=False)]
                if not s2x.empty:
                    m2x = _finite_float(s2x, "mean", float("nan"))
                    if not math.isfinite(m2x) or m2x <= 0.0 or (m2x / base_mean) < min_stress_2x_retention:
                        reasons.append("stress_2x_cost_failed")
                        decision = "Watch" if decision == "Promote" else decision
                s_open = stress_lkb[stress_lkb["scenario_id"].astype(str).str.contains("next_open", case=False, na=False)]
                if not s_open.empty:
                    m_open = _finite_float(s_open, "mean", float("nan"))
                    if not math.isfinite(m_open) or m_open <= 0.0 or (m_open / base_mean) < min_stress_open_retention:
                        reasons.append("stress_next_open_lag_failed")
                        decision = "Watch" if decision == "Promote" else decision

        # Yearly stability check from health_check_board
        h_rows = _rows(health_board, sid)
        if not h_rows.empty and "segment_type" in h_rows.columns:
            yr_rows = h_rows[h_rows["segment_type"].eq("year")]
            if len(yr_rows) >= 3 and "total_return" in yr_rows.columns:
                pos_share = float((pd.to_numeric(yr_rows["total_return"], errors="coerce") > 0.0).mean())
                if pos_share < (2.0 / 3.0):
                    reasons.append("yearly_stability_failed")
                    decision = "Watch" if decision == "Promote" else decision

        # PBO & FDR multiple-testing gates
        pf_rows = _rows(pbo_fdr_board, sid)
        if not pf_rows.empty:
            pbo_val = _finite_float(pf_rows, "pbo", float("nan"))
            if math.isfinite(pbo_val) and pbo_val >= 0.50:
                reasons.append("pbo_overfitting_failed")
                decision = "Watch" if decision == "Promote" else decision
            fdr_q = _finite_float(pf_rows, "fdr_q", float("nan"))
            if math.isfinite(fdr_q) and fdr_q >= 0.10:
                reasons.append("fdr_multiple_testing_failed")
                decision = "Watch" if decision == "Promote" else decision

        # Placebo & Bootstrap robustness gate
        rob_rows = _rows(robustness_board, sid)
        if not rob_rows.empty:
            placebo_p = _finite_float(rob_rows, "placebo_p", float("nan"))
            if math.isfinite(placebo_p) and placebo_p >= 0.05:
                reasons.append("placebo_test_failed")
                decision = "Watch" if decision == "Promote" else decision

        # Pending untradable / delisted dead-weight alarm
        ex_rows = _rows(execution_summary, sid)
        if not ex_rows.empty and "pending_untradable_weight_pct" in ex_rows.columns:
            max_untradable = float(pd.to_numeric(ex_rows["pending_untradable_weight_pct"], errors="coerce").fillna(0.0).max())
            if max_untradable > max_untradable_weight_pct:
                reasons.append("pending_untradable_exposure_high")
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

        # Overlap is a separate correctness gate.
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

        # Paper vs backtest drift gate
        dev_rows = _rows(paper_deviation_board, sid)
        if not dev_rows.empty and "paper_drift_passed" in dev_rows.columns:
            if not bool(dev_rows["paper_drift_passed"].iloc[0]):
                reasons.append("paper_drift_exceeded")
                decision = "Watch" if decision == "Promote" else decision

        # Multi-capital-tier execution penetration gate (50w/100w/10M)
        cap_tier_rows = _rows(capital_tier_board, sid)
        if not cap_tier_rows.empty and "capital_tier_passed" in cap_tier_rows.columns:
            if not bool(cap_tier_rows["capital_tier_passed"].iloc[0]):
                reasons.append("capital_tier_execution_failed")
                decision = "Watch" if decision == "Promote" else decision

        if ledger_chain_valid is False:
            reasons.append("trial_ledger_tampered")
            decision = "DataBlocked"

        violations = _rows(risk_violations, sid)
        if not violations.empty:
            reasons.append("risk_budget_violation")
            decision = "DataBlocked"
        entry = {
            "strategy_id": sid,
            "strategy_version": row.get("strategy_version"),
            "engineering_status": eng_status,
            "data_status": data_status,
            "trial_census_status": trial_status,
            "admission_decision": decision,
            "decision_reason": ";".join(dict.fromkeys(reasons)),
        }
        if resolved_profile is not None:
            entry["gate_profile"] = resolved_profile.profile_id
        if ledger_family_count is not None:
            entry["ledger_trial_count"] = ledger_family_count
            entry["ledger_chain_valid"] = bool(ledger_chain_valid)
        rows.append(entry)
    return pd.DataFrame(rows)
