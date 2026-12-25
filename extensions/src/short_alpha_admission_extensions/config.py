from __future__ import annotations

import os

from short_alpha_admission_extensions.profile_registry import (
    registered_profile_ids,
    resolve_registered_profile,
)

from copy import deepcopy
from pathlib import Path
from typing import Any

from short_alpha_admission.config import RunConfig, config_from_mapping

from .registry import build_registry
from .strategies import csi300_defensive_ortho_buf, csi300_ortho4_alpha_buf, csi500_pv_val_ortho_buf, l3a_div_roe_trend_buf, rfscore7_pb10
from .strategies.ind_neutral_quality_cashflow_20d import (
    ADMISSION_PROFILE as QCF_ADMISSION_PROFILE,
    FAMILY as QCF_FAMILY,
    OVERLAP_SHADOW_IDS as QCF_OVERLAP_SHADOW_IDS,
    STRATEGY_ID as QCF_ID,
    STRATEGY_VERSION as QCF_VERSION,
)
from .strategies.independent_research import STRATEGIES as INDEPENDENT_STRATEGIES
from .strategies.joinquant_research import AH_ID, AH_PROFILE, BREADTH_ID, CANDIDATES as JOINQUANT_CANDIDATES
from .strategies.joinquant_research import PROFILE as JOINQUANT_PROFILE, TURNOVER_ID
from .strategies.rfscore7_overlays import OVERLAY_IDS
from .strategies.v3_plus_csi300 import STRATEGY_ID as V3_PLUS_ID, VERSION as V3_PLUS_VERSION


_PERIODS = {
    "research": ["2021-01-01", "2022-12-31"],
    "validation": ["2023-01-01", "2024-06-30"],
    "lockbox": ["2024-07-01", "2026-12-31"],
}
_RFSCORE_PROFILE = "rfscore7_pb10_research"
_RFSCORE_PROFILES = {
    _RFSCORE_PROFILE: (rfscore7_pb10.BASE_ID, rfscore7_pb10.STR_ID),
    "rfscore7_pb10_all_research": (rfscore7_pb10.BASE_ID, rfscore7_pb10.STR_ID, *OVERLAY_IDS.values()),
    **{f"rfscore7_pb10_{overlay}_research": (rfscore7_pb10.BASE_ID, sid) for overlay, sid in OVERLAY_IDS.items()},
}
_INDEPENDENT_PROFILES = {
    "independent_alpha_research": tuple(INDEPENDENT_STRATEGIES),
    **{f"{kind}_research": (kind,) for kind in INDEPENDENT_STRATEGIES},
}
_ORTHO4_PROFILE = "csi300_ortho4_alpha_research"
_ORTHO_TRACKS_PROFILE = "ortho_multifactor_tracks_research"
_L3A_PROFILE = "l3a_div_roe_trend_research"
_JQ_COMPLEMENT_PROFILE = "jq_complement_v1"
_JQ_COMPLEMENT_ROWS = (
    ("industry_session_split_v1", "industry_session_split"),
    ("breadth_gated_small_cap_v1", "breadth_gated_small_cap"),
    ("gross_profitability_v1", "gross_profitability"),
    ("hs300_temperature_switch_v1", "hs300_temperature"),
    ("size_style_switch_v1", "size_style_switch"),
    ("csi300_low_turnover_v1", "csi300_low_turnover"),
    ("csi300_low_beta_v1", "csi300_low_beta"),
    ("csi300_low_ivol_v1", "csi300_low_ivol"),
    ("csi300_industry_relative_reversal_20d_v1", "csi300_rel_reversal_20d"),
    ("csi300_industry_relative_reversal_60d_v1", "csi300_rel_reversal_60d"),
    ("csi300_mega10_v1", "csi300_mega10"),
    ("csi300_cash_earnings_yield_v1", "csi300_cash_yield"),
    ("cash_earnings_yield_v1", "broad_cash_yield"),
    ("csi300_low_skew_v1", "csi300_low_skew"),
    ("industry_relative_pb_v1", "industry_relative_pb"),
    ("piotroski_like_v1", "piotroski_like"),
)
_JOINQUANT_PROFILES = {
    JOINQUANT_PROFILE: ("industry_reversal_v1", BREADTH_ID, "csi500_ind_pv_val_20d_v1", TURNOVER_ID),
    AH_PROFILE: (AH_ID,),
}

_EXECUTION = {
    "default_entry": "next_vwap",
    "scenarios": ["next_vwap"],
    "one_way_costs": [0.0015],
    "primary_scenario": "next_vwap_15bp_2pct",
    "participation_rate": 0.02,
    "min_amount_cny": 20_000_000,
    "max_open_gap": 0.07,
    "stop_loss_pct": 0.05,
    "trailing_stop_pct": 0.05,
    "block_st": True,
    "block_suspended": True,
    "block_limit_locked": True,
    "block_b_share": True,
    "block_star_board": True,
    "renormalize_after_reject": False,
}

_ADMISSION_STRATEGIES = [
    ("e5c_e6_gate_60_40", "d10_e6_gate_60_40", 0.25, "e5c"),
    ("f7_f15_resonance_v8", "v8_improved", 0.05, "e5c_related"),
    ("industry_heat", "tradable_diffusion_v1r1", 0.15, "industry_heat"),
    ("moneyflow_repair", "v2_local_tushare", 0.10, "repair"),
    ("small_cap_enhanced", "v1", 0.06, "small_cap"),
    ("small_cap_momentum", "v1", 0.04, "small_cap"),
    ("zhihu_gdhs_small_cap", "v1", 0.05, "small_cap"),
    ("lhb_inst_buy_top30", "vendor_event_v1", 0.02, "lhb"),
]

_ADMISSION_OBSERVATION = [
    ("e5c_value_defensive", "d10_value_defensive", "e5c"),
    ("e5c_e6_plus_extra", "d10_e6_plus_extra", "e5c"),
    ("lhb_overlay", "vendor_event_v1", "lhb"),
    ("lhb_union", "vendor_event_v2", "lhb"),
    ("structure_repair", "v1", "repair"),
    ("rolling_ic_fusion_v5_clean", "v5_clean_v1", "rolling_ic"),
    ("zhihu_momentum_fusion", "v1", "momentum"),
    ("gdhs_quality_fusion", "v1", "small_cap"),
    ("small_cap_fusion", "v1", "small_cap"),
]

_FORMAL_STRATEGIES = [
    {"strategy_id": "micro_cap_core_v2", "version": "v2", "allocation": 0.10,
     "enabled": True, "family_id": "micro_cap_core"},
    {"strategy_id": "industry_heat", "version": "tradable_diffusion_v1r1", "allocation": 0.0,
     "enabled": True, "observe_when_zero": True, "family_id": "industry_heat"},
    {"strategy_id": "pead_profit_gap_v1", "version": "v1", "allocation": 0.0,
     "enabled": True, "observe_when_zero": True, "family_id": "pead_event"},
]

_UNIFIED_DISABLED = {
    "industry_heat_v2": "rejected",
    "lhb_inst_buy_top30": "rejected",
    "moneyflow_repair": "rejected",
    "cascade_regime_v1": "error_blocked",
    "e5c_e6_gate_60_40": "rejected",
    # 100% exact duplicate clones verified by code & live signal audit
    "lhb_s_grade": "exact_duplicate",
    "lhb_inst_buy_neglect_hi_variants": "exact_duplicate",
    "e5c_a_plus_ps": "exact_duplicate",
    "e5c_industry_gate_only": "exact_duplicate",
    # Empirically irredeemable C-tier strategies confirmed by 2026 Tushare OOS & rescue ablations
    "lhb_cross_sectional_v1": "oos_failed_2026",
    "pv_short_cycle_v1": "oos_failed_2026",
    "oversold_rebound_v1": "oos_failed_2026",
    "limit_up_leader_v1": "oos_failed_2026",
    "limit_up_continuation_v1": "oos_failed_2026",
    "broken_board_reversal_v1": "oos_failed_2026",
    "s5_top2pct_v1": "oos_failed_2026",
    "industry_breadth_rotation_v1": "oos_failed_2026",
    "flow_netmf_tech": "oos_failed_2026",
    "pure_small_mv": "oos_failed_2026",
    # Track C legacy small/micro-cap variants superseded by micro_cap_core_v3 / small_cap_pv_gdhs_v2
    "micro_cap_core_v1": "superseded",
    "breadth_gated_small_cap_v1": "superseded",
    "small_cap_enhanced": "superseded",
    "small_cap_div_lowvol": "superseded",
    "small_cap_momentum": "superseded",
    "small_cap_fusion": "superseded",
    "small_cap_quality_flow_fusion": "superseded",
    "gdhs_quality_fusion": "superseded",
    "zhihu_gdhs_small_cap": "superseded",
    # Track A frozen LHB & daily limit-up strategies (archived due to negative 0bp edge / missing intraday auction)
    "lhb_best_reasons_neglect_hi": "oos_failed_2026",
    "lhb_enhancement": "oos_failed_2026",
    "lhb_enhancement_variants": "oos_failed_2026",
    "lhb_gap_controlled_5pct": "oos_failed_2026",
    "lhb_inst_buy_neglect_hi": "oos_failed_2026",
    "lhb_inst_buy_pos": "oos_failed_2026",
    "lhb_net_buy_pos_neglect_hi": "oos_failed_2026",
    "lhb_net_buy_ratio_10": "oos_failed_2026",
    "lhb_overlay": "oos_failed_2026",
    "lhb_overlay_variants": "oos_failed_2026",
    "lhb_s_grade_neglect_hi": "oos_failed_2026",
    "lhb_union": "oos_failed_2026",
    "first_board_low_open_v1": "oos_failed_2026",
    "limit_up_leader_gated_v1": "oos_failed_2026",
}


def _strategy_rows(profile_id: str, project_root: Path) -> list[dict[str, Any]]:
    if profile_id in _JOINQUANT_PROFILES:
        registry = build_registry(project_root)
        return [
            {"strategy_id": sid, "version": registry[sid].version, "allocation": 0.0,
             "enabled": True, "observe_when_zero": True, "family_id": registry[sid].metadata["family"]}
            for sid in _JOINQUANT_PROFILES[profile_id]
        ]
    if profile_id == QCF_ADMISSION_PROFILE:
        live = _strategy_rows("live_low_turnover_v1", project_root)
        return [
            {**row, "allocation": 0.0, "observe_when_zero": True}
            for row in live
            if row["enabled"] and (
                row["allocation"] > 0 or row["strategy_id"] in (QCF_ID, *QCF_OVERLAP_SHADOW_IDS)
            )
        ]
    if profile_id == "v3_plus_csi300_research":
        return [{
            "strategy_id": V3_PLUS_ID, "version": V3_PLUS_VERSION, "allocation": 0.0,
            "enabled": True, "observe_when_zero": True, "family_id": "csi300_ml_value_price_volume",
        }]
    if profile_id in _RFSCORE_PROFILES:
        return [
            {"strategy_id": sid, "version": rfscore7_pb10.VERSION, "allocation": 0.0,
             "enabled": True, "observe_when_zero": True, "family_id": rfscore7_pb10.FAMILY}
            for sid in _RFSCORE_PROFILES[profile_id]
        ]
    if profile_id in _INDEPENDENT_PROFILES:
        return [
            {"strategy_id": INDEPENDENT_STRATEGIES[kind][0], "version": "v1", "allocation": 0.0,
             "enabled": True, "observe_when_zero": True, "family_id": kind}
            for kind in _INDEPENDENT_PROFILES[profile_id]
        ]
    if profile_id == "paper_roster_v1":
        allocated = [
            {"strategy_id": sid, "version": version, "allocation": allocation,
             "enabled": True, "family_id": family}
            for sid, version, allocation, family in _ADMISSION_STRATEGIES
        ]
        observed = [
            {"strategy_id": sid, "version": version, "allocation": 0.0,
             "enabled": True, "observe_when_zero": True, "family_id": family}
            for sid, version, family in _ADMISSION_OBSERVATION
        ]
        return allocated + observed
    if profile_id == "forward_paper_daily_v9":
        return deepcopy(_FORMAL_STRATEGIES)
    if profile_id == "live_ortho_hybrid_v0143":
        return [
            # v0.1.43 Orthogonal Hybrid (6 active engines, 90% deployed + 10% cash: 70% v0.1.42 core+E8 + 20% C2 ETF).
            # Medium-term verified (strict-causal ZZ800 + 7Y/9Y real bear regimes):
            # - Adding Engine 8 (10%) + C2_GapGuard (20%) onto v0.1.42 slim4 lifts 14M SR +0.923 -> +1.394,
            #   cuts MDD -9.89% -> -6.67%, lifts 2026-05..12 OOS SR +0.747 -> +1.078, Bootstrap P(SR>42)=98.2%
            #   (99.2% even with 0% bond park).
            {"strategy_id": "zz1800_div_lowto_capwt_30d_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "etf_us_overnight_panic_c2_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "etf_us_overnight_panic_c2"},
            {"strategy_id": "csi300_low_beta_buf_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "csi300_low_beta_buf"},
            {"strategy_id": "l3a_div_roe_trend_buf_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "l3a_div_roe_trend"},
            {"strategy_id": "idx_rebal_semiannual_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "idx_rebal_semiannual"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.05, "enabled": True, "family_id": "sniper_panic_event"},
        ]
    if profile_id == "live_spear_v0100":
        return [
            # High-Attack Barbell Right-End Spear line (high_attack_spear track, 100% invested, 0% fixed cash,
            # 0 ETF, zero overlap with live_pure_equity_v0142 defensive anchors):
            # - Drops all low-beta / wide-dispersion 10%-CAGR engines and concentrates 100% into the 3 verified
            #   high-attack engines (right_trend + linear_trend_momentum + sniper_panic).
            # - Real Full-A 18M (2025-07-01..2026-12-18, 359d):
            #   * Static 60/30/10: CAGR +25.41%, Sortino 1.64, SR 1.13, MDD -30.93%, 2026FY +18.49%
            #   * Spear-3 Dynamic Cash-Sweep (base rt25 + linear 40% + sniper 20%): CAGR +38.36%, Sortino 1.58,
            #     SR 1.09, MDD -46.02%, 2026FY +24.07%
            #   * Spear-4 Dynamic Cash-Sweep (base rt8_10d + linear 40% + sniper 20%): CAGR +35.84%, Sortino 1.49,
            #     SR 1.01, MDD -39.34%, 2026FY +27.94%
            {"strategy_id": "right_trend_quality_mom_20d_v1", "version": "v1", "allocation": 0.60, "enabled": True, "family_id": "right_trend_quality_momentum"},
            {"strategy_id": "linear_trend_momentum_v1", "version": "v1", "allocation": 0.30, "enabled": True, "family_id": "trend_breakout"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            # Shadow observers (weight=0): Spear-4 concentrated Top8/10d base + event & future high-attack slots
            {"strategy_id": "right_trend_spear_top8_10d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "right_trend_quality_momentum"},
            {"strategy_id": "idx_rebal_semiannual_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "idx_rebal_semiannual"},
            {"strategy_id": "etf_us_overnight_panic_c2_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "etf_us_overnight_panic_c2"},
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi500_micro_brar"},
            {"strategy_id": "alpha_governor_cluster_v9", "version": "v9", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "alpha_governor_cluster_v9"},
        ]
    if profile_id == "live_spear_v0200":
        return [
            # High-Attack Barbell Right-End Spear v2 (Sleeve Ensemble — zero score mixing between dense
            # mainline engines and sparse event catalysts; 100% invested, 0% fixed cash, 0 ETF):
            # - 40% Spear-1 (spear_ps_mainline_attack_v1): PS-Revenue-Acceleration + Soft Mainline + Multi-Horizon
            # - 40% Spear-4 (spear_repurchase_mom_v1): 60d Repurchase Intensity x 120d High x RevGrowth
            # - 20% Spear-5 (spear_unclosed_gap_v1): Pure-OHLC Unclosed Gap Solid-Bar Breakout (9Y +38.3%, Bear +9.3%)
            # - Shadow observer (0%): Spear-3 (spear_dualcore_allattack_v1)
            {"strategy_id": "spear_ps_mainline_attack_v1", "version": "v1", "allocation": 0.40, "enabled": True, "family_id": "high_attack_spear"},
            {"strategy_id": "spear_repurchase_mom_v1", "version": "v1", "allocation": 0.40, "enabled": True, "family_id": "high_attack_spear"},
            {"strategy_id": "spear_unclosed_gap_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "high_attack_spear"},
            {"strategy_id": "spear_dualcore_allattack_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "high_attack_spear"},
        ]
    if profile_id == "live_spear_v0300":
        return [
            # High-Attack Barbell Right-End Dual-Spear v3 (5-Year 2022-2026 True-PIT Full-A Verified):
            # - 50% Spear-6 (spear_small_repurchase_val_rev_v1): 120d Repurchase + Small-Mid + Low PS + 20d Reversal
            #   (5Y CAGR +21.8%, 5/5 positive years, 2xCost +17.7%, T+2 +21.1%)
            # - 50% Spear-7 (spear_small_earnings_catalyst_v1): PIT Earnings Catalyst + Small-Mid + Low PS/PE + 20d Reversal
            #   (5Y CAGR +28.3%, Sortino 1.36, 2xCost +23.5%, T+2 +23.8%)
            # - 50/50 Dual-Spear 5Y: Theo +25.4% (0 losing years, MDD -38.2%), Real 50W +22.7%, Real 100W +22.8%.
            {"strategy_id": "spear_small_repurchase_val_rev_v1", "version": "v1", "allocation": 0.50, "enabled": True, "family_id": "high_attack_spear"},
            {"strategy_id": "spear_small_earnings_catalyst_v1", "version": "v1", "allocation": 0.50, "enabled": True, "family_id": "high_attack_spear"},
            # Shadow observer (0%): Batch 5 Direction 4 Champion (Mainline Leader-Follower Fundamental Diffusion)
            {"strategy_id": "spear_mainline_follower_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "high_attack_spear"},
            # Shadow observer (0%): Batch 5 Direction 1 Champion (Balance Sheet Active Restocking x AR Inflection, 30d)
            {"strategy_id": "spear_inv_ar_inflect_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "high_attack_spear"},
            # Shadow observer (0%): Batch 5 50/50 Independent Dual-Sleeve Ensemble (Mainline + Inv/AR, 30d)
            {"strategy_id": "spear_batch5_dual_sleeve_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "high_attack_spear"},
        ]
    if profile_id == "live_attack_v0201":
        return [
            # Active 5-engine real-Full-A-verified offensive pure-equity line (atk_v0201, 90% stock + 10% cash,
            # 0 ETF, 100% card-cap compliant, zero overlap with live_pure_equity_v0142 defensive anchors):
            # - Drops the 0.897-correlated negative-return drags (small_val_lowvol_rev_20d_v1 & structure_repair_buf_v1)
            #   and promotes real-data-verified alpha_governor_cluster_v9 (20%) + right_trend_quality_mom_20d_v1 (20%).
            # - Full-A 18M (2025-07-01..2026-12-18, 359d): CAGR +13.87%, SR 0.909, MDD -18.36%, Calmar 0.755,
            #   Bootstrap P(SR>v0100)=83.8%, P(SR>v0200_cand)=93.2%.
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "csi500_micro_brar"},
            {"strategy_id": "right_trend_quality_mom_20d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "right_trend_quality_momentum"},
            {"strategy_id": "alpha_governor_cluster_v9", "version": "v9", "allocation": 0.20, "enabled": True, "family_id": "alpha_governor_cluster_v9"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            # Shadow observers (weight=0): tracked for Shared Event Cash Pool & future promotion
            {"strategy_id": "true_sue_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "true_earnings_surprise"},
            {"strategy_id": "idx_rebal_semiannual_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "idx_rebal_semiannual"},
            {"strategy_id": "etf_us_overnight_panic_c2_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "etf_us_overnight_panic_c2"},
            {"strategy_id": "small_val_lowvol_rev_20d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "small_cap_low_turnover"},
            {"strategy_id": "structure_repair_buf_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "moneyflow_repair"},
            {"strategy_id": "alpha_governor_fortress_v8", "version": "v8", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "alpha_governor_fortress"},
            {"strategy_id": "micro_cap_core_v3", "version": "v3", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "micro_cap_core"},
        ]
    if profile_id == "live_attack_v0200_cand":
        return [
            # Active 6-engine atk_v0200 candidate (90% stock + 10% cash, 0 ETF, 100% card-cap compliant,
            # zero overlap with v0.1.42 defensive anchors; adds right-side trend momentum + true-PIT PEAD):
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "csi500_micro_brar"},
            {"strategy_id": "small_val_lowvol_rev_20d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "small_cap_low_turnover"},
            {"strategy_id": "right_trend_quality_mom_20d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "right_trend_quality_momentum"},
            {"strategy_id": "true_sue_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "true_earnings_surprise"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            {"strategy_id": "structure_repair_buf_v1", "version": "v1", "allocation": 0.05, "enabled": True, "family_id": "moneyflow_repair"},
            # Shadow observers (weight=0): cluster_v9 ready for 1-for-1 swap after local admission unlock
            {"strategy_id": "alpha_governor_cluster_v9", "version": "v9", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "alpha_governor_cluster_v9"},
            {"strategy_id": "alpha_governor_fortress_v8", "version": "v8", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "alpha_governor_fortress"},
            {"strategy_id": "idx_rebal_semiannual_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "idx_rebal_semiannual"},
            {"strategy_id": "etf_us_overnight_panic_c2_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "etf_us_overnight_panic_c2"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "micro_cap_core_v3", "version": "v3", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "micro_cap_core"},
        ]
    if profile_id == "live_attack_v0100":
        return [
            # Active 5-engine offensive pure-equity line (atk_v0100, 90% stock + 10% cash, 0 ETF,
            # 100% card-cap compliant, zero overlap with v0.1.42 defensive anchors):
            # - Mid/small-cap non-fundamental microstructure + small-cap value/reversal + CSI1000
            #   structure repair + CSI500 industry-neutral PV/value + panic PCR/breadth sniper.
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "csi500_micro_brar"},
            {"strategy_id": "small_val_lowvol_rev_20d_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "small_cap_low_turnover"},
            {"strategy_id": "structure_repair_buf_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "moneyflow_repair"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            # Offensive shadow reserve (weight=0): tracked for FPE promotion / atk_v0200 upgrade
            {"strategy_id": "alpha_governor_fortress_v8", "version": "v8", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "alpha_governor_fortress"},
            {"strategy_id": "micro_cap_core_v3", "version": "v3", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "micro_cap_core"},
            {"strategy_id": "linear_trend_momentum_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "trend_momentum"},
            {"strategy_id": "true_sue_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "true_earnings_surprise"},
            {"strategy_id": "idx_rebal_semiannual_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "idx_rebal_semiannual"},
            {"strategy_id": "etf_us_overnight_panic_c2_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "etf_us_overnight_panic_c2"},
        ]
    if profile_id == "live_pure_equity_v0142":
        return [
            # Active 4-engine routine-ready pure-equity core (v0.1.42-slim4, 90% stock + 10% cash, 100% card-cap compliant):
            # - All 3 core sleeves use periodic rebalancing with tranche_divisor=1 (eliminating 50w/100w LOT_TOO_SMALL).
            # - Verified on real Full-A PIT OOS (2025-10-09..2026-12-16) to beat v0.1.38, v0.1.39, v0.1.40, and v0.1.41_capwt
            #   at 50w, 100w, and 10M account scales.
            {"strategy_id": "csi300_low_beta_buf_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "csi300_low_beta_buf"},
            {"strategy_id": "l3a_div_roe_trend_buf_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "l3a_div_roe_trend"},
            {"strategy_id": "zz1800_div_lowto_capwt_30d_v1", "version": "v1", "allocation": 0.30, "enabled": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            {"strategy_id": "zz800_core4_sqrtcap_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "csi300_cash_earnings_yield_buf_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi300_cash_yield_buf"},
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi500_micro_brar_gate"},
        ]
    if profile_id == "live_pure_equity_v0143":
        return [
            # Active 5-engine pure-equity candidate (v0.1.43, 90% stock + 10% cash, 100% card-cap compliant):
            # - Promotes csi500_micro_brar_gate_30d_v1 to 20% (verified 15%-25% sweet spot on 9Y PIT + FPE OOS 2025-10..2026-12).
            # - All 4 periodic sleeves emit tranche_divisor=1 (eliminating 50w/100w LOT_TOO_SMALL).
            {"strategy_id": "csi300_low_beta_buf_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "csi300_low_beta_buf"},
            {"strategy_id": "l3a_div_roe_trend_buf_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "l3a_div_roe_trend"},
            {"strategy_id": "zz1800_div_lowto_capwt_30d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "csi500_micro_brar_gate_30d_v1", "version": "v1", "allocation": 0.20, "enabled": True, "family_id": "csi500_micro_brar_gate"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            {"strategy_id": "zz800_core4_sqrtcap_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "csi300_cash_earnings_yield_buf_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi300_cash_yield_buf"},
        ]
    if profile_id == "live_pure_equity_v0141_capwt_cand":
        return [
            {"strategy_id": "zz800_core4_sqrtcap_30d_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "csi300_low_beta_buf_v1", "version": "v1", "allocation": 0.25, "enabled": True, "family_id": "csi300_low_beta_buf"},
            {"strategy_id": "csi500_ind_pv_val_20d_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "csi500_industry_neutral_pv_value"},
            {"strategy_id": "structure_repair_buf_v1", "version": "v1", "allocation": 0.15, "enabled": True, "family_id": "moneyflow_repair"},
            {"strategy_id": "sniper_panic_pcr_breadth_v1", "version": "v1", "allocation": 0.10, "enabled": True, "family_id": "sniper_panic_event"},
            {"strategy_id": "zz1800_div_lowto_capwt_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "lowfreq_capwt_core"},
            {"strategy_id": "dyn_c2c3_midcore_sqrtcap_30d_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "lowfreq_capwt_satellite"},
            {"strategy_id": "csi300_cash_earnings_yield_buf_v1", "version": "v1", "allocation": 0.0, "enabled": True, "observe_when_zero": True, "family_id": "csi300_cash_yield_buf"},
        ]
    if profile_id == "live_pure_equity_v0141_e8":
        return [
            # v0.1.41-A Pure-Equity + Engine 8 (6 active engines, 90% deployed + 10% cash, 0 ETF).
            # Red-team verified on real ZZ800 (zero-bfill + true MTM Engine 8):
            # 14M +13.92%, SR +1.422, MDD -5.42%, Calmar +2.25; OOS 2026-05..12 +1.49% (vs 40 +0.70%).
            {
                "strategy_id": "csi300_low_beta_buf_v1",
                "version": "v1",
                "allocation": 0.25,
                "enabled": True,
                "family_id": "csi300_low_beta_buf",
            },
            {
                "strategy_id": "csi300_cash_earnings_yield_buf_v1",
                "version": "v1",
                "allocation": 0.20,
                "enabled": True,
                "family_id": "csi300_cash_yield_buf",
            },
            {
                "strategy_id": "structure_repair_buf_v1",
                "version": "v1",
                "allocation": 0.15,
                "enabled": True,
                "family_id": "moneyflow_repair",
            },
            {
                "strategy_id": "csi500_ind_pv_val_20d_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "csi500_industry_neutral_pv_value",
            },
            {
                "strategy_id": "sniper_panic_pcr_breadth_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "sniper_panic_event",
            },
            {
                "strategy_id": "idx_rebal_semiannual_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "idx_rebal_semiannual",
            },
            # Shadow observer: track C2 without breaking 0-ETF pure-equity mandate
            {
                "strategy_id": "etf_us_overnight_panic_c2_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "etf_us_overnight_panic_c2",
            },
        ]
    if profile_id == "live_ortho_hybrid_v0141":
        return [
            # v0.1.41-B Orthogonal Hybrid (7 active engines, 90% deployed + 10% cash: 70% pure equity + 20% C2 ETF).
            # Red-team verified on real ZZ800 (zero-bfill + true MTM Engine 8 + C2 09:25 gap guard + MA60):
            # 14M +17.47%, SR +1.949, MDD -3.59%, Calmar +4.25; Bootstrap P(SR>40)=99.2%;
            # Pure OOS 2026-05..12 +3.49% (SR +0.798, vs 40 +0.70% / SR +0.170).
            {
                "strategy_id": "csi300_low_beta_buf_v1",
                "version": "v1",
                "allocation": 0.20,
                "enabled": True,
                "family_id": "csi300_low_beta_buf",
            },
            {
                "strategy_id": "etf_us_overnight_panic_c2_v1",
                "version": "v1",
                "allocation": 0.20,
                "enabled": True,
                "family_id": "etf_us_overnight_panic_c2",
            },
            {
                "strategy_id": "csi300_cash_earnings_yield_buf_v1",
                "version": "v1",
                "allocation": 0.15,
                "enabled": True,
                "family_id": "csi300_cash_yield_buf",
            },
            {
                "strategy_id": "structure_repair_buf_v1",
                "version": "v1",
                "allocation": 0.15,
                "enabled": True,
                "family_id": "moneyflow_repair",
            },
            {
                "strategy_id": "idx_rebal_semiannual_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "idx_rebal_semiannual",
            },
            {
                "strategy_id": "csi500_ind_pv_val_20d_v1",
                "version": "v1",
                "allocation": 0.05,
                "enabled": True,
                "family_id": "csi500_industry_neutral_pv_value",
            },
            {
                "strategy_id": "sniper_panic_pcr_breadth_v1",
                "version": "v1",
                "allocation": 0.05,
                "enabled": True,
                "family_id": "sniper_panic_event",
            },
        ]
    if profile_id == "live_pure_equity_v0140":
        return [
            # Active 5-engine pure-equity orthogonal core (v0.1.40-slim5, total 90% + 10% cash, NO ETF):
            # - De-duplicated via real ZZ800 correlation audit: removes redundant high-corr/high-turnover
            #   sleeves (true_sue_v1, val_lowvol_liquid_20d_v1, cgo_disposition_v1_d15, industry_composite)
            #   into 0% shadow observers while strictly obeying every existing strategy card cap.
            # - 50% CSI300 buffered large-cap anchor (25% low-beta + 25% cash-earnings-yield),
            #   15% CSI500 industry-neutral PV/value, 15% buffered structure repair, 10% panic sniper.
            # - Completely isolated from v0.1.38.2 (live_low_turnover_v1) and v0.1.39 (live_low_turnover_50w_v1).
            {
                "strategy_id": "csi300_low_beta_buf_v1",
                "version": "v1",
                "allocation": 0.25,
                "enabled": True,
                "family_id": "csi300_low_beta_buf",
            },
            {
                "strategy_id": "csi300_cash_earnings_yield_buf_v1",
                "version": "v1",
                "allocation": 0.25,
                "enabled": True,
                "family_id": "csi300_cash_yield_buf",
            },
            {
                "strategy_id": "csi500_ind_pv_val_20d_v1",
                "version": "v1",
                "allocation": 0.15,
                "enabled": True,
                "family_id": "csi500_industry_neutral_pv_value",
            },
            {
                "strategy_id": "structure_repair_buf_v1",
                "version": "v1",
                "allocation": 0.15,
                "enabled": True,
                "family_id": "moneyflow_repair",
            },
            {
                "strategy_id": "sniper_panic_pcr_breadth_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "sniper_panic_event",
            },
            # Shadow observers (weight=0): tracked for forward OOS without diluting live capital
            {
                "strategy_id": "true_sue_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "true_earnings_surprise",
            },
            {
                "strategy_id": "val_lowvol_liquid_20d_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "low_turnover_value_lowvol",
            },
            {
                "strategy_id": "cgo_disposition_v1_d15",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "behavioral_disposition",
            },
            {
                "strategy_id": "industry_composite_rotation_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "industry_composite",
            },
            {
                "strategy_id": "csi300_low_skew_buf_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "csi300_low_skew_buf",
            },
            {
                "strategy_id": "ind_neutral_quality_cashflow_20d_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "ind_neutral_quality_cashflow",
            },
            {
                "strategy_id": "ind_neutral_val_lowvol_20d_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "ind_neutral_value_lowvol",
            },
            {
                "strategy_id": "quality_cashflow_lowvol_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "fundamental_quality_cashflow",
            },
        ]
    if profile_id in {"live_low_turnover_v1", "live_low_turnover_50w_v1"}:
        return [
            # Active 10-engine diversified core (v0.1.39, total 70% + 30% cash):
            # - Every single sleeve capped at <=10% (4%-10%) and strictly within
            #   each strategy card's max_portfolio_weight cap.
            # - Replaced structure_repair_d15 with low-turnover rank-buffered
            #   structure_repair_buf_v1 (+15.4% vs -5.7%); removed negative-Sharpe
            #   drags panic_rebound_v1 and regime_timing_sleeve_v1.
            # - Spans 10 distinct economic families across value/low-vol, PCR/breadth
            #   sniper, SUE/PEAD, buffered structure repair, CSI500 PV/value,
            #   small-cap value/reversal, PEAD profit gap, industry rotation,
            #   macro continuous allocation, and behavioral CGO disposition.
            {
                "strategy_id": "val_lowvol_liquid_20d_v1",
                "version": "v1",
                "allocation": 0.10,
                "enabled": True,
                "family_id": "low_turnover_value_lowvol",
            },
            {
                "strategy_id": "sniper_panic_pcr_breadth_v1",
                "version": "v1",
                "allocation": 0.09,
                "enabled": True,
                "family_id": "sniper_panic_event",
            },
            {
                "strategy_id": "sue_pead_v1",
                "version": "v1",
                "allocation": 0.09,
                "enabled": True,
                "family_id": "earnings_surprise",
            },
            {
                "strategy_id": "structure_repair_buf_v1",
                "version": "v1",
                "allocation": 0.07,
                "enabled": True,
                "family_id": "moneyflow_repair",
            },
            {
                "strategy_id": "csi500_ind_pv_val_20d_v1",
                "version": "v1",
                "allocation": 0.07,
                "enabled": True,
                "family_id": "csi500_industry_neutral_pv_value",
            },
            {
                "strategy_id": "small_val_lowvol_rev_20d_v1",
                "version": "v1",
                "allocation": 0.07,
                "enabled": True,
                "family_id": "small_cap_low_turnover",
            },
            {
                "strategy_id": "pead_profit_gap_v1",
                "version": "v1",
                "allocation": 0.06,
                "enabled": True,
                "family_id": "pead_event",
            },
            {
                "strategy_id": "industry_composite_rotation_v1",
                "version": "v1",
                "allocation": 0.06,
                "enabled": True,
                "family_id": "industry_rotation",
            },
            {
                "strategy_id": "regime_continuous_allocation_v1",
                "version": "v1",
                "allocation": 0.05,
                "enabled": True,
                "family_id": "regime_timing",
            },
            {
                "strategy_id": "cgo_disposition_v1_d15",
                "version": "v1",
                "allocation": 0.04,
                "enabled": True,
                "family_id": "cgo_disposition",
            },
            # Long-term valuable shadow reserve (observe_when_zero=True):
            # Preserved and tracked daily for rotation/promotion across regimes.
            {
                "strategy_id": "ind_neutral_val_lowvol_20d_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "ind_neutral_value_lowvol",
            },
            {
                "strategy_id": "quality_cashflow_lowvol_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "quality_cashflow",
            },
            {
                # Right-side 120d linear trend momentum (passes Gate 3 & Gate 4).
                "strategy_id": "linear_trend_momentum_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "trend_momentum",
            },
            {
                "strategy_id": QCF_ID,
                "version": QCF_VERSION,
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": QCF_FAMILY,
            },
            {
                # PR #18 JoinQuant complement: simplified Piotroski F-score + low PB (+11.2%, Sh 0.35).
                "strategy_id": "piotroski_like_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "piotroski_value",
            },
            {
                # PR #18 JoinQuant complement: industry-relative PB (+8.8%, 2026 -2.9%, near-orthogonal).
                "strategy_id": "industry_relative_pb_v1",
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": "industry_relative_pb",
            },
        ]
    if profile_id == _ORTHO4_PROFILE:
        return [{
            "strategy_id": csi300_ortho4_alpha_buf.STRATEGY_ID,
            "version": csi300_ortho4_alpha_buf.STRATEGY_VERSION,
            "allocation": 0.0,
            "enabled": True,
            "observe_when_zero": True,
            "family_id": csi300_ortho4_alpha_buf.FAMILY,
        }]
    if profile_id == _ORTHO_TRACKS_PROFILE:
        return [
            {
                "strategy_id": csi300_defensive_ortho_buf.STRATEGY_ID,
                "version": csi300_defensive_ortho_buf.STRATEGY_VERSION,
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": csi300_defensive_ortho_buf.FAMILY,
            },
            {
                "strategy_id": csi500_pv_val_ortho_buf.STRATEGY_ID,
                "version": csi500_pv_val_ortho_buf.STRATEGY_VERSION,
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": csi500_pv_val_ortho_buf.FAMILY,
            },
        ]
    if profile_id == _L3A_PROFILE:
        return [{
            "strategy_id": l3a_div_roe_trend_buf.STRATEGY_ID,
            "version": l3a_div_roe_trend_buf.STRATEGY_VERSION,
            "allocation": 0.0,
            "enabled": True,
            "observe_when_zero": True,
            "family_id": l3a_div_roe_trend_buf.FAMILY,
        }]
    if profile_id == _JQ_COMPLEMENT_PROFILE:
        return [
            {
                "strategy_id": strategy_id,
                "version": "v1",
                "allocation": 0.0,
                "enabled": True,
                "observe_when_zero": True,
                "family_id": family_id,
            }
            for strategy_id, family_id in _JQ_COMPLEMENT_ROWS
        ]
    if profile_id != "unified_portfolio_v1":
        raise KeyError(f"unknown Python config preset: {profile_id}")
    rows = []
    for strategy_id, spec in build_registry(project_root).items():
        if strategy_id == QCF_ID or strategy_id in JOINQUANT_CANDIDATES:
            # Candidate paper only. Keep it out of the frozen FPE roster.
            continue
        disabled_reason = _UNIFIED_DISABLED.get(strategy_id)
        if disabled_reason is None and spec.metadata.get("evaluation_mode") == "factor_research":
            disabled_reason = "research_only"
        disabled = disabled_reason is not None
        rows.append({
            "strategy_id": strategy_id,
            "version": spec.version,
            "allocation": 0.0,
            "enabled": not disabled,
            "observe_when_zero": False,
            "disabled_reason": disabled_reason,
            "superseded_by": spec.metadata.get("superseded_by"),
            "family_id": str(spec.metadata.get("family") or "unclassified"),
        })
    return rows


def _mapping(profile_id: str, project_root: Path) -> dict[str, Any]:
    dropin = resolve_registered_profile(profile_id, project_root)
    if dropin is not None:
        return dropin
    research = profile_id == "v3_plus_csi300_research"
    independent = profile_id in _INDEPENDENT_PROFILES
    qcf_admission = profile_id == QCF_ADMISSION_PROFILE
    jq_complement = profile_id == _JQ_COMPLEMENT_PROFILE
    joinquant = profile_id in _JOINQUANT_PROFILES
    replay = (
        research or independent or qcf_admission or jq_complement or joinquant
        or profile_id == "paper_roster_v1" or profile_id in _RFSCORE_PROFILES
    )
    mode = "paper_replay" if replay else "paper_daily"
    run = {
        "run_id": profile_id,
        "start": (
            "2024-03-01"
            if profile_id in {"live_low_turnover_v1", "live_low_turnover_50w_v1", "live_pure_equity_v0140", "live_pure_equity_v0141_capwt_cand", "live_pure_equity_v0141_e8", "live_ortho_hybrid_v0141", "live_pure_equity_v0142", "live_pure_equity_v0143", "live_ortho_hybrid_v0143", "live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201", "live_spear_v0100", "live_spear_v0200", "live_spear_v0300", _JQ_COMPLEMENT_PROFILE}
            else "2021-01-01"
        ),
        "end": "2026-07-10" if profile_id == "paper_roster_v1" else None,
    }
    output_kind = "runs" if replay else "paper"
    execution = deepcopy(_EXECUTION)
    if research:
        run.update(start="2024-03-01", end="2026-12-07")
        execution.update(
            default_entry="next_open", scenarios=["next_open"],
            one_way_costs=[0.002, 0.004], primary_scenario="next_open_20bp_2pct",
        )
    if independent:
        run.update(start="2024-08-01")
        execution.update(
            default_entry="next_open", scenarios=["next_open"],
            one_way_costs=[0.0015, 0.003], primary_scenario="next_open_15bp_2pct",
            stop_loss_pct=0.0, trailing_stop_pct=0.0,
        )
    if jq_complement:
        # The source sleeves have no stop. Cost, participation and the
        # limit/ST/suspend blocks stay on the shared next-VWAP setting.
        execution["stop_loss_pct"] = 0.0
        execution["trailing_stop_pct"] = 0.0
        execution["block_star_board"] = False
    if profile_id in {"live_low_turnover_v1", "live_low_turnover_50w_v1", "live_pure_equity_v0140", "live_pure_equity_v0141_capwt_cand", "live_pure_equity_v0141_e8", "live_ortho_hybrid_v0141", "live_pure_equity_v0142", "live_pure_equity_v0143", "live_ortho_hybrid_v0143", "live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201", "live_spear_v0100", "live_spear_v0200", "live_spear_v0300"} or qcf_admission:
        execution["block_star_board"] = False
        execution["stop_loss_pct"] = 0.0
        execution["trailing_stop_pct"] = 0.0
    if qcf_admission:
        run.update(start="2024-03-01", end="2026-12-07")
        execution.update(one_way_costs=[0.002, 0.0025], primary_scenario="next_vwap_20bp_2pct")
    if joinquant:
        run.update(start="2026-01-05")
        execution.update(
            one_way_costs=[0.002, 0.0025], primary_scenario="next_vwap_20bp_2pct",
            stop_loss_pct=0.0, trailing_stop_pct=0.0,
        )
    if profile_id in {"live_pure_equity_v0141_capwt_cand", "live_pure_equity_v0142", "live_pure_equity_v0143", "live_ortho_hybrid_v0143"}:
        execution["min_commission_cny"] = 5.0
        if profile_id == "live_ortho_hybrid_v0143":
            execution["scenarios"] = ["next_vwap", "next_open"]
        portfolio_block: dict[str, Any] = {
            "capital_base_cny": 1_000_000,
            "risk_limits": {
                "max_total_weight": 0.90,
                "max_single_name_weight": 0.06,
                "max_industry_weight": 0.20,
                "min_position_notional_cny": 15_000.0,
                "min_order_notional_cny": 5_000.0,
            },
        }
    elif profile_id in {"live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201"}:
        execution["min_commission_cny"] = 5.0
        portfolio_block: dict[str, Any] = {
            "capital_base_cny": 1_000_000,
            "risk_limits": {
                "max_total_weight": 0.90,
                "max_single_name_weight": 0.06,
                "max_industry_weight": 0.25,
                "min_position_notional_cny": 15_000.0,
                "min_order_notional_cny": 5_000.0,
            },
        }
    elif profile_id in {"live_spear_v0100", "live_spear_v0200", "live_spear_v0300"}:
        execution["min_commission_cny"] = 5.0
        if profile_id in {"live_spear_v0200", "live_spear_v0300"}:
            execution.update(
                default_entry="next_open",
                scenarios=["next_open", "next_vwap"],
                primary_scenario="next_open_15bp_2pct",
            )
        else:
            execution["scenarios"] = ["next_vwap", "next_open"]
        portfolio_block: dict[str, Any] = {
            "capital_base_cny": 1_000_000,
            "risk_limits": {
                "max_total_weight": 1.00,
                "max_single_name_weight": 0.15,
                "max_industry_weight": 0.40,
                "min_position_notional_cny": 15_000.0,
                "min_order_notional_cny": 5_000.0,
            },
        }
    elif profile_id in {"live_pure_equity_v0140", "live_pure_equity_v0141_e8", "live_ortho_hybrid_v0141"}:
        execution["min_commission_cny"] = 5.0
        if profile_id == "live_ortho_hybrid_v0141":
            execution["scenarios"] = ["next_vwap", "next_open"]
        portfolio_block: dict[str, Any] = {
            "capital_base_cny": 1_000_000,
            "risk_limits": {
                "max_total_weight": 0.90,
                "max_single_name_weight": 0.05,
                "max_industry_weight": 0.25,
                "min_position_notional_cny": 15_000.0,
                "min_order_notional_cny": 5_000.0,
            },
        }
    elif profile_id == "live_low_turnover_50w_v1":
        execution["min_commission_cny"] = 5.0
        portfolio_block = {
            "capital_base_cny": 500_000,
            "risk_limits": {
                "max_total_weight": 0.80,
                "max_single_name_weight": 0.05,
                "max_industry_weight": 0.25,
                "min_position_notional_cny": 7_000.0,
                "min_order_notional_cny": 2_500.0,
            },
        }
    else:
        portfolio_block = {
            "capital_base_cny": 10_000_000,
            "risk_limits": (
                {"max_total_weight": 0.80, "max_single_name_weight": 0.05,
                 "max_industry_weight": 0.25}
                if profile_id in {"unified_portfolio_v1", "live_low_turnover_v1"}
                else {"max_total_weight": 1.0, "max_single_name_weight": 0.10}
            ),
        }
    return {
        "schema_version": "runtime_config/2.0",
        "mode": mode,
        "config_id": profile_id,
        "data": {"provider": os.environ.get("SAA_DATA_PROVIDER", "qdata"), "root": "data", "strict": True},
        "run": run,
        "strategies": _strategy_rows(profile_id, project_root),
        "periods": deepcopy(_PERIODS),
        "evaluation": {
            "sleeve_mode": "portfolio", "benchmark": "csi1000",
            "enable_cross_strategy_coordination": False,
        },
        "execution": execution,
        "admission": (
            {"forward_paper_book": (
                "var/short_alpha_review/paper/forward_paper_daily_v9_standalone_v1"
            )}
            if profile_id == "paper_roster_v1" else {}
        ),
        "portfolio": portfolio_block,
        "outputs": {
            "root": f"var/short_alpha_review/{output_kind}",
            "fingerprint_inputs": True,
        },
    }


def _activation_rules() -> dict[str, Any]:
    return {
        "e5c": {"current_production_eligible": False, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": True, "weight_multiplier": 1.2},
            "RISK_ON_CONCENTRATED": {"enabled": True, "weight_multiplier": 0.8},
            "NEUTRAL_ROTATION": {"enabled": True, "weight_multiplier": 1.0},
            "REPAIR_WINDOW": {"enabled": True, "weight_multiplier": 0.5},
            "STRESS": {"enabled": True, "weight_multiplier": 0.0},
            "RECESSION": {"enabled": True, "weight_multiplier": 0.0},
        }},
        "industry_heat": {"current_production_eligible": False, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": False, "weight_multiplier": 0.0},
            "RISK_ON_CONCENTRATED": {"enabled": False, "weight_multiplier": 0.0},
            "NEUTRAL_ROTATION": {"enabled": True, "weight_multiplier": 0.5},
            "REPAIR_WINDOW": {"enabled": True, "weight_multiplier": 0.8},
            "STRESS": {"enabled": False, "weight_multiplier": 0.0},
            "RECESSION": {"enabled": False, "weight_multiplier": 0.0},
        }},
        "moneyflow_repair": {"current_production_eligible": False, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": False, "weight_multiplier": 0.0},
            "RISK_ON_CONCENTRATED": {"enabled": True, "weight_multiplier": 0.8},
            "NEUTRAL_ROTATION": {"enabled": True, "weight_multiplier": 1.0},
            "REPAIR_WINDOW": {"enabled": True, "weight_multiplier": 1.0},
            "STRESS": {"enabled": True, "weight_multiplier": 0.0},
            "RECESSION": {"enabled": True, "weight_multiplier": 0.0},
        }},
        "lhb_overlay": {"current_production_eligible": False, "rules": {
            "RISK_ON_DIFFUSION": {"enabled": False, "weight_multiplier": 0.0},
            "RISK_ON_CONCENTRATED": {"enabled": False, "weight_multiplier": 0.0},
            "NEUTRAL_ROTATION": {"enabled": True, "weight_multiplier": 0.5},
            "REPAIR_WINDOW": {"enabled": True, "weight_multiplier": 1.0},
            "STRESS": {"enabled": False, "weight_multiplier": 0.0},
            "RECESSION": {"enabled": False, "weight_multiplier": 0.0},
        }},
        **{
            sid: {"current_production_eligible": False, "rules": {
                "RISK_ON_DIFFUSION": {"enabled": True, "weight_multiplier": 1.0},
                "RISK_ON_CONCENTRATED": {"enabled": True, "weight_multiplier": 0.5},
                "NEUTRAL_ROTATION": {"enabled": True, "weight_multiplier": 0.5},
                "REPAIR_WINDOW": {"enabled": False, "weight_multiplier": 0.0},
                "STRESS": {"enabled": False, "weight_multiplier": 0.0},
                "RECESSION": {"enabled": False, "weight_multiplier": 0.0},
            }}
            for sid in (
                "limit_up_continuation_v1",
                "limit_up_leader_v1",
                "limit_up_leader_gated_v1",
                "broken_board_reversal_v1",
                "board_reject_rebound_v1",
                "first_board_low_open_v1",
            )
        },
    }


_POLICIES = {
    "forward_holdout_v1": {
        "schema_version": "strategy_activation/2.0",
        "policy_version": "research_four_strategy_forward_holdout_v1",
        "default_action": "disabled",
        "policy_frozen_before": "2026-07-18",
        "evidence_class": "forward_holdout_candidate",
        "strategies": _activation_rules(),
    },
    "research_four_strategy_v1": {
        "schema_version": "strategy_activation/2.0",
        "policy_version": "research_four_strategy_v1_counterfactual",
        "default_action": "disabled",
        "policy_frozen_before": None,
        "evidence_class": "research_counterfactual",
        "strategies": _activation_rules(),
    },
}

_DECISIONS = {
    "formal_promotion_v1": {
        "schema_version": "formal_promotion_decisions/2.0",
        "profile": "forward_paper_daily_v9",
        "decision_date": "2026-08-14",
        "scope": "FORWARD_PAPER_ONLY",
        "broker_live_eligible": False,
        "max_total_active_allocation": 0.10,
        "decisions": {
            "micro_cap_core_v2": {"run_state": "ACTIVE", "enabled": True, "allocation": 0.10,
                                  "reason": "positive_lockbox_but_negative_validation"},
            "industry_heat": {"run_state": "SHADOW", "enabled": True, "observe_when_zero": True, "allocation": 0.0,
                              "reason": "negative_validation_and_50bp_failure"},
            "pead_profit_gap_v1": {"run_state": "SHADOW", "enabled": True, "observe_when_zero": True, "allocation": 0.0,
                                   "reason": "low_utilization_and_negative_validation"},
        },
        "production_gate": {
            "min_complete_forward_sessions": 60,
            "require_no_open_data_incident": True,
            "require_revalidation_after_forward_window": True,
        },
    },
}


class ConfigCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions.config"
    version = "2.0.0"

    @staticmethod
    def profile_ids() -> tuple[str, ...]:
        return (
            "paper_roster_v1", "unified_portfolio_v1",
            "forward_paper_daily_v9", "live_low_turnover_v1", "live_low_turnover_50w_v1", "live_pure_equity_v0140", "live_pure_equity_v0141_capwt_cand", "live_pure_equity_v0141_e8", "live_ortho_hybrid_v0141", "live_pure_equity_v0142", "live_pure_equity_v0143", "live_ortho_hybrid_v0143", "live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201", "live_spear_v0100", "live_spear_v0200", "live_spear_v0300",
            "v3_plus_csi300_research",
            _ORTHO4_PROFILE,
            _ORTHO_TRACKS_PROFILE,
            _L3A_PROFILE,
            _JQ_COMPLEMENT_PROFILE,
            QCF_ADMISSION_PROFILE,
            *_RFSCORE_PROFILES,
            *_INDEPENDENT_PROFILES,
            *_JOINQUANT_PROFILES,
            *tuple(pid for pid in registered_profile_ids()),
        )

    @staticmethod
    def run_config(profile_id: str, *, project_root: Path) -> RunConfig:
        return config_from_mapping(_mapping(profile_id, project_root), project_root=project_root)

    @staticmethod
    def policy(policy_id: str) -> dict[str, Any]:
        try:
            return deepcopy(_POLICIES[policy_id])
        except KeyError as exc:
            raise KeyError(f"unknown Python policy preset: {policy_id}") from exc

    @staticmethod
    def decision(decision_id: str) -> dict[str, Any]:
        try:
            return deepcopy(_DECISIONS[decision_id])
        except KeyError as exc:
            raise KeyError(f"unknown Python decision preset: {decision_id}") from exc

    @staticmethod
    def legacy_profile_id(name: str, sha256: str | None = None) -> str | None:
        del sha256
        return {
            "paper_roster_v1.yaml": "paper_roster_v1",
            "forward_paper_daily_v9.yaml": "forward_paper_daily_v9",
            "forward_paper_candidates_v3.yaml": "unified_portfolio_v1",
            "unified_portfolio_v1.yaml": "unified_portfolio_v1",
        }.get(Path(name).name)


plugin = ConfigCatalog()


__all__ = ["ConfigCatalog", "plugin"]
