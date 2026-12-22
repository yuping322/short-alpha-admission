"""Concrete strategy implementations owned by the extension project."""
# ruff: noqa: F401,F403

from .e5c import build_e5c, VARIANTS
from .industry_heat_regime import build_industry_heat_regime
from .industry_heat_enhanced import build_industry_heat_enhanced, build_industry_heat_v3_plus, build_industry_heat_v4
from .lhb import *
from .moneyflow import *
from .pure_small_mv import build_pure_small_mv
from .small_cap_enhanced import build_small_cap_enhanced
from .small_cap_div_lowvol import build_small_cap_div_lowvol
from .f7_f15_resonance import build_f7_f15_resonance, build_f7_f15_resonance_v8
from .zhihu_gdhs_small_cap import build_zhihu_gdhs_small_cap
from .small_cap_momentum import build_small_cap_momentum
from .zhihu_momentum_fusion import build_zhihu_momentum_fusion
from .gdhs_quality_fusion import build_gdhs_quality_fusion
from .rolling_ic_fusion import build_rolling_ic_fusion
from .small_cap_fusion import build_small_cap_fusion
from .small_cap_quality_flow_fusion import build_small_cap_quality_flow_fusion
from .cgo_disposition import build_cgo_disposition
from .pv_short_cycle import build_pv_short_cycle
from .micro_cap_core import build_micro_cap_core, build_micro_cap_core_v2, build_micro_cap_core_v3
from .s5_top2pct import build_s5_top2pct
from .limit_up_continuation import build_limit_up_continuation
from .broken_board_reversal import build_broken_board_reversal
from .lhb_cross_sectional import build_lhb_cross_sectional
from .c7_regime_adaptive import build_c7_regime_adaptive
from .cascade_sleeve import build_cascade_sleeve
from .panic_rebound import build_panic_rebound
from .oversold_rebound import build_oversold_rebound
from .ma_consolidation_breakout import build_ma_consolidation_breakout
from .linear_trend_momentum import build_linear_trend_momentum
from .first_board_low_open import build_first_board_low_open
from .limit_up_leader import build_limit_up_leader
from .board_reject_rebound import build_board_reject_rebound
from .pead_profit_gap import build_pead_profit_gap
from .max_lottery_demand import build_max_lottery_demand
from .st_risk_filter import chronic_loss_risk_mask
from .industry_reversal import build_industry_reversal
from .industry_composite_rotation import build_industry_composite_rotation
from .sue_pead import build_sue_pead
from .regime_timing_sleeve import build_regime_timing_sleeve
from .industry_breadth_rotation import build_industry_breadth_rotation
from .true_sue import build_true_sue
from .quality_cashflow_lowvol import build_quality_cashflow_lowvol
from .regime_continuous_allocation import build_regime_continuous_allocation
from .low_turnover_core import (
    build_ind_neutral_val_lowvol_20d,
    build_small_val_lowvol_rev_20d,
    build_val_lowvol_liquid_20d,
)
from .sniper_panic_pcr_breadth import build_sniper_panic_pcr_breadth
from .csi500_ind_pv_val import build_csi500_ind_pv_val_20d
from . import (
    breadth_gated_small_cap,
    csi300_low_turnover,
    gross_profitability,
    hs300_temperature_switch,
    industry_session_split,
    size_style_switch,
)
from .industry_session_split import build_industry_session_split
from .breadth_gated_small_cap import build_breadth_gated_small_cap
from .gross_profitability import build_gross_profitability
from .hs300_temperature_switch import build_hs300_temperature_switch
from .size_style_switch import build_size_style_switch
from .csi300_low_turnover import build_csi300_low_turnover
from .csi300_ortho4_alpha_buf import build_csi300_ortho4_alpha_buf
from .csi300_defensive_ortho_buf import build_csi300_defensive_ortho_buf
from .csi500_pv_val_ortho_buf import build_csi500_pv_val_ortho_buf
from .l3a_div_roe_trend_buf import build_l3a_div_roe_trend_buf
from .high_attack_spear import build_spear_ps_mainline_attack, build_spear_dualcore_allattack
from .jq_more import (
    build_cash_earnings_yield,
    build_csi300_cash_earnings_yield,
    build_csi300_low_beta,
    build_csi300_low_ivol,
    build_csi300_low_skew,
    build_csi300_mega10,
    build_csi300_rel_reversal_20d,
    build_csi300_rel_reversal_60d,
    build_industry_relative_pb,
    build_piotroski_like,
)
from .small_cap_pv_gdhs_v2 import build_small_cap_pv_gdhs_v2

from .defensive_crowding_filter import apply_defensive_crowding_filter, compute_crowding_risk_panel

from .lowfreq_capwt_core import (
    build_dyn_c2c3_midcore_sqrtcap_30d,
    build_zz1800_div_lowto_capwt_30d,
    build_zz800_core4_sqrtcap_30d,
)
from .idx_rebal_semiannual import build_idx_rebal_semiannual
from .etf_us_overnight_panic_c2 import build_etf_us_overnight_panic_c2
from .alpha_governor_fortress_v8_lite import build_alpha_governor_fortress_v8_lite
from .alpha_governor_multiasset_3sleeve_v8_lite import (
    build_alpha_governor_multiasset_3sleeve_v8_lite,
    build_three_sleeve_ma60_targets_lite,
    compute_three_sleeve_weights_frame_lite,
    simulate_three_sleeve_ma60_lite,
)

from .alpha_governor_fortress_v8 import build_alpha_governor_fortress_v8
from .alpha_governor_multiasset_3sleeve_v8 import (
    build_alpha_governor_multiasset_3sleeve_v8,
    build_three_sleeve_ma60_targets,
    simulate_three_sleeve_ma60,
)
from .csi500_micro_brar_gate_30d import build_csi500_micro_brar_gate_30d
from .alpha_governor_cluster_v9 import build_alpha_governor_cluster_v9
from .stratified_multifactor_v8b import build_stratified_multifactor_v8b
from .alpha_governor_v101_hybrid import build_alpha_governor_v101_hybrid

from .right_trend_quality_mom_20d import build_right_trend_quality_mom_20d
