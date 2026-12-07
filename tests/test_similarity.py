from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.review.similarity import (
    SimilarityThresholds,
    build_alpha_similarity_board,
    check_new_strategy_duplicate,
)


def _make_signals(strategy_id: str, dates: list[str], codes: list[str], scores: list[float]) -> pd.DataFrame:
    rows = []
    for d in dates:
        for code, score in zip(codes, scores):
            rows.append({
                "strategy_id": strategy_id,
                "signal_date": d,
                "stock_code": code,
                "score": score,
            })
    return pd.DataFrame(rows)


def test_similarity_detects_exact_duplicate_and_blocks_onboarding() -> None:
    dates = [f"2026-10-{d:02d}" for d in range(1, 16)]
    codes = [f"sh.6000{i:02d}" for i in range(10)]
    scores = [float(i) for i in range(10)]

    s1 = _make_signals("strat_a", dates, codes, scores)
    s2 = _make_signals("strat_clone", dates, codes, scores)
    ret = pd.DataFrame(
        {"strat_a": np.linspace(-0.02, 0.02, 15), "strat_clone": np.linspace(-0.02, 0.02, 15)},
        index=pd.to_datetime(dates),
    )

    allowed, board = check_new_strategy_duplicate(
        "strat_clone", s2, s1, daily_returns=ret,
        family_map={"strat_a": "fam_a", "strat_clone": "fam_b"},
    )
    assert allowed is False
    assert len(board) == 1
    assert board.loc[0, "relation_class"] == "EXACT_DUPLICATE"
    assert board.loc[0, "mean_jaccard"] == 1.0


def test_similarity_separates_market_beta_from_alpha_redundancy() -> None:
    rng = np.random.default_rng(42)
    dates = [f"2026-10-{d:02d}" for d in range(1, 26)]
    dt_index = pd.to_datetime(dates)
    bench = pd.Series(rng.normal(0.0, 0.03, len(dates)), index=dt_index)
    # Two strategies share strong market beta (raw corr > 0.85) but orthogonal alpha & disjoint stocks
    alpha_a = pd.Series(rng.normal(0.0, 0.008, len(dates)), index=dt_index)
    alpha_b = pd.Series(rng.normal(0.0, 0.008, len(dates)), index=dt_index)
    ret = pd.DataFrame({"strat_a": bench + alpha_a, "strat_b": bench + alpha_b})

    s_a = _make_signals("strat_a", dates, [f"sh.6000{i:02d}" for i in range(10)], list(range(10)))
    s_b = _make_signals("strat_b", dates, [f"sz.0000{i:02d}" for i in range(10)], list(range(10)))
    board = build_alpha_similarity_board(
        pd.concat([s_a, s_b], ignore_index=True),
        daily_returns=ret,
        benchmark_returns=bench,
        family_map={"strat_a": "fam_a", "strat_b": "fam_b"},
    )
    row = board.iloc[0]
    assert row["raw_return_corr"] > 0.80
    assert abs(row["residual_return_corr"]) < 0.50
    assert row["mean_jaccard"] == 0.0
    assert row["relation_class"] in {"DISTINCT", "CONDITIONALLY_DISTINCT"}


def test_similarity_flags_cross_family_behavioral_redundancy() -> None:
    dates = [f"2026-10-{d:02d}" for d in range(1, 16)]
    dt_index = pd.to_datetime(dates)
    bench = pd.Series(np.zeros(len(dates)), index=dt_index)
    common_alpha = np.sin(np.arange(len(dates))) * 0.01
    ret = pd.DataFrame(
        {"strat_a": common_alpha, "strat_b": common_alpha * 1.05 + 0.0005},
        index=dt_index,
    )
    s_a = _make_signals("strat_a", dates, [f"sh.6000{i:02d}" for i in range(10)], list(range(10)))
    s_b = _make_signals("strat_b", dates, [f"sh.6000{i:02d}" for i in range(5, 15)], list(range(10)))

    allowed, board = check_new_strategy_duplicate(
        "strat_b", s_b, s_a, daily_returns=ret, benchmark_returns=bench,
        family_map={"strat_a": "fam_a", "strat_b": "fam_b"},
        thresholds=SimilarityThresholds(min_common_days=10),
    )
    assert allowed is True  # redundant is governed by family cap, not hard-blocked as exact clone
    assert board.iloc[0]["relation_class"] == "BEHAVIORALLY_REDUNDANT"


def test_similarity_handles_low_exposure_beta_without_spurious_residual_corr() -> None:
    rng = np.random.default_rng(7)
    dates = [f"2026-10-{d:02d}" for d in range(1, 26)]
    dt_index = pd.to_datetime(dates)
    bench = pd.Series(rng.normal(0.0, 0.03, len(dates)), index=dt_index)
    # Two low-exposure sleeves (beta ~ 0.25) with independent alphas; naive (r - bench)
    # would inject -0.75 * bench into both and produce >0.95 spurious correlation.
    alpha_a = pd.Series(rng.normal(0.0, 0.005, len(dates)), index=dt_index)
    alpha_b = pd.Series(rng.normal(0.0, 0.005, len(dates)), index=dt_index)
    ret = pd.DataFrame({"strat_a": 0.25 * bench + alpha_a, "strat_b": 0.25 * bench + alpha_b})

    s_a = _make_signals("strat_a", dates, [f"sh.6000{i:02d}" for i in range(10)], list(range(10)))
    s_b = _make_signals("strat_b", dates, [f"sz.0000{i:02d}" for i in range(10)], list(range(10)))
    board = build_alpha_similarity_board(
        pd.concat([s_a, s_b], ignore_index=True),
        daily_returns=ret,
        benchmark_returns=bench,
        family_map={"strat_a": "fam_a", "strat_b": "fam_b"},
    )
    row = board.iloc[0]
    assert abs(row["residual_return_corr"]) < 0.45
    assert row["relation_class"] in {"DISTINCT", "CONDITIONALLY_DISTINCT"}


def test_add_alpha_similarity_board_writes_staging_csv(tmp_path) -> None:
    from types import SimpleNamespace

    from short_alpha_admission.review.artifact_names import review_artifact_filename
    from short_alpha_admission.workflows.integration import add_alpha_similarity_board

    dates = [f"2026-10-{d:02d}" for d in range(1, 16)]
    s_a = _make_signals("strat_a", dates, [f"sh.6000{i:02d}" for i in range(6)], list(range(6)))
    s_b = _make_signals("strat_b", dates, [f"sz.0000{i:02d}" for i in range(6)], list(range(6)))
    pd.concat([s_a, s_b], ignore_index=True).to_parquet(tmp_path / "signals.parquet", index=False)

    daily = pd.concat([
        pd.DataFrame({"strategy_id": "strat_a", "trade_date": pd.to_datetime(dates), "net_return": np.linspace(-0.01, 0.01, 15)}),
        pd.DataFrame({"strategy_id": "strat_b", "trade_date": pd.to_datetime(dates), "net_return": np.linspace(0.01, -0.01, 15)}),
    ], ignore_index=True)
    specs = [
        SimpleNamespace(strategy_id="strat_a", metadata={"family": "fam_a"}),
        SimpleNamespace(strategy_id="strat_b", metadata={"family": "fam_b"}),
    ]

    add_alpha_similarity_board(
        staging=tmp_path,
        specs=specs,
        daily=daily,
        provider=None,
        config=SimpleNamespace(start="2026-10-01", end="2026-10-15"),
    )

    out_path = tmp_path / review_artifact_filename("alpha_similarity_board")
    assert out_path.is_file()
    board = pd.read_csv(out_path)
    assert len(board) == 1
    assert board.loc[0, "relation_class"] == "DISTINCT"
    assert board.loc[0, "family_a"] == "fam_a"
    assert board.loc[0, "family_b"] == "fam_b"


