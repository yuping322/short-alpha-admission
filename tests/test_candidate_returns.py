"""Candidate queue returns helpers."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_cross_asset_returns_from_fixture_run() -> None:
    run = PROJECT_ROOT / "var/candidate_queue/candidate_pipeline_20261208_092626/cross_asset_run"
    if not run.is_dir():
        return
    import sys

    sys.path.insert(0, str(PROJECT_ROOT / "extensions" / "src"))
    from short_alpha_admission_extensions.research.candidate_returns import cross_asset_returns

    row = cross_asset_returns(run, "etf_rate_duration_rotation_v1", "cross_asset", "B")
    assert row.return_status == "computed"
    assert row.n_days > 1000
    assert row.total_return is not None