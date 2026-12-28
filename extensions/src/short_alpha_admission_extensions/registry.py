from __future__ import annotations

from dataclasses import replace
import hashlib
import inspect
from pathlib import Path
from typing import Any

import pandas as pd
from short_alpha_admission.config.card_loader import load_card

from short_alpha_admission.contracts.strategy import StrategyBuilder, StrategySpec
from short_alpha_admission.plugins.resources import extension_resources_root


PLUGIN_DISTRIBUTION = "short-alpha-admission-extensions"
PLUGIN_VERSION = "0.1.1"


def _source_hash(project_root: Path) -> str:
    del project_root
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix not in {".py", ".yaml", ".yml", ".json"}:
            continue
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()

from .strategies import (
    build_e5c,
    build_industry_heat_regime,
    build_lhb_overlay_variants,
    build_lhb_enhancement_variants,
    build_lhb_inst_buy_top30,
    build_lhb_inst_buy_neglect_hi,
    build_lhb_inst_buy_neglect_hi_variants,
    build_lhb_best_reasons_neglect_hi,
    build_lhb_s_grade_neglect_hi,
    build_lhb_s_grade,
    build_lhb_net_buy_pos_neglect_hi,
    build_lhb_gap_controlled_5pct,
    build_lhb_inst_buy_pos,
    build_lhb_net_buy_ratio_10,
    build_lhb_union,
    build_industry_heat_enhanced,
    build_industry_heat_v3_plus,
    build_industry_heat_v4,
    build_lhb_overlay, build_lhb_enhancement,
    build_moneyflow_repair,
    build_structure_repair,
    build_structure_repair_buffered,
    build_moneyflow_confirm,
    build_flow_netmf_tech,
    build_flow_calm_flow_turn,
    build_f7_f15_resonance,
    build_f7_f15_resonance_v8,
   build_zhihu_gdhs_small_cap,
   build_zhihu_momentum_fusion,
   build_pure_small_mv,
    build_small_cap_enhanced,
    build_small_cap_div_lowvol,
    build_small_cap_momentum,
   build_gdhs_quality_fusion,
   build_rolling_ic_fusion,
   build_small_cap_fusion,
   build_small_cap_quality_flow_fusion,
   build_cgo_disposition,
   build_pv_short_cycle,
   build_micro_cap_core,
   build_micro_cap_core_v2,
    build_micro_cap_core_v3,
    build_small_cap_pv_gdhs_v2,
    build_zz800_core4_sqrtcap_30d,
    build_zz1800_div_lowto_capwt_30d,
    build_dyn_c2c3_midcore_sqrtcap_30d,
    build_idx_rebal_semiannual,
    build_etf_us_overnight_panic_c2,
    build_csi500_micro_brar_gate_30d,
    build_alpha_governor_fortress_v8_lite,
    build_alpha_governor_multiasset_3sleeve_v8_lite,
    build_alpha_governor_fortress_v8,
    build_alpha_governor_multiasset_3sleeve_v8,
    build_alpha_governor_cluster_v9,
    build_stratified_multifactor_v8b,
    build_alpha_governor_v101_hybrid,
    build_right_trend_quality_mom_20d,
   build_s5_top2pct,
   build_limit_up_continuation,
   build_broken_board_reversal,
   build_lhb_cross_sectional,
   build_c7_regime_adaptive,
   build_cascade_sleeve,
   build_panic_rebound,
   build_oversold_rebound,
   build_ma_consolidation_breakout,
   build_linear_trend_momentum,
   build_first_board_low_open,
   build_limit_up_leader,
   build_board_reject_rebound,
   build_pead_profit_gap,
   build_max_lottery_demand,
   build_industry_reversal,
   build_industry_composite_rotation,
   build_sue_pead,
   build_regime_timing_sleeve,
   build_industry_breadth_rotation,
   build_true_sue,
   build_quality_cashflow_lowvol,
   build_regime_continuous_allocation,
   build_val_lowvol_liquid_20d,
   build_ind_neutral_val_lowvol_20d,
   build_small_val_lowvol_rev_20d,
   build_sniper_panic_pcr_breadth,
   build_csi500_ind_pv_val_20d,
   build_industry_session_split,
   build_breadth_gated_small_cap,
   build_gross_profitability,
   build_hs300_temperature_switch,
   build_size_style_switch,
   build_csi300_low_turnover,
   build_csi300_ortho4_alpha_buf,
   build_csi300_defensive_ortho_buf,
   build_csi500_pv_val_ortho_buf,
   build_l3a_div_roe_trend_buf,
)
from .strategies import (
    breadth_gated_small_cap,
    csi300_low_turnover,
    csi300_ortho4_alpha_buf,
    csi300_defensive_ortho_buf,
    csi500_pv_val_ortho_buf,
    lowfreq_capwt_core,
    l3a_div_roe_trend_buf,
    high_attack_spear,
    gross_profitability,
    hs300_temperature_switch,
    csi300_buffered,
    industry_session_split,
    jq_more,
    size_style_switch,
    alpha_governor_fortress_v8,
    alpha_governor_multiasset_3sleeve_v8,
    alpha_governor_cluster_v9,
    alpha_governor_v101_hybrid,
    right_trend_quality_mom_20d,
    stratified_multifactor_v8b,
)
from .strategies.ind_neutral_quality_cashflow_20d import (
    DEFAULT_HOLD_DAYS as QCF_HOLD_DAYS,
    FAMILY as QCF_FAMILY,
    STRATEGY_ID as QCF_ID,
    STRATEGY_VERSION as QCF_VERSION,
    build_ind_neutral_quality_cashflow_20d,
)
from .strategies.v3_plus_csi300 import (
    HORIZON as V3_PLUS_HORIZON,
    STRATEGY_ID as V3_PLUS_ID,
    VERSION as V3_PLUS_VERSION,
    build_v3_plus_csi300,
)
from .strategies import rfscore7_pb10
from .strategies.independent_research import STRATEGIES as INDEPENDENT_STRATEGIES, build_research_candidate
from .strategies.joinquant_research import CANDIDATES as JOINQUANT_CANDIDATES, HOLD as JOINQUANT_HOLD
from .strategies.rfscore7_overlays import OVERLAY_IDS, entry_quotes
from .strategies.moneyflow import (
    STRATEGY_VERSION as MONEYFLOW_VERSION,
    STRUCTURE_VERSION,
    MONEYFLOW_CONFIRM_VERSION,
    FLOW_NETMF_TECH_VERSION,
    FLOW_CALM_FLOW_TURN_VERSION,
)

from .strategies.f7_f15_resonance import (
    STRATEGY_VERSION as F7F15_VERSION,
    V8_VERSION as F7F15_V8_VERSION,
)


def _adapt(fn: StrategyBuilder, **fixed_kwargs: Any) -> StrategyBuilder:
    """Adapt a strategies.build_xxx function to the registry Builder protocol.

    Fixed kwargs (e.g. variant="multi_vote_any_two") are bound at adaptation
    time; kwargs passed by the caller later override the fixed values.
    Supports both ``(root, start, end, *, data_provider, ...)`` and
    rootless ``(start, end, *, data_provider, ...)`` strategy builders.
    """
    params = list(inspect.signature(fn).parameters.values())
    accepts_root = bool(
        params
        and (
            params[0].kind == inspect.Parameter.VAR_POSITIONAL
            or params[0].name in {"root", "project_root"}
        )
    )

    def _builder(
        root: Path,
        start: str,
        end: str | None,
        *,
        data_provider,
        **kwargs,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        merged = {**fixed_kwargs, **kwargs}
        if accepts_root:
            return fn(root, start, end, data_provider=data_provider, **merged)
        return fn(start, end, data_provider=data_provider, **merged)

    _builder.__name__ = f"_adapt_{getattr(fn, '__name__', 'unknown')}"
    return _builder


def _build_micro_brar(root: Path, start: str, end: str | None, *, data_provider, **kwargs):
    """The direct Micro-BRAR API takes dates only and reads through the provider."""
    return build_csi500_micro_brar_gate_30d(start, end, data_provider=data_provider, **kwargs)




def _build_right_trend_spear_top8_10d(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Concentrated Top-8 / 10d high-attack spear variant of right_trend_quality_mom_20d."""
    merged = {
        "top_n": 8,
        "exit_rank": 16,
        "rebalance_sessions": 10,
        "max_single_weight": 0.15,
        "max_industry_weight": 0.40,
        **kwargs,
    }
    signals, obs = build_right_trend_quality_mom_20d(root, start, end, data_provider=data_provider, **merged)
    if not signals.empty:
        signals = signals.copy()
        signals["strategy_id"] = "right_trend_spear_top8_10d_v1"
    if not obs.empty:
        obs = obs.copy()
        if "strategy_id" in obs.columns:
            obs["strategy_id"] = "right_trend_spear_top8_10d_v1"
    return signals, obs


def _build_e5c(root: Path, start: str, end: str | None, *, data_provider, **kwargs) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the frozen E5c forward baseline with executable Top-30 sizing.

    Uses ``variant="e5c"`` so that ``_resolve_regime_variant`` selects the
    per-regime optimal variant dynamically.  Industry neutralisation is active
    (both factor-level and portfolio-level) via ``enforce_industry=True``.
    """
    signals, obs = build_e5c(root, start, end, data_provider=data_provider,
                              variant="e5c",
                              top_n=30,
                              capacity_adaptation=True,
                              enforce_industry=True,
                              evaluation_mode="portfolio_candidate",
                              regime_map=kwargs.get("regime_map"))
    if not signals.empty:
        signals = signals.copy()
        signals["strategy_id"] = "e5c"
        signals["strategy_version"] = "d10_v2_top30"
    if not obs.empty:
        obs = obs.copy()
        obs["strategy_version"] = "d10_v2_top30"
    return signals, obs


def _build_industry_heat_v2(root: Path, start: str, end: str | None, *, data_provider, **kwargs) -> tuple[pd.DataFrame, pd.DataFrame]:
    signals, obs = build_industry_heat_enhanced(root, start, end, data_provider=data_provider)
    if not signals.empty:
        signals = signals.copy()
        signals["strategy_id"] = "industry_heat_v2"
        signals["strategy_version"] = "tradable_diffusion_v2"
    if not obs.empty:
        obs = obs.copy()
        obs["strategy_id"] = "industry_heat_v2"
    return signals, obs


def _build_industry_heat_v3(root: Path, start: str, end: str | None, *, data_provider, **kwargs) -> tuple[pd.DataFrame, pd.DataFrame]:
    signals, obs = build_industry_heat_enhanced(root, start, end, data_provider=data_provider)
    if not signals.empty:
        signals = signals.copy()
        signals["strategy_id"] = "industry_heat_v3"
        signals["strategy_version"] = "tradable_diffusion_v3"
    if not obs.empty:
        obs = obs.copy()
        obs["strategy_id"] = "industry_heat_v3"
    return signals, obs


def _build_industry_heat_v4(root: Path, start: str, end: str | None, *, data_provider, **kwargs) -> tuple[pd.DataFrame, pd.DataFrame]:
    signals, obs = build_industry_heat_v4(root, start, end, data_provider=data_provider)
    if not signals.empty:
        signals = signals.copy()
        signals["strategy_id"] = "industry_heat_v4"
    if not obs.empty:
        obs = obs.copy()
        obs["strategy_id"] = "industry_heat_v4"
    return signals, obs


def _make_e5c_variant_builder(variant: str, *, evaluation_mode: str = "factor_research"):
    """Create a builder for a specific E5c variant."""
    def _builder(
        root: Path, start: str, end: str | None, *, data_provider,
        capacity_adaptation: bool = True,
        enforce_industry: bool = True,
        regime_map: dict[str, str] | None = None,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        signals, obs = build_e5c(root, start, end, data_provider=data_provider,
                                  variant=variant,
                                  top_n=30,
                                  capacity_adaptation=capacity_adaptation,
                                  regime_map=regime_map,
                                  enforce_industry=enforce_industry,
                                  evaluation_mode=evaluation_mode)
        if not signals.empty:
            signals = signals.copy()
            signals["strategy_id"] = f"e5c_{variant}"
            signals["strategy_version"] = f"d10_{variant}"
        if not obs.empty:
            obs = obs.copy()
            obs["strategy_id"] = f"e5c_{variant}"
            obs["strategy_version"] = f"d10_{variant}"
        return signals, obs
    _builder.__name__ = f"_build_e5c_variant_{variant}"
    return _builder

def _card_root(project_root: Path) -> Path:
    return extension_resources_root() / "strategy_cards"


def build_registry(project_root: Path) -> dict[str, StrategySpec]:
    cards = _card_root(project_root)
    registry = {
        "e5c": StrategySpec(
            strategy_id="e5c", version="d10_v2_top30", builder=_build_e5c,
            card_path=cards / "e5c.yaml", role="Core", default_weight=0.35,
            entry_model="next_vwap", hold_days=10,
            metadata={"source_quality": "local_artifact", "family": "e5c", "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
        ),
        "industry_heat": StrategySpec(
            strategy_id="industry_heat", version="tradable_diffusion_v1r1",
            builder=_adapt(build_industry_heat_regime),
            card_path=cards / "industry_heat_tradable_diffusion.yaml", role="Window",
            default_weight=0.25, entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "industry_heat", "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
        ),
        "industry_heat_v2": StrategySpec(
            strategy_id="industry_heat_v2", version="tradable_diffusion_v2",
            builder=_build_industry_heat_v2,
            card_path=cards / "industry_heat_tradable_diffusion_v2.yaml", role="Window",
            default_weight=0.0, entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "industry_heat", "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
        ),
        "industry_heat_v3": StrategySpec(
            strategy_id="industry_heat_v3", version="tradable_diffusion_v3",
            builder=_build_industry_heat_v3,
            card_path=cards / "industry_heat_tradable_diffusion_v3.yaml", role="Window",
            default_weight=0.0, entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "industry_heat", "known_at_policy": "T_after_close",
                      "research_evidence": "Corrected backtest Sharpe 1.75 net (2024-01 to 2026-06, CSI1000, 15bps rt cost). No variant beats the simple baseline."},
            uses_market_data_provider=True,
        ),
        "industry_heat_v4": StrategySpec(
            strategy_id="industry_heat_v4", version="tradable_diffusion_v4",
            builder=_build_industry_heat_v4,
            card_path=cards / "industry_heat_tradable_diffusion_v4.yaml", role="Window",
            default_weight=0.0, entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "industry_heat", "known_at_policy": "T_after_close",
                      "research_evidence": "Regime-gate + moneyflow + resid_mom v4 (2024-01 to 2026-06). Sharpe 0.45 net, 458 signal days/601, total return +18.9%. Superior short-window stability (Sharpe 0.65 in 2025H1 vs baseline -5.4)."},
            uses_market_data_provider=True,
        ),
        "lhb_overlay": StrategySpec(
            strategy_id="lhb_overlay", version="vendor_event_v1", builder=_adapt(build_lhb_overlay, variant="multi_vote_any_two"),
            card_path=cards / "lhb_overlay.yaml", role="Overlay", default_weight=0.05,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_overlay", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_enhancement": StrategySpec(
            strategy_id="lhb_enhancement", version="vendor_event_v1", builder=_adapt(build_lhb_enhancement, variant="s_grade"),
            card_path=cards / "lhb_enhancement.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_enhancement", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp", "overlay_semantics": "multiplicative"},
            uses_market_data_provider=True,
        ),

        "lhb_overlay_variants": StrategySpec(
            strategy_id="lhb_overlay_variants", version="vendor_event_v2", builder=_adapt(build_lhb_overlay_variants),
            card_path=cards / "lhb_overlay_variants.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_overlay", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_union": StrategySpec(
            strategy_id="lhb_union", version="vendor_event_v2", builder=_adapt(build_lhb_union),
            card_path=cards / "lhb_union.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_overlay", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_enhancement_variants": StrategySpec(
            strategy_id="lhb_enhancement_variants", version="vendor_event_v2", builder=_adapt(build_lhb_enhancement_variants),
            card_path=cards / "lhb_enhancement_variants.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_enhancement", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp", "overlay_semantics": "multiplicative"},
            uses_market_data_provider=True,
        ),
        "lhb_inst_buy_top30": StrategySpec(
            strategy_id="lhb_inst_buy_top30", version="vendor_event_v1", builder=_adapt(build_lhb_inst_buy_top30),
            card_path=cards / "lhb_inst_buy_top30.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_inst_buy_neglect_hi": StrategySpec(
            strategy_id="lhb_inst_buy_neglect_hi", version="vendor_event_v1", builder=_adapt(build_lhb_inst_buy_neglect_hi),
            card_path=cards / "lhb_inst_buy_neglect_hi.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_inst_buy_neglect_hi_variants": StrategySpec(
            strategy_id="lhb_inst_buy_neglect_hi_variants", version="vendor_event_v2", builder=_adapt(build_lhb_inst_buy_neglect_hi_variants),
            card_path=cards / "lhb_inst_buy_neglect_hi_variants.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_best_reasons_neglect_hi": StrategySpec(
            strategy_id="lhb_best_reasons_neglect_hi", version="vendor_event_v1", builder=_adapt(build_lhb_best_reasons_neglect_hi),
            card_path=cards / "lhb_best_reasons_neglect_hi.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_s_grade_neglect_hi": StrategySpec(
            strategy_id="lhb_s_grade_neglect_hi", version="vendor_event_v1", builder=_adapt(build_lhb_s_grade_neglect_hi),
            card_path=cards / "lhb_s_grade_neglect_hi.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_s_grade": StrategySpec(
            strategy_id="lhb_s_grade", version="vendor_event_v1", builder=_adapt(build_lhb_s_grade),
            card_path=cards / "lhb_s_grade.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_enhancement", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp", "overlay_semantics": "multiplicative"},
            uses_market_data_provider=True,
        ),
        "lhb_net_buy_pos_neglect_hi": StrategySpec(
            strategy_id="lhb_net_buy_pos_neglect_hi", version="vendor_event_v1", builder=_adapt(build_lhb_net_buy_pos_neglect_hi),
            card_path=cards / "lhb_net_buy_pos_neglect_hi.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_gap_controlled_5pct": StrategySpec(
            strategy_id="lhb_gap_controlled_5pct", version="vendor_event_v1", builder=_adapt(build_lhb_gap_controlled_5pct),
            card_path=cards / "lhb_gap_controlled_5pct.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_inst_buy_pos": StrategySpec(
            strategy_id="lhb_inst_buy_pos", version="vendor_event_v1", builder=_adapt(build_lhb_inst_buy_pos),
            card_path=cards / "lhb_inst_buy_pos.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),
        "lhb_net_buy_ratio_10": StrategySpec(
            strategy_id="lhb_net_buy_ratio_10", version="vendor_event_v1", builder=_adapt(build_lhb_net_buy_ratio_10),
            card_path=cards / "lhb_net_buy_ratio_10.yaml", role="Overlay", default_weight=0.0,
            entry_model="next_vwap", hold_days=3,
            metadata={"source_quality": "local_contract_v1", "family": "lhb_inst_buy", "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp"},
            uses_market_data_provider=True,
        ),

        "moneyflow_repair": StrategySpec(
            strategy_id="moneyflow_repair", version=MONEYFLOW_VERSION, builder=_adapt(build_moneyflow_repair),
            card_path=cards / "moneyflow_repair.yaml", role="Window", default_weight=0.0,
            entry_model="next_vwap", hold_days=5,
            metadata={"source_quality": "local_contract_v1", "family": "moneyflow_repair", "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
        ),
        "structure_repair": StrategySpec(
            strategy_id="structure_repair", version=STRUCTURE_VERSION, builder=_adapt(build_structure_repair),
            card_path=cards / "structure_repair.yaml", role="Core", default_weight=0.18,
            entry_model="next_vwap", hold_days=5,
            metadata={
                "source_quality": "local_contract_v1", "family": "moneyflow_repair",
                "known_at_policy": "T_after_close",
                "research_evidence": "structure_stable_value_turn Rank IC 0.093, Sharpe 2.23, Turnover 0.048",
            },
            uses_market_data_provider=True,
        ),
        "moneyflow_confirm": StrategySpec(
            strategy_id="moneyflow_confirm", version=MONEYFLOW_CONFIRM_VERSION, builder=_adapt(build_moneyflow_confirm),
            card_path=cards / "moneyflow_confirm.yaml", role="Overlay", default_weight=0.03,
            entry_model="next_vwap", hold_days=5,
            metadata={
                "source_quality": "local_contract_v1", "family": "moneyflow_family",
                "known_at_policy": "T_after_close",
                "research_evidence": "moneyflow_only Rank IC 0.005, Sharpe -0.024 — overlay only, not standalone",
            },
            uses_market_data_provider=True,
        ),
        "flow_netmf_tech": StrategySpec(
            strategy_id="flow_netmf_tech", version=FLOW_NETMF_TECH_VERSION, builder=_adapt(build_flow_netmf_tech),
            card_path=cards / "flow_netmf_tech.yaml", role="Window", default_weight=0.04,
            entry_model="next_vwap", hold_days=5,
            metadata={
                "source_quality": "local_contract_v1", "family": "moneyflow_family",
                "known_at_policy": "T_after_close",
                "research_evidence": "flow_netmf_tech Rank IC 0.051, Sharpe 2.26, Turnover 0.131 — offensive",
            },
            uses_market_data_provider=True,
        ),
       "flow_calm_flow_turn": StrategySpec(
           strategy_id="flow_calm_flow_turn", version=FLOW_CALM_FLOW_TURN_VERSION, builder=_adapt(build_flow_calm_flow_turn),
            card_path=cards / "flow_calm_flow_turn.yaml", role="Window", default_weight=0.05,
           entry_model="next_vwap", hold_days=5,
           metadata={
               "source_quality": "local_contract_v1", "family": "moneyflow_family",
               "known_at_policy": "T_after_close",
                "research_evidence": "flow_calm_flow_turn Rank IC 0.085, Sharpe 1.87, Turnover 0.141 — defensive",
            },
            uses_market_data_provider=True,
        ),

        "f7_f15_resonance": StrategySpec(
            strategy_id="f7_f15_resonance", version=F7F15_VERSION, builder=build_f7_f15_resonance,
            card_path=cards / "f7_f15_resonance.yaml", role="Window", default_weight=0.0,
            entry_model="next_vwap", hold_days=5,
            metadata={
                "source_quality": "local_contract_v1", "family": "f7_f15_resonance",
                "known_at_policy": "T_after_close",
                "research_evidence": "F7+F15 resonance IS Sharpe ~1.01, T+1 adj est 0.2-0.4 — pure baseline, no MA200 timing",
            },
            uses_market_data_provider=True,
        ),
        "f7_f15_resonance_v8": StrategySpec(
            strategy_id="f7_f15_resonance_v8", version=F7F15_V8_VERSION, builder=build_f7_f15_resonance_v8,
            card_path=cards / "f7_f15_resonance_v8.yaml", role="Window", default_weight=0.0,
            entry_model="next_vwap", hold_days=5,
            metadata={
                "source_quality": "local_contract_v1", "family": "f7_f15_resonance",
                "known_at_policy": "T_after_close",
                "research_evidence": "F7+F15 v8 improved with MA200 timing + low-beta filter (implemented: 60d rolling OLS beta, bull beta_max=1.5, bear beta_max=0.9, MA200 skip in bear)",
            },
            uses_market_data_provider=True,
        ),

    "zhihu_gdhs_small_cap": StrategySpec(
        strategy_id="zhihu_gdhs_small_cap", version="v1", builder=_adapt(build_zhihu_gdhs_small_cap),
        card_path=cards / "zhihu_gdhs_small_cap.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_zhihu_small",
            "known_at_policy": "T_after_close",
            "research_evidence": "GDHS+Zhihu+Small Cap 4-factor equal-weight fusion. Expected Rank IC 0.10-0.14. LowTO Narrow factors unique to this strategy.",
        },
        uses_market_data_provider=True,
    ),
    "zhihu_momentum_fusion": StrategySpec(
        strategy_id="zhihu_momentum_fusion", version="v1", builder=_adapt(build_zhihu_momentum_fusion),
        card_path=cards / "zhihu_momentum_fusion.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_zhihu_small",
            "known_at_policy": "T_after_close",
            "research_evidence": "GDHS+lowTO+narrow+small+momentum_20d 5-factor fusion. No moneyflow, no rolling IC. Expected Rank IC 0.10-0.15.",
        },
        uses_market_data_provider=True,
    ),
    "pure_small_mv": StrategySpec(
        strategy_id="pure_small_mv", version="v1", builder=_adapt(build_pure_small_mv),
        card_path=cards / "pure_small_mv.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "pure_small_cap",
            "known_at_policy": "T_after_close",
            "research_evidence": "Pure small-cap baseline. Single factor -circ_mv_cny z-score. Expected Rank IC ~0.03-0.06.",
        },
        uses_market_data_provider=True,
    ),
    "small_cap_enhanced": StrategySpec(
        strategy_id="small_cap_enhanced", version="v1", builder=_adapt(build_small_cap_enhanced),
        card_path=cards / "small_cap_enhanced.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_zhihu_small",
            "known_at_policy": "T_after_close",
            "research_evidence": "GDHS+lowTO+narrow+small+moneyflow 5-factor fusion. Expected Rank IC 0.10-0.15. Top 20 CSI1000.",
        },
        uses_market_data_provider=True,
    ),
    "small_cap_div_lowvol": StrategySpec(
        strategy_id="small_cap_div_lowvol", version="v1", builder=_adapt(build_small_cap_div_lowvol),
        card_path=cards / "small_cap_div_lowvol.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "small_cap_price_volume",
            "known_at_policy": "T_after_close",
            "research_evidence": "Full-path factor screen: Rank IC 0.0762, Sharpe 2.1296, turnover 0.0434 on CSI1000 h=5.",
        },
        uses_market_data_provider=True,
    ),
    "small_cap_momentum": StrategySpec(
        strategy_id="small_cap_momentum", version="v1", builder=_adapt(build_small_cap_momentum),
        card_path=cards / "small_cap_momentum.yaml", role="Window", default_weight=0.02,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_zhihu_small",
            "known_at_policy": "T_after_close",
            "research_evidence": "Small-cap 6-factor fusion: GDHS+lowTO+narrow+small+moneyflow+momentum. Expected Rank IC 0.12-0.17.",
        },
        uses_market_data_provider=True,
    ),
    "gdhs_quality_fusion": StrategySpec(
        strategy_id="gdhs_quality_fusion", version="v1", builder=_adapt(build_gdhs_quality_fusion),
        card_path=cards / "gdhs_quality_fusion.yaml", role="Window", default_weight=0.02,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_quality",
            "known_at_policy": "T_after_close",
            "research_evidence": "GDHS(3) + Quality(3) 6-factor fusion. No moneyflow dependency. Expected Rank IC 0.10-0.15.",
        },
        uses_market_data_provider=True,
    ),
    "rolling_ic_fusion_v5_clean": StrategySpec(
        strategy_id="rolling_ic_fusion_v5_clean", version="v5_clean_v1", builder=_adapt(build_rolling_ic_fusion),
        card_path=cards / "rolling_ic_fusion_v5_clean.yaml", role="Window", default_weight=0.02,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "rolling_ic_fusion",
            "known_at_policy": "T_after_close",
            "research_evidence": "Rolling IC Fusion v5-clean: 3 factors (F1_amount IC=-0.0455, F2_mom20_rev IC=-0.0184, F3_lowvol20 IC=+0.0402) + industry neutralization + 4-tier vol risk control.",
        },
        uses_market_data_provider=True,
    ),
    "small_cap_fusion": StrategySpec(
        strategy_id="small_cap_fusion", version="v1", builder=_adapt(build_small_cap_fusion),
        card_path=cards / "small_cap_fusion.yaml", role="Window", default_weight=0.02,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "local_contract_v1", "family": "gdhs_zhihu_small",
            "known_at_policy": "T_after_close",
            "research_evidence": "Small-cap 7-factor fusion: GDHS-Zhihu (4 factors) + Rolling IC (3 factors). No moneyflow dependency. Industry neutralized. Expected Sharpe 1.2-1.8 (h=5, CSI1000).",
        },
        uses_market_data_provider=True,
    ),
    "small_cap_quality_flow_fusion": StrategySpec(
        strategy_id="small_cap_quality_flow_fusion", version="v1", builder=_adapt(build_small_cap_quality_flow_fusion),
        card_path=cards / "small_cap_quality_flow_fusion.yaml", role="Window", default_weight=0.03,
        entry_model="next_vwap", hold_days=5,
        metadata={"source_quality": "local_contract_v1", "family": "small_cap_quality_flow_value",
                  "known_at_policy": "T_after_close"},
        uses_market_data_provider=True,
    ),
    "cgo_disposition_v1": StrategySpec(
        strategy_id="cgo_disposition_v1", version="v1", builder=_adapt(build_cgo_disposition, hold_days=5),
        card_path=cards / "cgo_disposition_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "cgo_disposition",
            "known_at_policy": "T_after_close",
            "research_evidence": "analysis_v2 jk2bt TC_CGO digest (Top-30/20d/0.8bp): 2025 +19.3%, 2026H1 +39.7%, mean +29.5%, Sharpe 1.85. Not yet recomputed on this project's unified execution/cost model.",
        },
        uses_market_data_provider=True,
    ),
    "cgo_disposition_v1_d10": StrategySpec(
        strategy_id="cgo_disposition_v1_d10", version="v1", builder=_adapt(build_cgo_disposition, hold_days=10),
        card_path=cards / "cgo_disposition_v1_d10.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=10,
        metadata={
            "source_quality": "research_derived", "family": "cgo_disposition",
            "known_at_policy": "T_after_close",
            "research_evidence": "D10 hold-period comparison variant of cgo_disposition_v1, same builder and factor.",
        },
        uses_market_data_provider=True,
    ),
    "pv_short_cycle_v1": StrategySpec(
        strategy_id="pv_short_cycle_v1", version="v1", builder=_adapt(build_pv_short_cycle),
        card_path=cards / "pv_short_cycle_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "pv_short_cycle",
            "known_at_policy": "T_after_close",
            "research_evidence": "QuantGPT OOS walk-forward (7 windows, direction_consistency=1.0): corr_close_vol OOS Sharpe 2.45, short_term_rev 1.32, vol_rel_mean 1.70; plus jk2bt team_coin_cond_mom (IC_IR +1.34 @5d). Factor-level evidence, not yet a strategy-level backtest on this project's data.",
        },
        uses_market_data_provider=True,
    ),
    "micro_cap_core_v1": StrategySpec(
        strategy_id="micro_cap_core_v1", version="v1", builder=_adapt(build_micro_cap_core),
        card_path=cards / "micro_cap_core_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "micro_cap_core",
            "known_at_policy": "T_after_close",
            "research_evidence": "Large-capacity representative of ~60 JQ-community micro-cap variants (size factor only; fundamental screens pending). No independent backtest yet -- runs on CSI1000 domain, not the all-A universe most JQ originals used.",
        },
        uses_market_data_provider=True,
    ),
    "s5_top2pct_v1": StrategySpec(
        strategy_id="s5_top2pct_v1", version="v1", builder=_adapt(build_s5_top2pct),
        card_path=cards / "s5_top2pct_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "s5_moneyflow_momentum",
            "known_at_policy": "T_after_close",
            "research_evidence": "qsearch S5 5-factor composite (moneyflow+52wk-high+10d/5d momentum+20d low-vol) at the Top-2%-linear-weighted config: source cross-branch iteration reports Sharpe 0.860, annual +17.9%, MDD -21.6%, but OOS-2026 Sharpe only 0.269 -- explicitly flagged weak by the source.",
        },
        uses_market_data_provider=True,
    ),
    "limit_up_continuation_v1": StrategySpec(
        strategy_id="limit_up_continuation_v1", version="v1", builder=_adapt(build_limit_up_continuation),
        card_path=cards / "limit_up_continuation_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=3,
        metadata={
            "source_quality": "research_derived", "family": "limit_up_ecology",
            "known_at_policy": "T_after_close",
            "research_evidence": "First representative of the limit-up-ecology continuation/broken-board-reversal family flagged as P0 in NEXT_STAGE_BLUEPRINT.md. Continuation-only (1-2 day board height); no auction/minute data to verify fill quality. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "lhb_cross_sectional_v1": StrategySpec(
        strategy_id="lhb_cross_sectional_v1", version="v1", builder=_adapt(build_lhb_cross_sectional),
        card_path=cards / "lhb_cross_sectional_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "lhb_cross_sectional",
            "known_at_policy": "T_after_close_assumed_lhb", "pit_status": "assumption_pending_source_timestamp",
            "research_evidence": "Rolling cross-sectional LHB net-buy score, distinct from this registry's event-following lhb_* family (already PAUSE_CANDIDATE at -58.9% unified annual). Inspired by analysis_v2's noted P3 DT-Alpha cross-section (IC=0.13, IR=10.5), not a migration of that exact signal. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "c7_regime_adaptive_v1": StrategySpec(
        strategy_id="c7_regime_adaptive_v1", version="v1", builder=_adapt(build_c7_regime_adaptive),
        card_path=cards / "c7_regime_adaptive_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=10,
        metadata={
            "source_quality": "research_derived", "family": "c7_regime_adaptive",
            "known_at_policy": "T_after_close",
            "research_evidence": "Port of analysis_v2 C7/RAMA with four documented data-availability substitutions (CSI1000 not CSI800; momentum and reversal/sentiment factors replaced; low_vol_stability formula unverified). Source F2 fusion (P6+C7+P7, 2018-2025 full-A) reports annual +72.3%/Sharpe 1.856/MDD -63.5%; C7 standalone +78.4%/1.698/MDD -80.1% -- Tier-2 candidate specifically because of that drawdown, intended as a small-weight sleeve only.",
        },
        uses_market_data_provider=True,
    ),
    "micro_cap_core_v2": StrategySpec(
        strategy_id="micro_cap_core_v2", version="v2", builder=_adapt(build_micro_cap_core_v2),
        card_path=cards / "micro_cap_core_v2.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "micro_cap_core",
            "known_at_policy": "T_after_close",
            "research_evidence": "micro_cap_core_v1 plus a national-nine-articles-style fundamental screen (roe_waa>0, ocf_to_profit>0 via fina_indicator, fail-closed on missing data). Same CSI1000-domain caveat as v1; no independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "broken_board_reversal_v1": StrategySpec(
        strategy_id="broken_board_reversal_v1", version="v1", builder=_adapt(build_broken_board_reversal),
        card_path=cards / "broken_board_reversal_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=3,
        metadata={
            "source_quality": "research_derived", "family": "limit_up_ecology",
            "known_at_policy": "T_after_close",
            "research_evidence": "Second representative of the limit-up-ecology family flagged as P0 in NEXT_STAGE_BLUEPRINT.md -- the broken-board-reversal half, selection-disjoint from limit_up_continuation_v1 by construction. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "cascade_regime_v1": StrategySpec(
        strategy_id="cascade_regime_v1", version="v1", builder=_adapt(build_cascade_sleeve),
        card_path=cards / "cascade_regime_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=10,
        metadata={
            "source_quality": "research_derived", "family": "cascade_regime",
            "known_at_policy": "T_after_close",
            "research_evidence": "Cascade Phase B: regime-transition-gated momentum/low-vol base. FAILS CLOSED -- requires load_cascade_model(require_frozen=True), and the only shipped artifact (resources/config/regime/cascade_lr_v1.json) is an explicit PLACEHOLDER. This strategy cannot run in any admission attempt until a real status=FROZEN artifact from analysis_v2 replaces it.",
        },
        uses_market_data_provider=True,
    ),
    "panic_rebound_v1": StrategySpec(
        strategy_id="panic_rebound_v1", version="v1", builder=_adapt(build_panic_rebound),
        card_path=cards / "panic_rebound_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "panic_rebound",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '30 错杀反弹'. Pool-level adaptation of the source's held-basket panic index (85% panic ratio, 22% drawdown-from-10d-high thresholds kept, mechanism redefined to a stateless cross-sectional gate -- see module docstring). No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "oversold_rebound_v1": StrategySpec(
        strategy_id="oversold_rebound_v1", version="v1", builder=_adapt(build_oversold_rebound),
        card_path=cards / "oversold_rebound_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "oversold_rebound",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '93 超跌反弹v1.0'. Right-side MA55-upcross confirmation (1-3 crossings in 40d, 10d-low==60d-low). CSI1000 domain substituted for source's all-A universe. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "ma_consolidation_breakout_v1": StrategySpec(
        strategy_id="ma_consolidation_breakout_v1", version="v1", builder=_adapt(build_ma_consolidation_breakout),
        card_path=cards / "ma_consolidation_breakout_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=10,
        metadata={
            "source_quality": "research_derived", "family": "trend_breakout",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '41 均线黏合+突破30日新高'. First genuine trend/breakout representative in this registry distinct from e5c -- fills the T-cluster gap flagged in this project's strategy audit. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "linear_trend_momentum_v1": StrategySpec(
        strategy_id="linear_trend_momentum_v1", version="v1", builder=_adapt(build_linear_trend_momentum),
        card_path=cards / "linear_trend_momentum_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "trend_breakout",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '15 苦咖啡上涨趋势'. Second, mechanistically distinct trend-cluster representative (rolling-OLS trend-quality ranking vs. T-01's discrete breakout event). CSI1000 domain substituted for source's HS300 constituents. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "first_board_low_open_v1": StrategySpec(
        strategy_id="first_board_low_open_v1", version="v1", builder=_adapt(build_first_board_low_open),
        card_path=cards / "first_board_low_open_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=1,
        metadata={
            "source_quality": "research_derived", "family": "first_board_gap",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '78 首板低开策略-终极版'. Two-pool next-morning gap entry, distinct from the limit_up_ecology family (trades the gap, not the board streak itself). Source is same-day intraday; this project's T+1-only execution model necessarily shifts the trade a day later -- disclosed. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "limit_up_leader_v1": StrategySpec(
        strategy_id="limit_up_leader_v1", version="v1", builder=_adapt(build_limit_up_leader, require_market_gate=False),
        card_path=cards / "limit_up_leader_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=3,
        metadata={
            "source_quality": "research_derived", "family": "limit_up_ecology",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '02 连板龙头策略' (D-05, ungated). Third limit_up_ecology member: buys the market-wide max-board-streak leader, distinct from limit_up_continuation_v1's bounded [1,2]-day band. Shares limit_up_ecology.py streak arithmetic. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "limit_up_leader_gated_v1": StrategySpec(
        strategy_id="limit_up_leader_gated_v1", version="v1", builder=_adapt(build_limit_up_leader, require_market_gate=True),
        card_path=cards / "limit_up_leader_gated_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=3,
        metadata={
            "source_quality": "research_derived", "family": "limit_up_ecology",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '20 冲天炮最高板策略' (D-06, gated variant of limit_up_leader_v1 sharing the same builder). Adds a 3-day index-uptrend + market-wide-max-board>2 gate, approximated per the module docstring (source's separate 'limit-up count>3' reading is not directly reproducible from this project's per-name streak data). No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "board_reject_rebound_v1": StrategySpec(
        strategy_id="board_reject_rebound_v1", version="v1", builder=_adapt(build_board_reject_rebound),
        card_path=cards / "board_reject_rebound_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=3,
        metadata={
            "source_quality": "research_derived", "family": "limit_up_ecology",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 port of jk2bt '50 昨日炸板股策略' (D-13). Fourth limit_up_ecology member: same-day board-touch-and-reject, distinct from broken_board_reversal_v1's multi-day break (not claimed mutually exclusive -- see module docstring). Market gate is a single-index (CSI1000) proxy for the source's multi-index breadth check. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "pead_profit_gap_v1": StrategySpec(
        strategy_id="pead_profit_gap_v1", version="v1", builder=_adapt(build_pead_profit_gap),
        card_path=cards / "pead_profit_gap_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=30,
        metadata={
            "source_quality": "research_derived", "family": "pead_event",
            "known_at_policy": "T_after_close",
            "pit_status": "assumption_pending_source_timestamp",
            "research_evidence": "Batch3 port of jk2bt '73 实现净利润跳空策略' (E-01). First event-calendar (E-cluster) representative in this registry -- previously empty per this project's strategy audit. Built entirely from the existing fina_indicator contract (netprofit_yoy, industry_pit), not blocked on a true announcement-PIT pipeline as earlier assumed. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "max_lottery_demand_v1": StrategySpec(
        strategy_id="max_lottery_demand_v1", version="v1", builder=_adapt(build_max_lottery_demand),
        card_path=cards / "max_lottery_demand_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=5,
        metadata={
            "source_quality": "research_derived", "family": "lottery_demand",
            "known_at_policy": "T_after_close",
            "research_evidence": "Batch3 F-06. Independently computed trailing-20d MAX (Bali-Cakici-Whitelaw lottery-demand) factor -- the terminal strategy audit's source reference ('78 国盛59因子') turned out not to contain a portable MAX formula (see module docstring). Not a port; sign direction is an open question, not assumed. No independent backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "industry_reversal_v1": StrategySpec(
        strategy_id="industry_reversal_v1", version="v1", builder=_adapt(build_industry_reversal),
        card_path=cards / "industry_reversal_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=20,
        metadata={
            "source_quality": "research_derived", "family": "industry_reversal",
            "known_at_policy": "T_after_close",
            "research_evidence": "analysis_v2 registered production factor industry_reversal_20d/60d. CSI1000 walk-forward OOS IC +0.055 (20d) / +0.132 (60d, IR +1.05), OOS >= IS. Orthogonal to the industry_heat momentum family (opposite mechanism). SW L2 aggregation (project has no L1).",
        },
        uses_market_data_provider=True,
    ),
    "industry_composite_rotation_v1": StrategySpec(
        strategy_id="industry_composite_rotation_v1", version="v1", builder=_adapt(build_industry_composite_rotation),
        card_path=cards / "industry_composite_rotation_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=20,
        metadata={
            "source_quality": "research_derived", "family": "industry_rotation",
            "known_at_policy": "T_after_close",
            "research_evidence": "Port of analysis_v2 H_eps_reversal (recommended strategy in industry_rotation_outcome.md). 2020-2026 +15.64%/Sharpe 0.691/MDD -29.68%, OOS Sharpe 1.539 > IS 0.495, ablation shows industry-reversal layer essential. Substitutions: SW L2 not L1, EPS growth proxied by netprofit_yoy.",
        },
        uses_market_data_provider=True,
    ),
    "sue_pead_v1": StrategySpec(
        strategy_id="sue_pead_v1", version="v1", builder=_adapt(build_sue_pead),
        card_path=cards / "sue_pead_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=20,
        metadata={
            "source_quality": "research_derived", "family": "earnings_surprise",
            "known_at_policy": "T_after_close",
            "research_evidence": "Post-earnings-announcement-drift (PEAD) via a SUE proxy. True SUE needs quarterly EPS-level history (unavailable); uses netprofit_yoy cross-sectional z-score as the surprise proxy. Genuinely orthogonal to all price-volume/size/event sleeves. No in-project backtest yet.",
        },
        uses_market_data_provider=True,
    ),
    "regime_timing_sleeve_v1": StrategySpec(
        strategy_id="regime_timing_sleeve_v1", version="v1", builder=_adapt(build_regime_timing_sleeve),
        card_path=cards / "regime_timing_sleeve_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=10,
        metadata={
            "source_quality": "research_derived", "family": "regime_timing",
            "known_at_policy": "T_after_close",
            "research_evidence": "Bull-bear (realized-vol/turnover ratio + MA20/MA60 crossover, webcli Huatai replication) gating a momentum/low-vol base -> cash in bear. Unlike cascade_regime_v1 this CAN run (gate is computable). Bull-bear ~-0.55 correlated with market, 'uncorrelated with all alpha sources' per webcli, not OOS-tested -- exploratory.",
        },
        uses_market_data_provider=True,
    ),
    "industry_breadth_rotation_v1": StrategySpec(
        strategy_id="industry_breadth_rotation_v1", version="v1", builder=_adapt(build_industry_breadth_rotation),
        card_path=cards / "industry_breadth_rotation_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=15,
        metadata={
            "source_quality": "research_derived", "family": "industry_breadth",
            "known_at_policy": "T_after_close",
            "research_evidence": "Rotate into SW L2 industries with highest breadth (% members above MA20). webcli #92 'unique industry-rotation alpha source', not OOS-tested -- exploratory. Complementary/opposite to industry_reversal_v1.",
        },
        uses_market_data_provider=True,
    ),
    "true_sue_v1": StrategySpec(
        strategy_id="true_sue_v1", version="v1", builder=_adapt(build_true_sue),
        card_path=cards / "true_sue_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=20,
        metadata={
            "source_quality": "research_derived", "family": "earnings_surprise",
            "known_at_policy": "T_after_close",
            "research_evidence": "True standalone quarterly EPS standardized unexpected earnings (SUE) decomposed strictly PIT from YTD eps, confirmed by positive ocf_to_profit with rank-buffer turnover control.",
        },
        uses_market_data_provider=True,
    ),
    "quality_cashflow_lowvol_v1": StrategySpec(
        strategy_id="quality_cashflow_lowvol_v1", version="v1", builder=_adapt(build_quality_cashflow_lowvol),
        card_path=cards / "quality_cashflow_lowvol_v1.yaml", role="Core", default_weight=0.0,
        entry_model="next_vwap", hold_days=20,
        metadata={
            "source_quality": "research_derived", "family": "quality_cashflow",
            "known_at_policy": "T_after_close",
            "research_evidence": "Low-turnover fundamental quality + cash-flow yield + low-leverage + 60d low-vol core sleeve with rank-buffer (Top 40 / exit 100).",
        },
        uses_market_data_provider=True,
    ),
    "regime_continuous_allocation_v1": StrategySpec(
        strategy_id="regime_continuous_allocation_v1", version="v1", builder=_adapt(build_regime_continuous_allocation),
        card_path=cards / "regime_continuous_allocation_v1.yaml", role="Window", default_weight=0.0,
        entry_model="next_vwap", hold_days=15,
        metadata={
            "source_quality": "research_derived", "family": "regime_timing",
            "known_at_policy": "T_after_close",
            "research_evidence": "Continuous 4-tier (0/30/65/100%) T-1 macro exposure controller combining bull-bear ratio, CSI1000 MA trend, and market breadth over a quality+low-vol+momentum base.",
        },
        uses_market_data_provider=True,
    ),
    "structure_repair_d15": StrategySpec(
        strategy_id="structure_repair_d15", version=STRUCTURE_VERSION,
        builder=_adapt(build_structure_repair, hold_days=15),
        card_path=cards / "structure_repair_d15.yaml", role="Core", default_weight=0.0,
        entry_model="next_vwap", hold_days=15,
        metadata={
            "source_quality": "research_derived", "family": "moneyflow_repair",
            "parent": "structure_repair", "known_at_policy": "T_after_close",
            "research_evidence": "2024-09..2026-12 cross-regime 2.25Y validation (15bp 1-way, next_vwap): extending hold_days 5->15 cuts daily turnover 19.4%->6.3% and lifts Pure Alpha from -6.09% to +12.08% (Bull +46.85% / PureA +9.31%, Bear -16.74% / Ex +9.49%).",
        },
        uses_market_data_provider=True,
    ),
    "structure_repair_buf_v1": StrategySpec(
        strategy_id="structure_repair_buf_v1", version=STRUCTURE_VERSION,
        builder=_adapt(build_structure_repair_buffered, hold_days=15),
        card_path=cards / "structure_repair_buf_v1.yaml", role="Core", default_weight=0.0,
        entry_model="next_vwap", hold_days=15,
        metadata={
            "source_quality": "research_derived", "family": "moneyflow_repair",
            "parent": "structure_repair_d15", "known_at_policy": "T_after_close",
            "research_evidence": "Rank-buffered (2.5x) + 10d smoothed turnover + aligned 15d cyclical rescue of structure_repair_d15 (+15.4% net, Sharpe +0.52 vs -17.3% baseline).",
        },
        uses_market_data_provider=True,
    ),
    "cgo_disposition_v1_d15": StrategySpec(
        strategy_id="cgo_disposition_v1_d15", version="v1",
        builder=_adapt(build_cgo_disposition, hold_days=15),
        card_path=cards / "cgo_disposition_v1_d15.yaml", role="Core", default_weight=0.0,
        entry_model="next_vwap", hold_days=15,
        metadata={
            "source_quality": "research_derived", "family": "cgo_disposition",
            "parent": "cgo_disposition_v1", "known_at_policy": "T_after_close",
            "research_evidence": "2024-09..2026-12 cross-regime 2.25Y validation (15bp 1-way, next_vwap): extending hold_days 5->15 cuts daily turnover 19.1%->6.0% and lifts Full Ret +14.42%->+45.56% (CSI1000 +36.43%) and Pure Alpha -14.70%->+8.69% (Bull +1.44%, Bear +10.94%).",
        },
        uses_market_data_provider=True,
    ),
    }
    # ── E5c variant specs (方向一) ──
    for vname in [
        # Original variants
        "e6_gate", "industry_neutral", "s4_value_trend", "e2_gate",
        "e2_clean",
        "s2_multisource", "a_plus", "value_gate", "vwap_momentum",
        "mom_lowvol_defensive", "e5c_s2_hybrid", "weight_equal", "weight_50_25_25",
        # Newer variants (方向一)
        "a_plus_ps", "value_plus", "value_plus_pure", "value_momentum_gate",
        "value_gate_40_60", "value_gate_80_20",
        "e6_gate_60_40", "e6_gate_40_60", "e6_plus_extra", "e6_s4_hybrid",
        "industry_gate_only",
        "value_trend_hybrid", "alpha_blend", "s4_boosted", "value_heavy", "alpha_concentrated",
        # 方向一 new (2026-07-15): pe_inv + value combos
        # 方向一 new e6 hybrids (2026-07-15)
        "e6_gate_70_30",
        "e6_alpha_boost",
        "e6_momentum_blend",
        "value_gate_pe_inv", "value_triple_gate", "value_defensive", "value_vwap_gate", "s2_value_gate",
        # 方向一 2026-07-16: 4 previously unregistered VARIANTS
        "e5c_all_season",
        "e5c_lowvol_pure",
        "e5c_turnover_contraction",
        "e5c_value_momentum",
    ]:
        # A variant may remain research-only while it is SHADOW, but the one
        # explicitly allocated candidate sleeve must build executable signals.
        # Keeping this decision in the registry makes an ACTIVE allocation
        # impossible to silently turn into a research-only no-order session.
        evaluation_mode = "portfolio_candidate" if vname == "e6_gate_60_40" else "factor_research"
        vbuilder = _make_e5c_variant_builder(vname, evaluation_mode=evaluation_mode)
        variant_card = cards / f"e5c_{vname}.yaml"
        if not variant_card.exists():
            variant_card = cards / "e5c.yaml"
        registry[f"e5c_{vname}"] = StrategySpec(
            strategy_id=f"e5c_{vname}", version=f"d10_{vname}", builder=vbuilder,
            card_path=variant_card, role="Core", default_weight=0.0,
            entry_model="next_vwap", hold_days=10,
            metadata={"source_quality": "local_artifact", "family": "e5c", "variant": vname,
                      "evaluation_mode": evaluation_mode, "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
        )
    # ── Low-turnover industry-diversified 20d core sleeves ──
    for sid, bfn, fam in [
        ("val_lowvol_liquid_20d_v1", build_val_lowvol_liquid_20d, "low_turnover_value_lowvol"),
        ("ind_neutral_val_lowvol_20d_v1", build_ind_neutral_val_lowvol_20d, "ind_neutral_value_lowvol"),
        ("small_val_lowvol_rev_20d_v1", build_small_val_lowvol_rev_20d, "small_cap_low_turnover"),
    ]:
        registry[sid] = StrategySpec(
            strategy_id=sid,
            version="v1",
            builder=bfn,
            card_path=cards / f"{sid}.yaml",
            role="Core",
            default_weight=0.0,
            entry_model="next_vwap",
            hold_days=20,
            metadata={
                "source_quality": "local_contract_v1",
                "family": fam,
                "known_at_policy": "T_after_close",
            },
            uses_market_data_provider=True,
        )
    # ── Strictly verified SHADOW expansion sleeves (2026-12-08) ──
    registry["sniper_panic_pcr_breadth_v1"] = StrategySpec(
        strategy_id="sniper_panic_pcr_breadth_v1",
        version="v1",
        builder=build_sniper_panic_pcr_breadth,
        card_path=cards / "sniper_panic_pcr_breadth_v1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=5,
        metadata={
            "source_quality": "local_contract_v1",
            "family": "sniper_panic_event",
            "known_at_policy": "T_after_close",
        },
        uses_market_data_provider=True,
    )
    registry["csi500_ind_pv_val_20d_v1"] = StrategySpec(
        strategy_id="csi500_ind_pv_val_20d_v1",
        version="v1",
        builder=build_csi500_ind_pv_val_20d,
        card_path=cards / "csi500_ind_pv_val_20d_v1.yaml",
        role="Core",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=20,
        metadata={
            "source_quality": "local_contract_v1",
            "family": "csi500_industry_neutral_pv_value",
            "known_at_policy": "T_after_close",
        },
        uses_market_data_provider=True,
    )
    registry[V3_PLUS_ID] = StrategySpec(
        strategy_id=V3_PLUS_ID,
        version=V3_PLUS_VERSION,
        builder=build_v3_plus_csi300,
        card_path=cards / f"{V3_PLUS_ID}.yaml",
        role="Core",
        default_weight=0.0,
        entry_model="next_open",
        hold_days=V3_PLUS_HORIZON,
        metadata={
            "source_quality": "local_artifact",
            "family": "csi300_ml_value_price_volume",
            "evaluation_mode": "factor_research",
            "known_at_policy": "T_after_close",
        },
    )
    registry[QCF_ID] = StrategySpec(
        strategy_id=QCF_ID,
        version=QCF_VERSION,
        builder=build_ind_neutral_quality_cashflow_20d,
        card_path=cards / f"{QCF_ID}.yaml",
        role="Core",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=QCF_HOLD_DAYS,
        metadata={
            "source_quality": "local_contract_v1",
            "family": QCF_FAMILY,
            "known_at_policy": "T_after_close",
        },
        uses_market_data_provider=True,
    )
    for strategy_id, use_str, overlay in [
        (rfscore7_pb10.BASE_ID, False, None), (rfscore7_pb10.STR_ID, True, None),
        *((sid, False, kind) for kind, sid in OVERLAY_IDS.items()),
    ]:
        registry[strategy_id] = StrategySpec(
            strategy_id=strategy_id, version=rfscore7_pb10.VERSION,
            builder=_adapt(rfscore7_pb10.build_rfscore7_pb10, use_str=use_str, overlay=overlay),
            card_path=cards / f"{strategy_id}.yaml", role="Core", default_weight=0.0,
            entry_model="next_vwap", hold_days=rfscore7_pb10.HOLD_DAYS,
            metadata={"family": rfscore7_pb10.FAMILY, "source_quality": "local_contract_v1",
                      "evaluation_mode": "factor_research", "known_at_policy": "T_after_close"},
            uses_market_data_provider=True,
            research_entry_quotes=entry_quotes if overlay == "entry" else None,
        )
    for kind, (strategy_id, hold, _pool, _seats, _sector_seats, role) in INDEPENDENT_STRATEGIES.items():
        registry[strategy_id] = StrategySpec(
            strategy_id=strategy_id, version="v1", builder=_adapt(build_research_candidate, kind=kind),
            card_path=cards / f"{strategy_id}.yaml", role=role, default_weight=0.0,
            entry_model="next_open", hold_days=hold, uses_market_data_provider=True,
            metadata={"family": kind, "source_quality": "local_contract_v1",
                      "evaluation_mode": "factor_research", "known_at_policy": "T_after_close"},
        )
    # Explicit rehearsal exceptions only. These remain research-only elsewhere.
    rehearsal_profiles = {
        csi300_buffered.LOW_BETA_BUF_ID: (
            "live_pure_equity_v0140", "live_ortho_hybrid_v0141",
            "live_pure_equity_v0142", "live_ortho_hybrid_v0143",
        ),
        csi300_buffered.CASH_CSI_BUF_ID: ("live_pure_equity_v0140", "live_ortho_hybrid_v0141"),
        l3a_div_roe_trend_buf.STRATEGY_ID: ("live_pure_equity_v0142", "live_ortho_hybrid_v0143"),
        "spear_ps_mainline_attack_v1": ("live_spear_v0200",),
        "spear_unclosed_gap_v1": ("live_spear_v0200",),
        "spear_repurchase_mom_v1": ("live_spear_v0200",),
        "spear_small_repurchase_val_rev_v1": ("live_spear_v0300",),
        "spear_small_earnings_catalyst_v1": ("live_spear_v0300",),
    }
    for strategy_id, builder, hold_days, family in (
        (industry_session_split.STRATEGY_ID, build_industry_session_split, industry_session_split.HOLD_DAYS, "industry_session_split"),
        (breadth_gated_small_cap.STRATEGY_ID, build_breadth_gated_small_cap, breadth_gated_small_cap.HOLD_DAYS, "breadth_gated_small_cap"),
        (gross_profitability.STRATEGY_ID, build_gross_profitability, gross_profitability.HOLD_DAYS, "gross_profitability"),
        (hs300_temperature_switch.STRATEGY_ID, build_hs300_temperature_switch, hs300_temperature_switch.HOLD_DAYS, "hs300_temperature"),
        (size_style_switch.STRATEGY_ID, build_size_style_switch, size_style_switch.HOLD_DAYS, "size_style_switch"),
        (csi300_low_turnover.STRATEGY_ID, build_csi300_low_turnover, csi300_low_turnover.HOLD_DAYS, "csi300_low_turnover"),
        (csi300_ortho4_alpha_buf.STRATEGY_ID, build_csi300_ortho4_alpha_buf, csi300_ortho4_alpha_buf.HOLD_DAYS, csi300_ortho4_alpha_buf.FAMILY),
        (csi300_defensive_ortho_buf.STRATEGY_ID, build_csi300_defensive_ortho_buf, csi300_defensive_ortho_buf.HOLD_DAYS, csi300_defensive_ortho_buf.FAMILY),
        (csi500_pv_val_ortho_buf.STRATEGY_ID, build_csi500_pv_val_ortho_buf, csi500_pv_val_ortho_buf.HOLD_DAYS, csi500_pv_val_ortho_buf.FAMILY),
        (l3a_div_roe_trend_buf.STRATEGY_ID, build_l3a_div_roe_trend_buf, l3a_div_roe_trend_buf.HOLD_DAYS, l3a_div_roe_trend_buf.FAMILY),
        *((strategy_id, builder, jq_more.HOLD_DAYS, family) for strategy_id, builder, family in jq_more.SPECS),
        *((strategy_id, builder, csi300_buffered.HOLD_DAYS, family) for strategy_id, builder, family in csi300_buffered.SPECS),
    ):
        registry[strategy_id] = StrategySpec(
            strategy_id=strategy_id,
            version="v1",
            builder=builder,
            card_path=cards / f"{strategy_id}.yaml",
            role="Window",
            default_weight=0.0,
            entry_model="next_vwap",
            hold_days=hold_days,
            metadata={
                "source_quality": "external_unverified",
                "family": family,
                "evaluation_mode": "factor_research",
                **({"rehearsal_profiles": rehearsal_profiles[strategy_id]} if strategy_id in rehearsal_profiles else {}),
                "known_at_policy": "T_after_close",
            },
            uses_market_data_provider=True,
        )
    for strategy_id, builder, family in high_attack_spear.SPECS:
        _hd_param = inspect.signature(builder).parameters.get("hold_days")
        _hold_days = (
            int(_hd_param.default)
            if _hd_param is not None
            and isinstance(_hd_param.default, int)
            and not isinstance(_hd_param.default, bool)
            else high_attack_spear.HOLD_DAYS
        )
        registry[strategy_id] = StrategySpec(
            strategy_id=strategy_id,
            version="v1",
            builder=builder,
            card_path=cards / f"{strategy_id}.yaml",
            role="Window",
            default_weight=0.0,
            entry_model="next_open",
            hold_days=_hold_days,
            metadata={
                "source_quality": "external_unverified",
                "family": family,
                "evaluation_mode": "factor_research",
                **({"rehearsal_profiles": rehearsal_profiles[strategy_id]} if strategy_id in rehearsal_profiles else {}),
                "known_at_policy": "T_after_close",
            },
            uses_market_data_provider=True,
        )
    for strategy_id, (family, builder) in JOINQUANT_CANDIDATES.items():
        registry[strategy_id] = StrategySpec(
            strategy_id=strategy_id, version="v1", builder=_adapt(builder),
            card_path=cards / f"{strategy_id}.yaml", role="Window", default_weight=0.0,
            entry_model="next_vwap", hold_days=JOINQUANT_HOLD, uses_market_data_provider=True,
            metadata={"family": family, "source_quality": "local_contract_v1",
                      "evaluation_mode": "factor_research", "known_at_policy": "T_after_close"},
        )
    # Track C1/C2 & Track A1 short-cycle P0 strategy registrations
    registry["micro_cap_core_v3"] = StrategySpec(
        strategy_id="micro_cap_core_v3",
        version="v3",
        builder=_adapt(build_micro_cap_core_v3),
        card_path=cards / "micro_cap_core_v3.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=5,
        uses_market_data_provider=True,
        metadata={
            "family": "micro_cap_core",
            "track": "track_c_micro_cap",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
        },
    )
    registry["small_cap_pv_gdhs_v2"] = StrategySpec(
        strategy_id="small_cap_pv_gdhs_v2",
        version="v2",
        builder=_adapt(build_small_cap_pv_gdhs_v2),
        card_path=cards / "small_cap_pv_gdhs_v2.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=5,
        uses_market_data_provider=True,
        metadata={
            "family": "small_cap_multifactor",
            "track": "track_c_small_cap_pv_gdhs",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
        },
    )
    registry["industry_heat_v3r1"] = StrategySpec(
        strategy_id="industry_heat_v3r1",
        version="v3r1",
        builder=_adapt(build_industry_heat_v3_plus),
        card_path=cards / "industry_heat_v3r1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=3,
        uses_market_data_provider=True,
        metadata={
            "family": "industry_heat",
            "track": "track_a_ultra_short",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
        },
    )

    for _sid, _builder, _fam, _track, _ev in (
        (
            lowfreq_capwt_core.E5_ID,
            build_zz800_core4_sqrtcap_30d,
            "lowfreq_capwt_core",
            "lowfreq_capwt_core_e5",
            "ZZ800 Core4 SqrtCap 30d 2x-Buf Ind20: Pure OOS 2023-07..2026-12 CAGR +12.99%, ExCapWt +8.33% (IR 0.45), SR 0.84, MDD -10.39%, Calmar 1.25, TO 294%, 4/4 positive, MC p=0.000.",
        ),
        (
            lowfreq_capwt_core.E1_ID,
            build_zz1800_div_lowto_capwt_30d,
            "lowfreq_capwt_core",
            "lowfreq_capwt_core_e1",
            "ZZ1800 Div+LowTO CapWt 30d 2x-Buf Ind20: Pure OOS 2023-07..2026-12 CAGR +12.04%, ExCapWt +7.38% (IR 0.42), SR 0.69, MDD -14.54%, TO 324%, 4/4 positive, MC p=0.000.",
        ),
        (
            lowfreq_capwt_core.E4_ID,
            build_dyn_c2c3_midcore_sqrtcap_30d,
            "lowfreq_capwt_satellite",
            "lowfreq_capwt_satellite_e4",
            "Dyn C2+C3 MidCore SqrtCap 30d 2x-Buf Ind20 (pure low-freq): Pure OOS CAGR +9.02%, ExCapWt +4.36%, 0% overlap with C1, 2025 +7.3%, MC p=0.000.",
        ),
    ):
        registry[_sid] = StrategySpec(
            strategy_id=_sid,
            version=lowfreq_capwt_core.VERSION,
            builder=_adapt(_builder),
            card_path=cards / f"{_sid}.yaml",
            role="Window",
            default_weight=0.0,
            entry_model="next_vwap",
            hold_days=lowfreq_capwt_core.HOLD_DAYS,
            uses_market_data_provider=True,
            metadata={
                "family": _fam,
                "track": _track,
                "source_quality": "local_contract_v1",
                "known_at_policy": "T_after_close",
                "research_evidence": _ev,
            },
        )

    registry["idx_rebal_semiannual_v1"] = StrategySpec(
        strategy_id="idx_rebal_semiannual_v1",
        version="v1",
        builder=_adapt(build_idx_rebal_semiannual),
        card_path=cards / "idx_rebal_semiannual_v1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_open",
        hold_days=10,
        uses_market_data_provider=True,
        metadata={
            "family": "index_rebalance_passive_flow",
            "track": "track_event_rebalance",
            "source_quality": "pit_announcement_verified",
            "known_at_policy": "T_after_close",
        },
    )
    registry["etf_us_overnight_panic_c2_v1"] = StrategySpec(
        strategy_id="etf_us_overnight_panic_c2_v1",
        version="v1",
        builder=_adapt(build_etf_us_overnight_panic_c2),
        card_path=cards / "etf_us_overnight_panic_c2_v1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_open",
        hold_days=1,
        uses_market_data_provider=True,
        metadata={
            "family": "cross_timezone_overnight_panic_mr",
            "track": "track_a_ultra_short",
            "source_quality": "pit_cross_timezone_verified",
            "known_at_policy": "T_pre_open",
        },
    )

    def _adapt_kw(fn):
        def _builder(root: Path, start: str, end: str | None, *, data_provider, **kwargs):
            del root
            return fn(start=start, end=end or start, data_provider=data_provider, **kwargs)
        _builder.__name__ = f"_adapt_kw_{getattr(fn, '__name__', 'unknown')}"
        return _builder

    registry["alpha_governor_fortress_v8_lite"] = StrategySpec(
        strategy_id="alpha_governor_fortress_v8_lite",
        version="v1",
        builder=_adapt_kw(build_alpha_governor_fortress_v8_lite),
        card_path=cards / "alpha_governor_fortress_v8_lite.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=20,
        uses_market_data_provider=True,
        metadata={
            "family": "alpha_governor_v8_lite_pure_equity",
            "track": "track_b_low_freq",
            "source_quality": "pit_zero_seed_deterministic",
            "known_at_policy": "T_after_close",
            "evaluation_mode": "factor_research",
        },
    )
    registry["alpha_governor_multiasset_3sleeve_v8_lite"] = StrategySpec(
        strategy_id="alpha_governor_multiasset_3sleeve_v8_lite",
        version="v1",
        builder=_adapt_kw(build_alpha_governor_multiasset_3sleeve_v8_lite),
        card_path=cards / "alpha_governor_multiasset_3sleeve_v8_lite.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_open",
        hold_days=20,
        uses_market_data_provider=True,
        metadata={
            "family": "alpha_governor_v8_lite_multiasset",
            "track": "track_b_low_freq",
            "source_quality": "pit_zero_seed_deterministic",
            "known_at_policy": "T_after_close",
            "evaluation_mode": "factor_research",
        },
    )


    registry["csi500_micro_brar_gate_30d_v1"] = StrategySpec(
        strategy_id="csi500_micro_brar_gate_30d_v1",
        version="v1",
        builder=_build_micro_brar,
        card_path=cards / "csi500_micro_brar_gate_30d_v1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=30,
        uses_market_data_provider=True,
        metadata={
            "family": "csi500_micro_brar_gate",
            "track": "track_b_low_freq",
            "source_quality": "pit_zero_seed_deterministic",
            "known_at_policy": "T_after_close",
        },
    )

    # Mark superseded legacy Track-C variants & frozen Track-A (lhb / daily limit-up) strategies
    _TRACK_C_SUPERSEDED: dict[str, str] = {
        "micro_cap_core_v1": "micro_cap_core_v3",
        "micro_cap_core_v2": "micro_cap_core_v3",
        "pure_small_mv": "micro_cap_core_v3",
        "breadth_gated_small_cap_v1": "micro_cap_core_v3",
        "small_cap_enhanced": "small_cap_pv_gdhs_v2",
        "small_cap_div_lowvol": "small_cap_pv_gdhs_v2",
        "small_cap_momentum": "small_cap_pv_gdhs_v2",
        "small_cap_fusion": "small_cap_pv_gdhs_v2",
        "small_cap_quality_flow_fusion": "small_cap_pv_gdhs_v2",
        "gdhs_quality_fusion": "small_cap_pv_gdhs_v2",
        "zhihu_gdhs_small_cap": "small_cap_pv_gdhs_v2",
    }
    _TRACK_A_FROZEN: tuple[str, ...] = (
        "lhb_best_reasons_neglect_hi",
        "lhb_cross_sectional_v1",
        "lhb_enhancement",
        "lhb_enhancement_variants",
        "lhb_gap_controlled_5pct",
        "lhb_inst_buy_neglect_hi",
        "lhb_inst_buy_neglect_hi_variants",
        "lhb_inst_buy_pos",
        "lhb_inst_buy_top30",
        "lhb_net_buy_pos_neglect_hi",
        "lhb_net_buy_ratio_10",
        "lhb_overlay",
        "lhb_overlay_variants",
        "lhb_s_grade",
        "lhb_s_grade_neglect_hi",
        "lhb_union",
        "broken_board_reversal_v1",
        "first_board_low_open_v1",
        "limit_up_continuation_v1",
        "limit_up_leader_gated_v1",
        "limit_up_leader_v1",
    )
    for sid, replacement in _TRACK_C_SUPERSEDED.items():
        if sid in registry:
            meta = dict(registry[sid].metadata)
            meta["deprecated"] = True
            meta["superseded_by"] = replacement
            meta["lifecycle"] = "frozen_superseded"
            registry[sid] = replace(registry[sid], metadata=meta)
    for sid in _TRACK_A_FROZEN:
        if sid in registry:
            meta = dict(registry[sid].metadata)
            meta["deprecated"] = True
            meta["lifecycle"] = "frozen_archived"
            registry[sid] = replace(registry[sid], metadata=meta)

    fingerprint = _source_hash(Path(project_root))
    # The catalog is the single place that stamps concrete strategy entries;
    # the core runtime records these values but never knows strategy code.

    # Alpha-Governor v8.0 finalized dual strategies (0-seed pure-equity + unlevered 3-sleeve multi-asset)
    registry[alpha_governor_fortress_v8.STRATEGY_ID] = StrategySpec(
        strategy_id=alpha_governor_fortress_v8.STRATEGY_ID,
        version=alpha_governor_fortress_v8.STRATEGY_VERSION,
        builder=_adapt(build_alpha_governor_fortress_v8),
        card_path=cards / f"{alpha_governor_fortress_v8.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=alpha_governor_fortress_v8.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": alpha_governor_fortress_v8.FAMILY,
            "track": "alpha_governor_v8_pure_equity",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
            "research_evidence": (
                "Alpha-Governor v8.0 0-seed Eq_Blend (Static-9 InvVol*IR + 2D Ind*ROE, 30M liq, SqrtCapWt): "
                "2023-09..2026-12 OOS NetAnn +12.79%, SR 0.80, MaxDD -13.77%, TO 3.15x."
            ),
        },
    )
    registry[alpha_governor_multiasset_3sleeve_v8.STRATEGY_ID] = StrategySpec(
        strategy_id=alpha_governor_multiasset_3sleeve_v8.STRATEGY_ID,
        version=alpha_governor_multiasset_3sleeve_v8.STRATEGY_VERSION,
        builder=_adapt(build_alpha_governor_multiasset_3sleeve_v8),
        card_path=cards / f"{alpha_governor_multiasset_3sleeve_v8.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_open",
        hold_days=alpha_governor_multiasset_3sleeve_v8.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": alpha_governor_multiasset_3sleeve_v8.FAMILY,
            "track": "alpha_governor_v8_multiasset",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
            "research_evidence": (
                "Alpha-Governor v8.0 Unlevered 3-Sleeve (A-Alpha + Overseas 513100/513500/510900 + Gold 518880) "
                "+ MA60->Treasury (511260/511090): 2023-09..2026-12 OOS NetAnn +17.53%, SR 1.70, MaxDD -8.53%, "
                "placebo p_SR=0.0099; 2018-04..2026-12 9Y NetAnn +9.47%, SR 1.03, MaxDD -14.09%."
            ),
        },
    )


    # Alpha-Governor v9.1 deterministic rolling stock-space Ward clustering pure-equity strategy
    registry[alpha_governor_cluster_v9.STRATEGY_ID] = StrategySpec(
        strategy_id=alpha_governor_cluster_v9.STRATEGY_ID,
        version=alpha_governor_cluster_v9.STRATEGY_VERSION,
        builder=_adapt(build_alpha_governor_cluster_v9),
        card_path=cards / f"{alpha_governor_cluster_v9.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=alpha_governor_cluster_v9.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": alpha_governor_cluster_v9.FAMILY,
            "track": "alpha_governor_v9_stock_clustering",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
            "research_evidence": (
                "Alpha-Governor v9.1 0-seed Rolling Ward Clustering (blend=0.25, ind_cap=0.20, cluster_cap=0.35) "
                "+ Execution-Aligned Causal Attribution: 9Y True-PIT ZZ800 (2018-07..2026-12, 15.5bp 1-way) "
                "Tot +142.99%, CAGR +11.59%, SR 0.742, MDD -20.13%, Calmar 0.576, TO 2.92x; "
                "3xCost SR 0.633, T+2 Delay SR 0.744."
            ),
        },
    )


    # V8b Core-4 Stratified Multi-Pool Multi-Factor + Orthogonal MoneyFlow + Causal Crowding Brake
    registry[stratified_multifactor_v8b.STRATEGY_ID] = StrategySpec(
        strategy_id=stratified_multifactor_v8b.STRATEGY_ID,
        version=stratified_multifactor_v8b.STRATEGY_VERSION,
        builder=_adapt(build_stratified_multifactor_v8b),
        card_path=cards / f"{stratified_multifactor_v8b.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=stratified_multifactor_v8b.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": stratified_multifactor_v8b.FAMILY,
            "track": "stratified_multifactor_v8b",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
            "research_evidence": (
                "V8b Core-4 Stratified Multi-Pool + 20% Lowdin-Orthogonal MONEY_FLOW + ModBuf45 "
                "+ Lagged Causal Crowding Brake: 300 real stratified A-shares 10Y OOS (2017-2026) "
                "MoTO 44.9%, Long CAGR +19.29% (SR 0.86), Beta-Hedged CAGR +14.44% (SR 1.73, MDD -11.77%); "
                "all +/-30% parameter plateau checks stable."
            ),
        },
    )

    # Alpha-Governor v10.1 zero-dependency static 3-sleeve offensive + defensive-core hybrid
    registry[alpha_governor_v101_hybrid.STRATEGY_ID] = StrategySpec(
        strategy_id=alpha_governor_v101_hybrid.STRATEGY_ID,
        version=alpha_governor_v101_hybrid.STRATEGY_VERSION,
        builder=_adapt(build_alpha_governor_v101_hybrid),
        card_path=cards / f"{alpha_governor_v101_hybrid.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=alpha_governor_v101_hybrid.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": alpha_governor_v101_hybrid.FAMILY,
            "track": "alpha_governor_v101_static_hybrid",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
            "research_evidence": (
                "Alpha-Governor v10.1 Zero-Dependency Static 3-Sleeve Hybrid (Stage-1 Avoidance + "
                "Bounded [0,1] Rank + 50% Defensive Core + Pool Allowlist): Full-A 2025-2026 Strict Limit-Lock "
                "ZZ800 CAGR +15.64%, SR 1.149, Calmar 1.483, MDD -10.55%, Beta 0.66, TO 3.72x; "
                "survives Top-80 @ 50bps 1-way (+5.08% Jensen Alpha)."
            ),
        },
    )


    # Right-side trend quality momentum 20d buffered offensive engine (atk_v0200 Gap #1)
    registry[right_trend_quality_mom_20d.STRATEGY_ID] = StrategySpec(
        strategy_id=right_trend_quality_mom_20d.STRATEGY_ID,
        version=right_trend_quality_mom_20d.VERSION,
        builder=_adapt(build_right_trend_quality_mom_20d),
        card_path=cards / f"{right_trend_quality_mom_20d.STRATEGY_ID}.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=right_trend_quality_mom_20d.HOLD_DAYS,
        uses_market_data_provider=True,
        metadata={
            "family": right_trend_quality_mom_20d.FAMILY,
            "track": "atk_v0200_right_trend",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
        },
    )

    registry["right_trend_spear_top8_10d_v1"] = StrategySpec(
        strategy_id="right_trend_spear_top8_10d_v1",
        version="v1",
        builder=_build_right_trend_spear_top8_10d,
        card_path=cards / "right_trend_spear_top8_10d_v1.yaml",
        role="Window",
        default_weight=0.0,
        entry_model="next_vwap",
        hold_days=10,
        uses_market_data_provider=True,
        metadata={
            "family": right_trend_quality_mom_20d.FAMILY,
            "track": "high_attack_spear",
            "source_quality": "local_contract_v1",
            "known_at_policy": "T_after_close",
        },
    )

    from .builder_handover import exported_specs

    for exported in exported_specs(project_root):
        if exported.strategy_id in registry:
            raise ValueError(f"duplicate exported strategy: {exported.strategy_id}")
        registry[exported.strategy_id] = exported

    return {
        sid: replace(
            spec,
            plugin_distribution=PLUGIN_DISTRIBUTION,
            plugin_version=PLUGIN_VERSION,
            plugin_api_version="1",
            plugin_source_hash=fingerprint,
        )
        for sid, spec in registry.items()
    }


def _validate_card(spec: StrategySpec, card: dict[str, object]) -> None:
    if not card.get("schema_version"):
        raise ValueError(f"strategy card missing schema_version for {spec.strategy_id}")
    expected = {
        "strategy_id": spec.strategy_id,
        "version": spec.version,
        "signal_definition.hold_days": spec.hold_days,
        "execution.entry_model": spec.entry_model,
        "admission.requested_role": spec.role,
    }
    actual = {
        "strategy_id": card.get("strategy_id"),
        "version": card.get("version"),
        "signal_definition.hold_days": sig_def.get("hold_days") if isinstance((sig_def := card.get("signal_definition")), dict) else None,
        "execution.entry_model": exec_def.get("entry_model") if isinstance((exec_def := card.get("execution")), dict) else None,
        "admission.requested_role": adm_def.get("requested_role") if isinstance((adm_def := card.get("admission")), dict) else None,
    }
    mismatches = [
        f"{field}: card={actual[field]!r}, registry={value!r}"
        for field, value in expected.items()
        if actual[field] != value
    ]
    if mismatches:
        raise ValueError(f"strategy card mismatch for {spec.strategy_id}: " + "; ".join(mismatches))


def resolve_registry(project_root: Path, strategy_ids: list[str] | None = None) -> list[StrategySpec]:
    registry = build_registry(project_root)
    selected = list(registry) if strategy_ids is None else strategy_ids
    unknown = sorted(set(selected) - set(registry))
    if unknown:
        raise KeyError(f"unregistered strategies: {', '.join(unknown)}")
    if len(selected) != len(set(selected)):
        raise ValueError("duplicate strategy ids are not allowed")
    for sid in selected:
        spec = registry[sid]
        if not spec.card_path.exists():
            raise FileNotFoundError(f"strategy card missing: {spec.card_path}")
        card = load_card(spec.card_path).raw
        _validate_card(spec, card)
    return [registry[sid] for sid in selected]


class StrategyCatalog:
    """Aggregate extension exposed through the core plugin discovery API."""

    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions"
    version = "0.1.1"

    @staticmethod
    def build_registry(project_root: Path) -> dict[str, StrategySpec]:
        return build_registry(project_root)

    @staticmethod
    def resolve_registry(project_root: Path, strategy_ids: list[str] | None = None) -> list[StrategySpec]:
        return resolve_registry(project_root, strategy_ids)


plugin = StrategyCatalog()
