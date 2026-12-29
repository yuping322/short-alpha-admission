from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.paper import (
    _apply_paper_fill_price,
    _missing_open_sessions,
    _next_trade_date,
    _paper_execution_config,
    _chain_session_nav,
    _zero_signal_diagnostic,
    enhance_daily_pnl,
    paper_preflight,
    run_paper_daily,
    _ensure_state_from_session,
    _prices,
    _write_rollup,
)
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.evidence import SESSION_ARTIFACTS


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _seal_rehearsal_session(session: Path, trade_date: str, **manifest_fields) -> None:
    """Build a minimal but cryptographically valid immutable test session."""
    parquet_names = {name for name in SESSION_ARTIFACTS if name.endswith(".parquet")}
    csv_names = {name for name in SESSION_ARTIFACTS if name.endswith(".csv")}
    for name in parquet_names:
        path = session / name
        if not path.exists():
            pd.DataFrame().to_parquet(path, index=False)
    for name in csv_names:
        path = session / name
        if not path.exists():
            pd.DataFrame().to_csv(path, index=False)
    manifest = {
        "book_kind": "REHEARSAL", "status": "COMPLETE", "trade_date": trade_date,
        **manifest_fields,
    }
    manifest["artifacts"] = {
        name: sha256_file(session / name) for name in SESSION_ARTIFACTS
    }
    (session / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_missing_open_sessions_detects_a_skipped_exchange_day() -> None:
    class Provider:
        def read(self, dataset_id, request):
            assert dataset_id == "trade_calendar"
            return pd.DataFrame({
                "trade_date": pd.to_datetime(["2026-07-23", "2026-07-24", "2026-07-27"]),
                "is_open": [1, 1, 1],
            })

    assert _missing_open_sessions(Provider(), "2026-07-23", "2026-07-27") == ["2026-07-24"]


def test_next_trade_date_uses_exchange_calendar_not_weekday_fallback() -> None:
    class Provider:
        def read(self, dataset_id, request):
            assert dataset_id == "trade_calendar"
            return pd.DataFrame({
                "trade_date": pd.to_datetime(["2026-10-02", "2026-10-05", "2026-10-09"]),
                "is_open": [0, 0, 1],
            })

    assert _next_trade_date(Provider(), pd.Timestamp("2026-09-30")) == pd.Timestamp("2026-10-09")


def test_next_trade_date_fails_closed_without_calendar() -> None:
    class Provider:
        def read(self, dataset_id, request):
            return pd.DataFrame()

    with pytest.raises(RuntimeError, match="trade calendar"):
        _next_trade_date(Provider(), pd.Timestamp("2026-09-30"))


def test_paper_fill_price_is_distinct_from_model_and_not_double_charged() -> None:
    executions = pd.DataFrame([{
        "entry_price": 100.0, "filled_shares": 100.0,
        "requested_shares": 100.0,
        "requested_notional": 10000.0, "filled_notional": 10000.0,
        "filled_weight": 0.01, "capital_base_cny": 100000.0,
        "entry_cost": 0.0006, "exit_cost": 0.0006, "side": "long",
        "can_enter": True,
    }])
    paper = _apply_paper_fill_price(executions, 5.0)
    assert paper.loc[0, "model_entry_price"] == 100.0
    assert paper.loc[0, "paper_fill_price"] == pytest.approx(100.05)
    assert paper.loc[0, "entry_price"] == pytest.approx(100.05)
    assert paper.loc[0, "entry_cost"] == pytest.approx(0.000595)
    assert paper.loc[0, "fill_ratio"] == pytest.approx(1.0)
    assert paper.loc[0, "share_fill_ratio"] == pytest.approx(1.0)
    assert paper.loc[0, "notional_fill_ratio"] == pytest.approx(1.0005)


def test_paper_prices_fail_closed_when_pit_st_coverage_is_missing() -> None:
    class Provider:
        def read(self, dataset_id, _request):
            date = pd.Timestamp("2026-07-28")
            if dataset_id == "stock_daily":
                return pd.DataFrame([{
                    "stock_code": "sh.600000", "trade_date": date, "open": 10.0,
                    "high": 11.0, "low": 9.0, "close": 10.0,
                    "volume_shares": 1000.0, "amount_cny": 10000.0,
                }])
            if dataset_id == "stk_limit":
                return pd.DataFrame([{
                    "stock_code": "sh.600000", "trade_date": date,
                    "up_limit": 11.0, "down_limit": 9.0,
                }])
            if dataset_id == "st_flags_pit":
                return pd.DataFrame(columns=["stock_code", "trade_date", "is_st_pit"])
            raise AssertionError(dataset_id)

    signals = pd.DataFrame({"stock_code": ["sh.600000"]})
    with pytest.raises(RuntimeError, match="point-in-time ST flags"):
        _prices(Provider(), signals, "2026-07-28", "2026-07-28")


def test_daily_pnl_receives_price_level_attribution() -> None:
    pnl = pd.DataFrame([{
        "strategy_id": "s", "trade_date": pd.Timestamp("2025-01-02"), "net_return": 0.01,
    }])
    executions = pd.DataFrame([{
        "strategy_id": "s", "entry_date": pd.Timestamp("2025-01-02"),
        "filled_shares": 100.0, "model_entry_price": 100.0, "paper_fill_price": 100.05,
        "can_enter": True,
    }])
    result = enhance_daily_pnl(pnl, executions, 100000.0)
    assert result.loc[0, "model_entry_price"] == pytest.approx(100.0)
    assert result.loc[0, "paper_entry_price"] == pytest.approx(100.05)
    assert result.loc[0, "paper_slippage_pnl_impact"] == pytest.approx(0.00005)


def test_daily_paper_nav_chains_from_last_immutable_session(tmp_path: Path) -> None:
    book = tmp_path / "book"
    prior = book / "sessions" / "trade_date=2026-08-05"
    prior.mkdir(parents=True)
    pd.DataFrame([{
        "strategy_id": "alpha", "strategy_version": "v1", "scenario_id": "base",
        "trade_date": pd.Timestamp("2026-08-05"), "net_return": 0.02, "nav": 1.037245,
    }]).to_parquet(prior / "daily_pnl.parquet", index=False)
    _seal_rehearsal_session(prior, "2026-08-05")
    reconstructed_today = pd.DataFrame([{
        "strategy_id": "alpha", "strategy_version": "v1", "scenario_id": "base",
        "trade_date": pd.Timestamp("2026-08-06"), "net_return": -0.01,
        "nav": 1.01,
    }])

    result = _chain_session_nav(book, reconstructed_today, "2026-08-06")

    assert result.loc[0, "nav"] == pytest.approx(1.037245 * 0.99)


def test_zero_signal_diagnostic_names_closed_industry_gates() -> None:
    observations = pd.DataFrame([{
        "trade_date": "2026-08-12", "gate_open": False,
        "gate_limit_hot": True, "gate_trend_recovery": True,
        "gate_pcr_below_mean": False,
    }])

    assert _zero_signal_diagnostic(observations, "2026-08-12") == (
        "industry_gate_closed:pcr_below_mean"
    )


def test_zero_signal_diagnostic_respects_weekly_rebalance_contract() -> None:
    assert _zero_signal_diagnostic(pd.DataFrame(), "2026-08-12", "weekly") == (
        "rebalance_not_due:weekly"
    )


def test_forward_execution_uses_profile_eligibility_and_stop_controls() -> None:
    config = run_config("forward_paper_daily_v9", project_root=PROJECT_ROOT)

    execution = _paper_execution_config(
        config, cost=0.0015, capital_base_cny=2_000_000.0,
        min_amount_cny=20_000_000.0, max_open_gap=0.07,
        participation_rate=0.02, entry_model="next_vwap", paper_slippage_bps=5.0,
    )

    assert execution.block_static_st is True
    assert execution.block_b_share is True
    assert execution.block_star_board is True
    assert execution.block_entry_suspended is True
    assert execution.block_entry_limit_locked is True
    assert execution.stop_loss_pct == config.primary.stop_loss_pct
    assert execution.trailing_stop_pct == config.primary.trailing_stop_pct


@pytest.fixture
def local_market_root(monkeypatch) -> Path:
    # These integration cases exercise the LocalTushare adapter (including
    # its ST flag hook). The runtime resolves its data root independently.
    root = _data_root().resolve()
    monkeypatch.setenv("SAA_DATA_ROOT", str(root))
    monkeypatch.setenv("SAA_DATA_PROVIDER", "local_tushare")
    return root


def _data_root() -> Path:
    root = Path(os.environ.get("SAA_TEST_DATA_ROOT", PROJECT_ROOT / "data")).expanduser()
    if not root.exists():
        pytest.skip("requires a local market-data release; set SAA_TEST_DATA_ROOT")
    return root


def test_daily_paper_uses_provider_and_keeps_an_isolated_book(tmp_path: Path, local_market_root: Path) -> None:
    root = local_market_root
    project = PROJECT_ROOT
    health = paper_preflight(root, project, ["industry_heat"], "2025-02-06")
    assert not health.empty
    assert not health.status.eq("BLOCK").any()

    session = run_paper_daily(
        root=root,
        project_root=project,
        strategy_ids=["industry_heat"],
        trade_date="2025-02-06",
        history_start="2025-01-01",
        output_root=tmp_path,
        run_id="forward_paper_test",
    )
    assert session == tmp_path / "forward_paper_test" / "sessions" / "trade_date=2025-02-06"
    assert (session / "data_health.parquet").exists()
    assert (session / "strategy_status.csv").exists()
    assert (tmp_path / "forward_paper_test" / "paper_daily_pnl.parquet").exists()
    assert (tmp_path / "forward_paper_test" / "paper_rollup_summary.csv").exists()

    repeated = run_paper_daily(
        root=root,
        project_root=project,
        strategy_ids=["industry_heat"],
        trade_date="2025-02-06",
        history_start="2025-01-01",
        output_root=tmp_path,
        run_id="forward_paper_test",
    )
    assert repeated == session
    status = pd.read_csv(session / "strategy_status.csv")
    assert status.loc[0, "strategy_id"] == "industry_heat"


def test_daily_paper_settles_only_the_preceding_session_orders(tmp_path: Path, local_market_root: Path, monkeypatch) -> None:
    def complete_non_st_flags(_self, request):
        dates = pd.date_range(request.start, request.end, freq="D")
        frame = pd.MultiIndex.from_product(
            [request.stock_codes, dates], names=["stock_code", "trade_date"],
        ).to_frame(index=False)
        frame["is_st_pit"] = False
        return frame, [], []

    monkeypatch.setattr(LocalTushareProvider, "_st_flags_pit", complete_non_st_flags)
    root = local_market_root
    project = PROJECT_ROOT
    first = run_paper_daily(
        root=root, project_root=project, strategy_ids=["moneyflow_repair"],
        trade_date="2025-02-06", history_start="2025-01-01",
        output_root=tmp_path, run_id="two_day_rehearsal",
    )
    assert len(pd.read_parquet(first / "planned_orders.parquet")) > 0
    assert pd.read_parquet(first / "fills.parquet").empty

    second = run_paper_daily(
        root=root, project_root=project, strategy_ids=["moneyflow_repair"],
        trade_date="2025-02-07", history_start="2025-01-01",
        output_root=tmp_path, run_id="two_day_rehearsal",
    )
    fills = pd.read_parquet(second / "fills.parquet")
    assert not fills.empty
    assert fills["signal_date"].eq(pd.Timestamp("2025-02-06")).all()
    assert fills["entry_date"].eq(pd.Timestamp("2025-02-07")).all()
    assert (second / "paper_report.html").exists()


def test_daily_paper_attaches_regime_observation_without_applying_it(tmp_path: Path, local_market_root: Path) -> None:
    root = local_market_root
    project = PROJECT_ROOT
    regime = tmp_path / "regime"
    regime.mkdir()
    (regime / "regime_snapshot.json").write_text(json.dumps({"status": "STRESS"}), encoding="utf-8")
    (regime / "activation_candidate_plan.csv").write_text("strategy_id,recommended_action\nindustry_heat,PAUSE\n", encoding="utf-8")
    (regime / "manifest.json").write_text(json.dumps({"schema_version": "regime_check/1.0"}), encoding="utf-8")

    session = run_paper_daily(
        root=root, project_root=project, strategy_ids=["industry_heat"],
        trade_date="2025-02-06", history_start="2025-01-01",
        output_root=tmp_path, run_id="regime_attached", regime_check_dir=regime,
    )
    assert (session / "regime_snapshot.json").exists()
    manifest = json.loads((session / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["regime_check"]["application"] == "OBSERVE_ONLY"


def test_rollup_ignores_uncommitted_session_and_state_repairs_to_latest_commit(tmp_path: Path) -> None:
    book = tmp_path / "book"
    first = book / "sessions" / "trade_date=2026-07-28"
    second = book / "sessions" / "trade_date=2026-07-29"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    pd.DataFrame([{"strategy_id": "alpha", "trade_date": "2026-07-28"}]).to_parquet(first / "signals.parquet", index=False)
    pd.DataFrame([{"strategy_id": "alpha", "trade_date": "2026-07-29"}]).to_parquet(second / "signals.parquet", index=False)
    _seal_rehearsal_session(first, "2026-07-28", config_sha256="first")
    _seal_rehearsal_session(second, "2026-07-29", config_sha256="second")
    # A staging-like directory has no manifest and must never enter rollups.
    uncommitted = book / "sessions" / "trade_date=2026-07-30"
    uncommitted.mkdir()
    pd.DataFrame([{"strategy_id": "alpha", "trade_date": "2026-07-30"}]).to_parquet(uncommitted / "signals.parquet", index=False)
    _write_rollup(book, run_id="book", strategies=["alpha"])
    rollup = pd.read_parquet(book / "paper_signal_log.parquet")
    assert rollup["trade_date"].astype(str).tolist() == ["2026-07-28", "2026-07-29"]
    _ensure_state_from_session(book, first, config_sha256="first")
    state = json.loads((book / "state.json").read_text(encoding="utf-8"))
    assert state["last_session"] == str(second)
