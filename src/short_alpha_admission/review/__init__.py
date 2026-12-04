"""Post-run review and admission decision calculations."""
from __future__ import annotations

from importlib import import_module

_EXPORTS: dict[str, tuple[str, str]] = {
    "add_one_board": (".combination", "add_one_board"),
    "combination_board": (".combination", "combination_board"),
    "_best_year_contribution": (".core", "_best_year_contribution"),
    "_top_n_day_contribution": (".core", "_top_n_day_contribution"),
    "_top_n_name_contribution": (".core", "_top_n_name_contribution"),
    "_weak_period_regime_tags": (".core", "_weak_period_regime_tags"),
    "add_evidence_status": (".core", "add_evidence_status"),
    "max_drawdown": (".core", "max_drawdown"),
    "metrics": (".core", "metrics"),
    "strategy_board": (".core", "strategy_board"),
    "strategy_board_extended": (".core", "strategy_board_extended"),
    "decision_table": (".decision", "decision_table"),
    "strategy_disposition_board": (".disposition", "strategy_disposition_board"),
    "capacity_board": (".execution_quality", "capacity_board"),
    "execution_board": (".execution_quality", "execution_board"),
    "health_check_board": (".health", "health_check_board"),
    "lhb_diagnosis_board": (".lhb", "lhb_diagnosis_board"),
    "lhb_horizon_diagnosis_board": (".lhb", "lhb_horizon_diagnosis_board"),
    "drawdown_overlap": (".overlap", "drawdown_overlap"),
    "holding_overlap": (".overlap", "holding_overlap"),
    "overlap_risk_board": (".overlap", "overlap_risk_board"),
    "pnl_overlap": (".overlap", "pnl_overlap"),
    "add_period_label": (".periods", "add_period_label"),
    "period_board": (".periods", "period_board"),
    "yearly_board": (".periods", "yearly_board"),
    "build_alpha_similarity_board": (".similarity", "build_alpha_similarity_board"),
    "check_new_strategy_duplicate": (".similarity", "check_new_strategy_duplicate"),
    "style_attribution": (".style", "style_attribution"),
}


def __getattr__(name: str):
    if name in _EXPORTS:
        module_name, attr = _EXPORTS[name]
        module = import_module(module_name, __name__)
        value = getattr(module, attr)
        globals()[name] = value
        return value
    gate = import_module(".gate", __name__)
    if hasattr(gate, name):
        value = getattr(gate, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

