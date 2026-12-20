from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from short_alpha_admission.data.health import scan_unadjusted_price_jumps, validate_required_columns
from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.paper.reconcile import paper_deviation_attribution, summarize_paper_deviation
from short_alpha_admission.review.causality import causality_audit_board, check_causal_truncation, check_determinism
from short_alpha_admission.review.core import metrics, newey_west_effective_sample_size
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.review.execution_quality import execution_board
from short_alpha_admission.review.fdr import adjust_pvalues_fdr, fdr_board
from short_alpha_admission.review.health import health_check_board
from short_alpha_admission.review.ledger import TrialLedger
from short_alpha_admission.review.longitudinal import classify_alpha_decay
from short_alpha_admission.review.pbo import compute_pbo
from short_alpha_admission.review.pure_alpha import factor_alpha, pure_alpha_board
from short_alpha_admission.review.robustness import (
    block_bootstrap_metrics,
    placebo_permutation_test,
    reweight_signals_sqrt_cap,
)
from short_alpha_admission.review.trial_census import trial_census


def _base_passing_inputs(sid: str = "strat_a") -> dict[str, pd.DataFrame]:
    strategy_board = pd.DataFrame(
        [
            {
                "strategy_id": sid,
                "strategy_version": "1.0",
                "ex_best_year_return": 0.12,
                "top_5_day_contribution": 0.25,
                "top_10_name_contribution": 0.30,
            }
        ]
    )
    period_board = pd.DataFrame(
        [
            {
                "strategy_id": sid,
                "scenario_id": "primary",
                "period_label": "validation",
                "n_days": 120,
                "n_eff": 120.0,
                "active_days": 100,
                "mean": 0.0010,
                "sharpe": 1.4,
                "max_drawdown": -0.08,
                "skew": 0.0,
                "kurtosis": 3.0,
                "total_turnover": 1.2,
                "full_excess_total": 0.06,
            },
            {
                "strategy_id": sid,
                "scenario_id": "primary",
                "period_label": "lockbox",
                "n_days": 500,
                "n_eff": 500.0,
                "active_days": 450,
                "mean": 0.0012,
                "sharpe": 2.6,
                "max_drawdown": -0.07,
                "skew": 0.0,
                "kurtosis": 3.0,
                "total_turnover": 1.1,
                "full_excess_total": 0.08,
            },
        ]
    )
    engineering = pd.DataFrame(
        [
            {
                "strategy_id": sid,
                "engineering_status": "PASS",
                "data_status": "PASS",
                "data_issues": "",
                "trial_census_status": "complete",
                "tested_variants": 3,
            }
        ]
    )
    combo = pd.DataFrame(
        [
            {
                "candidate_strategy_id": sid,
                "delta_total_return_vs_base": 0.03,
                "delta_sharpe_vs_base": 0.12,
                "delta_max_drawdown": 0.01,
                "evidence_status": "ok",
            }
        ]
    )
    overlap = pd.DataFrame(
        [
            {
                "left_strategy_id": sid,
                "right_strategy_id": "other_live",
                "pnl_corr": 0.20,
                "same_crash_jaccard": 0.10,
                "same_experiment_family": False,
                "family_variant_corr": 0.0,
                "evidence_status": "ok",
            }
        ]
    )
    capacity = pd.DataFrame([{"strategy_id": sid, "fill_ratio": 0.85}])
    style = pd.DataFrame([{"strategy_id": sid, "exposure_status": "OK"}])
    forward = pd.DataFrame([{"strategy_id": sid, "complete_sessions": 65}])
    return {
        "strategy_board": strategy_board,
        "period_board": period_board,
        "engineering": engineering,
        "combo_marginal": combo,
        "overlap_risk": overlap,
        "capacity": capacity,
        "style_attribution": style,
        "forward_evidence": forward,
    }


# ------------------------------------------------------------------
# Bait Test 1: Lookahead Leak & Non-Determinism (review/causality.py)
# ------------------------------------------------------------------
@dataclass
class _MockRequest:
    end: str


class _MockProvider:
    def __init__(self, frame: pd.DataFrame) -> None:
        self._frame = frame

    def read(self, request: _MockRequest) -> pd.DataFrame:
        return self._frame[self._frame["trade_date"] <= pd.Timestamp(request.end)].copy()


def test_causality_blocks_lookahead_and_non_determinism() -> None:
    dates = pd.bdate_range("2025-01-02", periods=30)
    rows = []
    rng = np.random.default_rng(7)
    for code in ("000001.SZ", "000002.SZ", "600000.SH"):
        px = 10.0 * np.cumprod(1.0 + rng.normal(0.001, 0.02, len(dates)))
        for d, p in zip(dates, px):
            rows.append({"trade_date": d, "stock_code": code, "close": float(p)})
    provider = _MockProvider(pd.DataFrame(rows))
    end_str = dates[-1].strftime("%Y-%m-%d")

    def clean_causal_strategy(prov, end: str) -> pd.DataFrame:
        df = prov.read(_MockRequest(end=end)).sort_values(["stock_code", "trade_date"])
        df["ret1"] = df.groupby("stock_code")["close"].pct_change()
        df["target_weight"] = df.groupby("trade_date")["ret1"].transform(
            lambda s: (s == s.max()).astype(float)
        )
        return df.rename(columns={"trade_date": "signal_date"})[["signal_date", "stock_code", "target_weight"]]

    def leaky_fullsample_zscore_strategy(prov, end: str) -> pd.DataFrame:
        df = prov.read(_MockRequest(end=end)).copy()
        # Deliberate lookahead: full-sample mean/std across all available dates
        df["z"] = (df["close"] - df["close"].mean()) / (df["close"].std() + 1e-9)
        df["target_weight"] = df.groupby("trade_date")["z"].transform(lambda s: s / (s.abs().sum() + 1e-9))
        return df.rename(columns={"trade_date": "signal_date"})[["signal_date", "stock_code", "target_weight"]]

    counter = {"n": 0}

    def nondet_strategy(prov, end: str) -> pd.DataFrame:
        counter["n"] += 1
        df = prov.read(_MockRequest(end=end)).copy()
        df["target_weight"] = 0.1 * counter["n"]
        return df.rename(columns={"trade_date": "signal_date"})[["signal_date", "stock_code", "target_weight"]]

    clean_full = clean_causal_strategy(provider, end_str)
    assert check_determinism(clean_causal_strategy, provider, end_str)["status"] == "PASS"
    assert check_causal_truncation(clean_causal_strategy, provider, clean_full)["status"] == "PASS"

    leaky_full = leaky_fullsample_zscore_strategy(provider, end_str)
    leaky_board = causality_audit_board("strat_a", leaky_fullsample_zscore_strategy, provider, leaky_full, end_str)
    assert leaky_board["status"].iloc[0] == "DATA_BLOCKED"
    assert "CAUSAL_TRUNCATION_LEAK" in leaky_board["reason"].iloc[0]

    # Non-deterministic strategy must be blocked
    det_res = check_determinism(nondet_strategy, provider, end_str)
    assert det_res["status"] == "DATA_BLOCKED"
    assert det_res["reason"] == "NON_DETERMINISTIC_SIGNALS"

    # Wired into decision_table -> DataBlocked
    base = _base_passing_inputs("strat_a")
    dec = decision_table(**base, primary_scenario="primary", causality_board=leaky_board)
    assert dec["admission_decision"].iloc[0] == "DataBlocked"
    assert "CAUSAL_TRUNCATION_LEAK" in dec["decision_reason"].iloc[0]


# ------------------------------------------------------------------
# Bait Test 2: Missing/All-Zero Columns & Unadjusted Price Jump
# ------------------------------------------------------------------
def test_data_health_blocks_silent_zero_columns_and_unadjusted_jumps() -> None:
    df_missing = pd.DataFrame({"trade_date": ["2025-01-02"], "close": [10.0]})
    res_miss = validate_required_columns(df_missing, ["dv_ttm"])
    assert res_miss == ("BLOCK", "required_column_missing:dv_ttm")

    df_zero = pd.DataFrame({"trade_date": ["2025-01-02", "2025-01-03"], "dv_ttm": [0.0, 0.0]})
    res_zero = validate_required_columns(df_zero, ["dv_ttm"])
    assert res_zero == ("BLOCK", "required_column_all_zero:dv_ttm")

    df_ok = pd.DataFrame({"trade_date": ["2025-01-02", "2025-01-03"], "dv_ttm": [2.5, 2.6]})
    assert validate_required_columns(df_ok, ["dv_ttm"]) is None

    prices = pd.DataFrame(
        [
            {"stock_code": "510880.SH", "trade_date": "2025-01-02", "close": 3.00},
            {"stock_code": "510880.SH", "trade_date": "2025-01-03", "close": 2.00},  # -33.3% unadjusted jump
            {"stock_code": "688001.SH", "trade_date": "2025-01-02", "close": 10.0},
            {"stock_code": "688001.SH", "trade_date": "2025-01-03", "close": 12.8},  # STAR board exempt
        ]
    )
    jumps = scan_unadjusted_price_jumps(prices, max_abs_jump=0.25)
    assert len(jumps) == 1
    assert jumps["stock_code"].iloc[0] == "510880.SH"
    assert jumps["issue"].iloc[0] == "unadjusted_price_jump_detected"


# ------------------------------------------------------------------
# Bait Test 3: Delisted / Permanently Untradable Haircut & Gate
# ------------------------------------------------------------------
def test_accounting_untradable_terminal_haircut_and_decision_gate() -> None:
    dates = pd.bdate_range("2025-01-02", periods=10)
    prices = pd.DataFrame(
        [
            {
                "stock_code": "000001.SZ",
                "trade_date": d,
                "open": 10.0,
                "high": 10.2,
                "low": 9.8,
                "close": 10.0,
                "vwap": 10.0,
                "volume": 1_000_000.0 if i <= 1 else 0.0,  # permanently suspended after entry day 1
                "amount": 50_000_000.0 if i <= 1 else 0.0,
                "pct_change": 0.0,
            }
            for i, d in enumerate(dates)
        ]
    )
    signals = pd.DataFrame(
        [
            {
                "strategy_id": "strat_a",
                "strategy_version": "1.0",
                "signal_date": dates[0],
                "stock_code": "000001.SZ",
                "target_weight": 1.0,
                "hold_days": 2,
                "side": "long",
            }
        ]
    )
    cfg = ExecutionConfig(one_way_cost=0.0, apply_slippage=False, max_exit_delay=2, untradable_terminal_haircut=0.30)
    execs = apply_execution(signals, prices, cfg)
    daily_no_hc, holdings_no_hc = daily_pnl(execs, prices, cost=0.0, max_exit_delay=2, untradable_terminal_haircut=0.0)
    daily_hc, holdings_hc = daily_pnl(execs, prices, cost=0.0, max_exit_delay=2, untradable_terminal_haircut=0.30)

    assert holdings_hc["exit_status"].iloc[-1].endswith("pending_untradable")
    filled_w = float(holdings_hc["weight"].iloc[-1])
    assert np.isclose(float(holdings_hc["terminal_haircut_loss"].sum()), 0.30 * filled_w)
    assert np.isclose(float(daily_hc["net_return"].sum()), float(daily_no_hc["net_return"].sum()) - 0.30 * filled_w, atol=1e-6)

    periods = SimpleNamespace(label=lambda _d: "lockbox")
    eb = execution_board(execs, daily_hc, periods, holdings=holdings_hc)
    assert int(eb["pending_untradable_count"].iloc[0]) == 1
    assert float(eb["pending_untradable_weight_pct"].iloc[0]) == 1.0

    base = _base_passing_inputs("strat_a")
    dec = decision_table(**base, primary_scenario="primary", execution_summary=eb)
    assert dec["admission_decision"].iloc[0] == "Watch"
    assert "pending_untradable_exposure_high" in dec["decision_reason"].iloc[0]


# ------------------------------------------------------------------
# Bait Test 4: Pure Beta / Turnover / Concentration / 2x Cost / 5-Factor
# ------------------------------------------------------------------
def test_decision_strict_gates_catch_beta_turnover_concentration_and_stress() -> None:
    base = _base_passing_inputs("strat_a")
    # Baseline passes cleanly
    clean = decision_table(**base, primary_scenario="primary", strict_gates=True)
    assert clean["admission_decision"].iloc[0] == "Promote"

    # 4a. Pure beta (negative benchmark excess)
    beta_pb = base["period_board"].copy()
    beta_pb.loc[beta_pb["period_label"].eq("lockbox"), "full_excess_total"] = -0.05
    dec_beta = decision_table(**{**base, "period_board": beta_pb}, primary_scenario="primary", strict_gates=True)
    assert dec_beta["admission_decision"].iloc[0] == "Watch"
    assert "benchmark_excess_non_positive" in dec_beta["decision_reason"].iloc[0]

    # 4b. High turnover
    hi_to = base["period_board"].copy()
    hi_to.loc[hi_to["period_label"].eq("lockbox"), "total_turnover"] = 60.0  # > 24x two-sided annualized over 2Y lockbox
    dec_to = decision_table(**{**base, "period_board": hi_to}, primary_scenario="primary", strict_gates=True)
    assert "turnover_cap_failed" in dec_to["decision_reason"].iloc[0]

    # 4c. Profit concentration
    conc_sb = base["strategy_board"].copy()
    conc_sb["top_5_day_contribution"] = 0.85
    dec_conc = decision_table(**{**base, "strategy_board": conc_sb}, primary_scenario="primary", strict_gates=True)
    assert "profit_concentration_failed" in dec_conc["decision_reason"].iloc[0]

    # 4d. 2x cost stress collapse
    stress_pb = pd.DataFrame(
        [{"strategy_id": "strat_a", "scenario_id": "stress_2x_cost", "period_label": "lockbox", "mean": -0.0001}]
    )
    dec_stress = decision_table(**base, primary_scenario="primary", stress_period_board=stress_pb)
    assert "stress_2x_cost_failed" in dec_stress["decision_reason"].iloc[0]

    # 4e. 5-factor Newey-West pure-beta bait
    rng = np.random.default_rng(123)
    idx = pd.bdate_range("2024-01-02", periods=300)
    factors = pd.DataFrame(
        {col: rng.normal(0.0, 0.01, len(idx)) for col in ("MKT", "SMB", "HML", "MOM", "LOWVOL")},
        index=idx,
    )
    pure_beta_ret = pd.Series(1.2 * factors["MKT"].to_numpy() + rng.normal(0.0, 0.001, len(idx)), index=idx)
    fa = factor_alpha(pure_beta_ret, factors)
    assert fa["status"] == "READY"
    assert fa["passed"] is False
    daily_df = pd.DataFrame({"strategy_id": "strat_a", "trade_date": idx, "net_return": pure_beta_ret.to_numpy()})
    pa_board = pure_alpha_board(daily_df, factors)
    dec_pa = decision_table(**base, primary_scenario="primary", pure_alpha_board=pa_board)
    assert "pure_alpha_5factor_failed" in dec_pa["decision_reason"].iloc[0]


# ------------------------------------------------------------------
# Bait Test 5: DSR skew/kurtosis/n_eff Fix
# ------------------------------------------------------------------
def test_dsr_uses_skew_kurtosis_and_newey_west_neff() -> None:
    # Positively autocorrelated AR(1) series must have n_eff strictly < n_days
    rng = np.random.default_rng(99)
    n = 250
    eps = rng.normal(0.0, 0.01, n)
    ar1 = np.zeros(n)
    for i in range(1, n):
        ar1[i] = 0.65 * ar1[i - 1] + eps[i]
    m = metrics(pd.Series(ar1))
    assert m["n_eff"] < m["n_days"] * 0.6
    assert np.isfinite(m["skew"]) and np.isfinite(m["kurtosis"])
    assert newey_west_effective_sample_size(pd.Series(ar1)) == m["n_eff"]

    # Marginal strategy that passes under naive (n_eff=250, skew=0, kurt=3) fails with strong negative skew + small n_eff
    base = _base_passing_inputs("strat_a")
    base["engineering"]["tested_variants"] = 10
    pb_naive = base["period_board"].copy()
    pb_naive.loc[pb_naive["period_label"].eq("lockbox"), ["n_days", "n_eff", "sharpe", "skew", "kurtosis"]] = [
        500, 500.0, 2.6, 0.0, 3.0
    ]
    pb_fat = base["period_board"].copy()
    pb_fat.loc[pb_fat["period_label"].eq("lockbox"), ["n_days", "n_eff", "sharpe", "skew", "kurtosis"]] = [
        500, 80.0, 2.6, -2.5, 12.0
    ]
    dec_naive = decision_table(**{**base, "period_board": pb_naive}, primary_scenario="primary")
    dec_fat = decision_table(**{**base, "period_board": pb_fat}, primary_scenario="primary")
    assert dec_naive["admission_decision"].iloc[0] == "Promote"
    assert "dsr_multiple_testing_failed" in dec_fat["decision_reason"].iloc[0]


# ------------------------------------------------------------------
# P1: PBO, FDR, TrialLedger, Bootstrap, Placebo, SqrtCapWt, Crisis Slices
# ------------------------------------------------------------------
def test_p1_pbo_fdr_ledger_robustness_and_crisis_slices(tmp_path: Path) -> None:
    rng = np.random.default_rng(2026)
    n = 320
    # 1 genuine alpha + 5 noise variants -> low PBO
    mat = pd.DataFrame({f"v{i}": rng.normal(0.0, 0.01, n) for i in range(6)})
    mat["v0"] = rng.normal(0.0025, 0.008, n)
    pbo_good = compute_pbo(mat, n_blocks=8, purge=3)
    assert pbo_good["status"] == "READY"
    assert pbo_good["passed"] is True
    assert pbo_good["pbo"] < 0.25

    # FDR BH & BHY
    q_bh = adjust_pvalues_fdr([0.001, 0.02, 0.50], method="bh")
    q_bhy = adjust_pvalues_fdr([0.001, 0.02, 0.50], method="bhy")
    assert q_bh[0] < 0.01 and q_bhy[0] >= q_bh[0]
    fdr_df = fdr_board({"strat_a": 0.002, "strat_b": 0.45})
    assert bool(fdr_df.loc[fdr_df["strategy_id"].eq("strat_a"), "fdr_passed"].iloc[0]) is True

    # TrialLedger hash chain & tamper detection + trial_census integration
    ledger = TrialLedger(tmp_path / "trial_ledger.jsonl")
    for idx in range(5):
        ledger.append(experiment_family="fam_x", strategy_id="strat_a", config_hash=f"cfg_{idx}", lockbox_sharpe=1.1)
    assert ledger.verify_chain() is True
    assert ledger.count_by_family()["fam_x"] == 5

    card = SimpleNamespace(
        strategy_id="strat_a",
        version="1.0",
        raw={"evidence": {"experiment_family": "fam_x", "trial_census_status": "populated", "tested_variants": 1}},
    )
    tc = trial_census([card], ledger=ledger, pbo_results={"strat_a": pbo_good}, fdr_results=fdr_df)
    assert int(tc["tested_variants"].iloc[0]) == 5  # ledger overrides under-reported YAML
    assert tc["pbo_status"].iloc[0] == "READY"
    assert tc["fdr_status"].iloc[0] == "READY"

    # Tamper detection
    tampered = (tmp_path / "trial_ledger.jsonl").read_text(encoding="utf-8").replace("cfg_0", "cfg_999")
    (tmp_path / "trial_ledger.jsonl").write_text(tampered, encoding="utf-8")
    assert ledger.verify_chain() is False

    # Block Bootstrap & Placebo
    strong_ret = pd.Series(rng.normal(0.002, 0.008, 250))
    boot = block_bootstrap_metrics(strong_ret, block_size=20, n_boot=200, seed=42)
    assert boot["sr_p05"] > 0.0
    plac = placebo_permutation_test(strong_ret, n_perm=100, block_size=5, seed=42)
    assert plac["placebo_passed"] is True

    # SqrtCapWt reweighting preserves daily gross weight and tilts toward larger cap
    sigs = pd.DataFrame(
        [
            {"signal_date": "2025-01-02", "stock_code": "SMALL", "target_weight": 0.5},
            {"signal_date": "2025-01-02", "stock_code": "LARGE", "target_weight": 0.5},
        ]
    )
    caps = pd.DataFrame(
        [
            {"trade_date": "2025-01-02", "stock_code": "SMALL", "circ_mv_cny": 1e9},
            {"trade_date": "2025-01-02", "stock_code": "LARGE", "circ_mv_cny": 9e9},
        ]
    )
    rw = reweight_signals_sqrt_cap(sigs, caps)
    assert np.isclose(rw["target_weight"].sum(), 1.0)
    assert np.isclose(float(rw.loc[rw["stock_code"].eq("LARGE"), "target_weight"].iloc[0]), 0.75)

    # Crisis slices in health_check_board
    crisis_dates = pd.bdate_range("2022-01-04", "2024-03-15")
    daily_crisis = pd.DataFrame(
        {
            "strategy_id": "strat_a",
            "strategy_version": "1.0",
            "trade_date": crisis_dates,
            "net_return": rng.normal(0.0002, 0.01, len(crisis_dates)),
        }
    )
    hb = health_check_board(daily_crisis)
    crisis_segs = set(hb.loc[hb["segment_type"].eq("crisis"), "segment_value"])
    assert {"2022_bear", "2024Q1_microcap_crash"}.issubset(crisis_segs)


# ------------------------------------------------------------------
# P2: Paper Drift Gate & Alpha Decay Classification
# ------------------------------------------------------------------
def test_p2_paper_deviation_gate_and_alpha_decay() -> None:
    dates = pd.bdate_range("2026-01-05", periods=30)
    paper_pnl = pd.DataFrame({"strategy_id": "strat_a", "trade_date": dates, "net_return": -0.001})
    bt_pnl = pd.DataFrame({"strategy_id": "strat_a", "trade_date": dates, "net_return": 0.001})
    dev = paper_deviation_attribution(paper_pnl, bt_pnl)
    summary = summarize_paper_deviation(dev, max_ann_drift=-0.03)
    assert bool(summary["paper_drift_passed"].iloc[0]) is False

    base = _base_passing_inputs("strat_a")
    dec = decision_table(**base, primary_scenario="primary", paper_deviation_board=summary)
    assert dec["admission_decision"].iloc[0] == "Watch"
    assert "paper_drift_exceeded" in dec["decision_reason"].iloc[0]

    # Alpha decay classification
    d_long = pd.bdate_range("2024-01-02", periods=520)
    decay_df = pd.DataFrame(
        {
            "strategy_id": ["s_active"] * 520 + ["s_watch"] * 520 + ["s_retire"] * 520,
            "trade_date": list(d_long) * 3,
            "net_excess": (
                [0.0005] * 520
                + ([0.0015] * 260 + [-0.0005] * 260)
                + [-0.0004] * 520
            ),
        }
    )
    cls = classify_alpha_decay(decay_df).set_index("strategy_id")["decay_status"].to_dict()
    assert cls == {"s_active": "ACTIVE", "s_watch": "WATCH_DOWNWEIGHT", "s_retire": "RETIRE_CANDIDATE"}


def test_real_data_calibrations_excess_guard_turnover_and_sparse_dv_ttm() -> None:
    """Verify calibrations surfaced by FullA real-data replay:
    1) Missing benchmark_return (all-NaN net_excess) must NOT trigger benchmark_excess_non_positive.
    2) Two-sided annual turnover up to 24x (short-alpha 20-30d rebalance) must NOT trip turnover_cap_failed.
    3) Sparse fundamental columns like dv_ttm (~68.8% non-null on FullA) pass >=50% tier, while <50% blocks.
    """
    from short_alpha_admission.config import PeriodSpec
    from short_alpha_admission.review.periods import period_board

    # 1 & 2: period_board + decision_table with all-NaN net_excess and ~12x two-sided turnover
    dates = pd.bdate_range("2025-04-01", "2026-12-18")
    n = len(dates)
    daily = pd.DataFrame({
        "strategy_id": "cal_strat",
        "strategy_version": "v1",
        "scenario_id": "base_1x_vwap",
        "trade_date": dates,
        "net_return": np.full(n, 0.0005),
        "gross_return": np.full(n, 0.0006),
        "net_excess": np.full(n, np.nan),
        "turnover": np.full(n, 12.0 / 252.0),
        "capital_usage": np.full(n, 0.90),
        "active_positions": np.full(n, 20),
    })
    periods = PeriodSpec(
        research=("2025-01-01", "2025-03-31"),
        validation=("2025-04-01", "2025-12-31"),
        lockbox=("2026-01-01", "2026-12-18"),
    )
    pb = period_board(daily, periods)
    assert "has_benchmark_excess" in pb.columns
    assert not pb["has_benchmark_excess"].any()

    sb = pd.DataFrame([{"strategy_id": "cal_strat", "strategy_version": "v1", "sharpe": 1.2, "max_drawdown": -0.05}])
    eng = pd.DataFrame([{"strategy_id": "cal_strat", "engineering_status": "PASS"}])
    dec = decision_table(sb, pb, eng, primary_scenario="base_1x_vwap", strict_gates=True)
    reasons = str(dec["decision_reason"].iloc[0])
    assert "benchmark_excess_non_positive" not in reasons
    assert "turnover_cap_failed" not in reasons

    # With extreme 30x annual turnover (>24x), turnover_cap_failed MUST trigger
    daily_hi_to = daily.copy()
    daily_hi_to["turnover"] = 30.0 / 252.0
    pb_hi = period_board(daily_hi_to, periods)
    dec_hi = decision_table(sb, pb_hi, eng, primary_scenario="base_1x_vwap", strict_gates=True)
    assert "turnover_cap_failed" in str(dec_hi["decision_reason"].iloc[0])

    # 3: Sparse fundamental column dv_ttm: 68.8% non-null passes, 40% non-null blocks
    dv_ok = pd.DataFrame({"dv_ttm": [2.5] * 69 + [np.nan] * 31})
    assert validate_required_columns(dv_ok, ["dv_ttm"]) is None
    dv_bad = pd.DataFrame({"dv_ttm": [2.5] * 40 + [np.nan] * 60})
    res_bad = validate_required_columns(dv_bad, ["dv_ttm"])
    assert res_bad is not None and res_bad[0] == "BLOCK"
