"""Generate synthetic review board CSV fixtures for schema contract tests.

Produces 7 board CSVs in tests/fixtures/review_output/ using the same
synthetic data patterns as the test fixtures in test_review_schema.py.

Run once (or whenever board schemas change) to regenerate:
    .venv/bin/python tests/generate_fixture_csvs.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.review import (
    strategy_board,
    strategy_board_extended,
    add_evidence_status,
)
from short_alpha_admission.review.periods import period_board, yearly_board
from short_alpha_admission.review.overlap import overlap_risk_board
from short_alpha_admission.review.combination import (
    combination_board,
)
from short_alpha_admission.review.execution_quality import execution_board, capacity_board
from short_alpha_admission.review.gate import gate_board
from short_alpha_admission.review.style import style_attribution
from short_alpha_admission.review.decision import decision_table
from short_alpha_admission.review.artifact_names import review_artifact_filename
from short_alpha_admission.config import PeriodSpec


def _generate_all(output_dir: Path) -> dict[str, pd.DataFrame]:
    """Generate all review board DataFrames and write them to output_dir."""
    np.random.seed(42)

    # ── Synthetic data matching test fixtures ──
    dates = pd.date_range("2024-01-01", periods=260, freq="B")
    sids = [f"strat_{i}" for i in range(8)]

    # daily_pnl
    rows = []
    for sid in sids:
        returns = np.random.randn(len(dates)) * 0.01
        positions = np.random.randint(0, 15, len(dates))
        cap_usage = np.where(positions > 0, np.random.uniform(0.3, 0.9, len(dates)), 0.0)
        for i, d in enumerate(dates):
            active = bool(positions[i] > 0)
            net_r = float(returns[i]) if active else 0.0
            cost_drag = 0.0015 if active else 0.0
            rows.append({
                "strategy_id": sid,
                "strategy_version": "v1",
                "trade_date": d,
                "net_return": net_r,
                "gross_return": net_r + cost_drag,
                "scenario_id": "primary",
                "active_positions": int(positions[i]),
                "capital_usage": float(cap_usage[i]),
                "net_excess": net_r * 0.95,
                "full_benchmark_excess": net_r * 0.98,
                "is_active": active,
            })
    daily_pnl = pd.DataFrame(rows)

    # holdings (subset of strategies)
    np.random.seed(7)
    stock_pool = [f"sz.{str(i).zfill(6)}" for i in range(30)]
    hold_sids = sids[:4]
    hold_dates = dates[:60]
    hold_rows = []
    for sid in hold_sids:
        for d in hold_dates:
            selected = np.random.choice(stock_pool, size=10, replace=False)
            w = np.random.dirichlet(np.ones(10))
            for stock, weight in zip(selected, w):
                hold_rows.append({
                    "strategy_id": sid,
                    "strategy_version": "v1",
                    "trade_date": pd.Timestamp(d),
                    "stock_code": stock,
                    "weight": weight,
                    "entry_price": 10.0 + np.random.randn(),
                })
    holdings = pd.DataFrame(hold_rows)

    # executions
    np.random.seed(13)
    exec_rows = []
    for sid in sids:
        for d in dates:
            n_signals = np.random.randint(3, 10)
            for _ in range(n_signals):
                can_enter = bool(np.random.random() > 0.2)
                req_notional = float(np.random.uniform(1e5, 1e7))
                fill_ratio = float(np.random.uniform(0.5, 1.0)) if can_enter else 0.0
                filled_notional = req_notional * fill_ratio
                gap_draw = float(np.random.random())
                if gap_draw < 0.03:
                    open_gap = -0.10
                elif gap_draw > 0.97:
                    open_gap = 0.10
                else:
                    open_gap = float(np.random.uniform(-0.02, 0.02))
                exec_rows.append({
                    "strategy_id": sid,
                    "strategy_version": "v1",
                    "scenario_id": "primary",
                    "signal_date": d,
                    "stock_code": f"sz.{str(np.random.randint(1, 1001)).zfill(6)}",
                    "can_enter": can_enter,
                    "fill_ratio": fill_ratio,
                    "requested_notional": req_notional,
                    "filled_notional": filled_notional,
                    "open_gap": open_gap,
                    "entry_price": float(np.random.uniform(8.0, 50.0)),
                    "reject_reason": "" if can_enter else "insufficient_liquidity",
                    "participation_rate": 0.02,
                })
    executions = pd.DataFrame(exec_rows)

    period_config = PeriodSpec(
        research=("2023-01-01", "2024-03-31"),
        validation=("2024-04-01", "2024-06-30"),
        lockbox=("2024-07-01", "2024-12-31"),
    )

    eng_status = pd.DataFrame({
        "strategy_id": sids,
        "engineering_status": np.random.choice(["COMPLETE", "WARN", "FAILED"], size=8),
        "data_status": np.random.choice(["PASS", "WARN", "BLOCK"], size=8),
        "data_issues": [""] * 8,
        "trial_census_status": np.random.choice(["complete", "partial", "missing"], size=8),
    })

    # ── Generate boards ──
    boards = {}

    # Add evidence_status to boards that need it
    sb = strategy_board(daily_pnl)
    sb = add_evidence_status(sb)
    boards["single_strategy_board"] = strategy_board_extended(daily_pnl, holdings=holdings)
    # Re-apply evidence_status to extended board
    boards["single_strategy_board"]["evidence_status"] = sb["evidence_status"].values

    boards["period_board"] = period_board(daily_pnl, period_config)
    boards["period_board"] = add_evidence_status(boards["period_board"])

    boards["yearly_board"] = yearly_board(daily_pnl)
    boards["yearly_board"] = add_evidence_status(boards["yearly_board"])

    boards["overlap_risk_board"] = overlap_risk_board(daily_pnl)

    # Combo marginal (leave-one-out + add_one)
    sids_subset = sids[:4]
    weights = {sid: 1.0 / len(sids_subset) for sid in sids_subset}
    boards["combo_marginal_board"] = combination_board(daily_pnl[daily_pnl["strategy_id"].isin(sids_subset)], weights)

    boards["execution_cost_board"] = execution_board(executions, daily_pnl, period_config)
    boards["execution_cost_board"] = add_evidence_status(boards["execution_cost_board"])

    boards["capacity_board"] = capacity_board(executions, daily_pnl, period_config)

    boards["style_attribution_board"] = style_attribution(holdings)

    boards["gate_review_board"] = gate_board(daily_pnl, gate_signals=None, periods=[
        {"label": "total", "start": "2023-01-01", "end": "2024-12-31"},
    ])

    sb_small = strategy_board(daily_pnl)
    pb_small = period_board(daily_pnl, period_config)
    boards["decision_table"] = decision_table(sb_small, pb_small, eng_status)

    # ── Write CSVs ──
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, df in boards.items():
        path = output_dir / review_artifact_filename(name)
        df.to_csv(path, index=False)
        print(f"  wrote {path.name}  ({len(df)} rows, {len(df.columns)} cols)")

    return boards


def main():
    output_dir = Path(__file__).resolve().parent / "fixtures" / "review_output"
    print(f"Generating review board fixtures in {output_dir}...")
    boards = _generate_all(output_dir)
    print(f"Done — {len(boards)} boards generated.")


if __name__ == "__main__":
    main()
