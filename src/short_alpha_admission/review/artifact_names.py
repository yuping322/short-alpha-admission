"""Canonical review artifact filename mapping.

The schema names describe the logical board contract.  The filenames are the
stable run artifacts produced and consumed by the runner/reporting pipeline.
"""

from __future__ import annotations

REVIEW_ARTIFACT_FILENAMES: dict[str, str] = {
    "single_strategy_board": "review_single_strategy_board.csv",
    "period_board": "review_period_board.csv",
    "yearly_board": "review_yearly_board.csv",
    "execution_cost_board": "review_execution_board.csv",
    "capacity_board": "review_capacity_board.csv",
    "tradability_board": "review_tradability_board.csv",
    "overlap_risk_board": "review_overlap_risk_board.csv",
    "alpha_similarity_board": "review_alpha_similarity_board.csv",
    "holding_overlap_board": "review_holding_overlap.csv",
    "gate_review_board": "review_gate_board.csv",
    "activation_gate_board": "review_activation_gate_board.csv",
    "style_attribution_board": "review_style_attribution_board.csv",
    "combo_marginal_board": "review_combo_marginal_board.csv",
    "portfolio_contribution_board": "review_portfolio_contribution_board.csv",
    "health_check_board": "review_health_check_board.csv",
    "lhb_diagnosis_board": "review_lhb_diagnosis.csv",
    "decision_table": "decision_table.csv",
}


def review_artifact_filename(canonical_name: str) -> str:
    """Return the stable CSV artifact filename for a canonical review table."""
    return REVIEW_ARTIFACT_FILENAMES[canonical_name]
