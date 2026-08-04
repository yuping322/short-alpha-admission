"""Post-run review and admission decision calculations."""
# Package exports intentionally re-export the stable historical surface.
# ruff: noqa: F401,F403

from .combination import add_one_board, combination_board
from .core import (
    _best_year_contribution,
    _top_n_day_contribution,
    _top_n_name_contribution,
    _weak_period_regime_tags,
    add_evidence_status,
    max_drawdown,
    metrics,
    pnl_correlation,
    strategy_board,
    strategy_board_extended,
)
from .decision import decision_table
from .disposition import strategy_disposition_board
from .execution_quality import capacity_board, execution_board
from .gate import *
from .health import health_check_board
from .lhb import lhb_diagnosis_board, lhb_horizon_diagnosis_board
from .overlap import drawdown_overlap, holding_overlap, overlap_risk_board, pnl_overlap
from .periods import add_period_label, period_board, yearly_board
from .style import style_attribution
