"""Adversarial regression tests for Audit 08 confirmed P0/P1 fixes (A08-01 through A08-10)."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from scripts.run_daily_paper_ci import (
    check_a_share_trading_day,
    is_first_trading_day_of_month,
)
from short_alpha_admission.commands import paper as paper_cmd
from short_alpha_admission.commands._common import resolve_runtime_paths
from short_alpha_admission.config import (
    apply_overrides,
    config_sha256,
    default_app_config,
    resolved_trade_date,
    validate_config,
)
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission.config.card_loader import load_card, validate_card_against_runtime
from short_alpha_admission.contracts.signals import normalise_signals, validate_signals
from short_alpha_admission.paper.main import _prior_account_context
from short_alpha_admission.workflows.daily import portfolio_session_check, retry
from short_alpha_admission.workflows.paper import execution_contract
from short_alpha_admission_extensions.commands import data_refresh as ext_data_refresh
from short_alpha_admission_extensions.strategies.csi500_ind_pv_val import build_csi500_ind_pv_val_20d
from short_alpha_admission_extensions.strategies.factor_utils import filter_tradable_pit
from short_alpha_admission_extensions.strategies.low_turnover_core import build_val_lowvol_liquid_20d
from short_alpha_admission_extensions.strategies.small_cap_funnel import apply_small_cap_funnel
from short_alpha_admission_extensions.strategies.sniper_panic_pcr_breadth import (
    build_sniper_panic_pcr_breadth,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# A08-01 [P0]: Frozen Book execution_contract must freeze & enforce
# min_active_fill_ratio and max_active_lot_too_small_ratio
# ---------------------------------------------------------------------------

def test_a08_01_frozen_book_rejects_fill_and_lot_ratio_override(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    app = default_app_config(PROJECT_ROOT)
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    contract = execution_contract(runtime, app)
    assert "min_active_fill_ratio" in contract
    assert "max_active_lot_too_small_ratio" in contract
    assert contract["min_active_fill_ratio"] == app.paper.min_active_fill_ratio
    assert contract["max_active_lot_too_small_ratio"] == app.paper.max_active_lot_too_small_ratio

    # Simulate a frozen book with default contract, then tamper via --set
    book_dir = tmp_path / "state" / "short_alpha_review" / "paper" / "test_book_a08_01"
    session_dir = book_dir / "sessions" / "trade_date=2026-09-08"
    session_dir.mkdir(parents=True)
    (book_dir / "book_config.json").write_text(
        json.dumps({"book_kind": "FORWARD", "execution_contract": contract}),
        encoding="utf-8",
    )
    (session_dir / "manifest.json").write_text(
        json.dumps({"status": "COMPLETE"}),
        encoding="utf-8",
    )
    pd.DataFrame([
        {"requested_notional": 10000.0, "filled_notional": 5000.0, "reject_reason": "LOT_TOO_SMALL"},
    ]).to_parquet(session_dir / "fills.parquet", index=False)

    tampered_app, _ = apply_overrides(
        app,
        ["paper.min_active_fill_ratio=0.0", "paper.max_active_lot_too_small_ratio=1.0"],
    )
    with pytest.raises(RuntimeError, match="execution contract changed after book freeze"):
        portfolio_session_check(session_dir, tampered_app)


# ---------------------------------------------------------------------------
# A08-02 [P0]: Strategy/factor modules must NOT silently swallow st_flags_pit,
# stock_basic, or stk_limit read failures
# ---------------------------------------------------------------------------

class _ExplodingSafetyProvider:
    """Returns valid price/basic data but raises OSError on safety datasets."""

    def __init__(self, fail_datasets: set[str]) -> None:
        self.fail_datasets = fail_datasets
        dates = pd.bdate_range("2024-09-02", periods=160)
        codes = [f"sz.000{i:03d}" for i in range(1, 15)]
        rows = []
        for dt in dates:
            for idx, code in enumerate(codes):
                px = 10.0 + idx * 0.5
                rows.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "open": px,
                    "high": px * 1.02,
                    "low": px * 0.98,
                    "close": px,
                    "pre_close": px,
                    "pct_chg": 0.0,
                    "volume_shares": 10_000_000.0,
                    "amount_cny": 200_000_000.0,
                    "adj_factor": 1.0,
                    "turnover_rate": 2.0,
                    "pb": 1.5,
                    "pe_ttm": 15.0,
                    "circ_mv": 500_000.0,
                    "circ_mv_cny": 5_000_000_000.0,
                    "total_mv": 600_000.0,
                    "industry": "电子",
                    "name": f"股票{idx}",
                    "list_date": "2020-01-01",
                    "delist_date": None,
                    "up_limit": px * 1.1,
                    "down_limit": px * 0.9,
                })
        self._frame = pd.DataFrame(rows)

    def universe(self, pool: str, as_of=None) -> list[str]:
        return sorted(self._frame["stock_code"].unique())

    def read(self, dataset_id: str, request=None) -> pd.DataFrame:
        if dataset_id in self.fail_datasets:
            raise OSError(f"corrupt parquet for {dataset_id}")
        if dataset_id in {"stock_daily", "daily_basic"}:
            return self._frame.copy()
        if dataset_id in {"universe_csi1000_pit", "universe_csi500_pit"}:
            return self._frame[["stock_code", "trade_date"]].copy()
        if dataset_id == "stock_basic":
            return self._frame[["stock_code", "name", "industry", "list_date", "delist_date"]].drop_duplicates("stock_code")
        if dataset_id == "industry_pit":
            df = self._frame[["stock_code", "trade_date", "industry"]].copy()
            df["industry_name"] = df["industry"]
            return df
        if dataset_id == "stk_limit":
            return self._frame[["stock_code", "trade_date", "up_limit", "down_limit"]].copy()
        if dataset_id == "st_flags_pit":
            df = self._frame[["stock_code", "trade_date"]].copy()
            df["is_st_pit"] = False
            return df
        return pd.DataFrame()


def test_a08_02_factor_utils_fails_closed_on_st_flags_pit_error() -> None:
    provider = _ExplodingSafetyProvider({"st_flags_pit"})
    panel = provider._frame[["stock_code", "trade_date", "close", "amount_cny", "volume_shares"]].head(10).copy()
    with pytest.raises(OSError, match="st_flags_pit"):
        filter_tradable_pit(panel, provider, "2025-01-02", "2025-02-01")


def test_a08_02_small_cap_funnel_fails_closed_on_stock_basic_and_stk_limit_error() -> None:
    provider_sb = _ExplodingSafetyProvider({"stock_basic"})
    panel = provider_sb._frame[["stock_code", "trade_date", "close", "amount_cny", "volume_shares"]].copy()
    with pytest.raises(OSError, match="stock_basic"):
        apply_small_cap_funnel(panel, data_provider=provider_sb, start="2025-01-02", end="2025-05-01")

    provider_lim = _ExplodingSafetyProvider({"stk_limit"})
    panel_with_list = provider_lim._frame[
        ["stock_code", "trade_date", "close", "amount_cny", "volume_shares", "list_date", "delist_date"]
    ].copy()
    with pytest.raises(OSError, match="stk_limit"):
        apply_small_cap_funnel(panel_with_list, data_provider=provider_lim, start="2025-01-02", end="2025-05-01")


def test_a08_02_strategies_fail_closed_on_st_flags_pit_error() -> None:
    provider = _ExplodingSafetyProvider({"st_flags_pit"})
    with pytest.raises(OSError, match="st_flags_pit"):
        build_val_lowvol_liquid_20d(PROJECT_ROOT, "2025-02-01", "2025-05-01", data_provider=provider)
    with pytest.raises(OSError, match="st_flags_pit"):
        build_csi500_ind_pv_val_20d(PROJECT_ROOT, "2025-02-01", "2025-05-01", data_provider=provider)
    with pytest.raises(OSError, match="st_flags_pit"):
        build_sniper_panic_pcr_breadth(PROJECT_ROOT, "2025-02-01", "2025-05-01", data_provider=provider)


# ---------------------------------------------------------------------------
# A08-03 [P0]: structure_repair_buf_v1 card must declare data.sources,
# risk_budget, ownership; card_loader must fail closed when active allocation
# has no max_portfolio_weight
# ---------------------------------------------------------------------------

def test_a08_03_structure_repair_buf_v1_card_contract_and_loader_guard(tmp_path: Path) -> None:
    card_path = (
        PROJECT_ROOT
        / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards/structure_repair_buf_v1.yaml"
    )
    card = load_card(card_path)
    logical_names = {src.get("logical_name") for src in card.data_sources}
    assert {"stock_daily", "daily_basic", "stk_limit", "st_flags_pit", "universe_csi1000_pit"}.issubset(
        logical_names
    )
    assert card.max_portfolio_weight is not None and card.max_portfolio_weight >= 0.07
    assert "ownership" in card.raw and card.raw["ownership"].get("owner")

    # Card without risk_budget must fail closed when positive allocation is validated
    bad_card_path = tmp_path / "no_budget.yaml"
    bad_card_path.write_text(
        "\n".join([
            "strategy_id: dummy_strat",
            "version: v1",
            "signal_definition:",
            "  hold_days: 5",
            "execution:",
            "  entry_model: next_vwap",
            "admission:",
            "  requested_role: Core",
        ]),
        encoding="utf-8",
    )
    bad_card = load_card(bad_card_path)
    with pytest.raises(ValueError, match="max_portfolio_weight"):
        validate_card_against_runtime(
            bad_card,
            strategy_id="dummy_strat",
            version="v1",
            hold_days=5,
            entry_model="next_vwap",
            role="Core",
            allocation=0.10,
        )


# ---------------------------------------------------------------------------
# A08-04 [P0]: _prior_account_context must fail closed on corrupt parquet
# ---------------------------------------------------------------------------

def test_a08_04_prior_account_context_fails_closed_on_corrupt_holdings(tmp_path: Path, monkeypatch) -> None:
    book = tmp_path / "book"
    sess = book / "sessions" / "trade_date=2026-09-07"
    sess.mkdir(parents=True)
    (sess / "holdings.parquet").write_bytes(b"NOT_A_PARQUET_FILE")
    monkeypatch.setattr(
        "short_alpha_admission.paper.main._verified_committed_sessions",
        lambda _book: [sess],
    )
    with pytest.raises(RuntimeError, match="failed to read prior session artifact"):
        _prior_account_context(book)


# ---------------------------------------------------------------------------
# A08-05 [P1]: SAA_DATA_ROOT must not mutate config_sha256; SAA_STATE_ROOT
# must be honored by RunConfig.output_root
# ---------------------------------------------------------------------------

def test_a08_05_env_paths_preserve_config_sha256_and_honor_state_root(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("SAA_STATE_ROOT", raising=False)
    base_runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    app_a = default_app_config(PROJECT_ROOT)
    app_b = replace(app_a, paths=replace(app_a.paths, data_root=tmp_path / "other_data"))
    rt_a = resolve_runtime_paths(base_runtime, app_a)
    rt_b = resolve_runtime_paths(base_runtime, app_b)
    assert config_sha256(rt_a) == config_sha256(rt_b)

    custom_state = tmp_path / "custom_state_root"
    monkeypatch.setenv("SAA_STATE_ROOT", str(custom_state))
    relocated = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    assert str(relocated.output_root).startswith(str(custom_state.resolve()))


# ---------------------------------------------------------------------------
# A08-06 [P1]: validate_signals must enforce side in {long, flat}, non-empty
# source_quality/source_artifact, schema_version prefix, PK uniqueness, and
# signal_instance in daily target_weight sum groupby
# ---------------------------------------------------------------------------

def _make_valid_signal_df(**overrides) -> pd.DataFrame:
    base = pd.DataFrame([
        {
            "signal_date": "2026-09-08",
            "stock_code": "sz.000001",
            "target_weight": 0.6,
            "side": "long",
            "signal_instance": "close",
        },
    ])
    df = normalise_signals(
        base,
        strategy_id="s1",
        version="v1",
        hold_days=5,
        signal_type="ranking",
        source_quality="local_contract_v1",
        source_artifact="test_artifact",
        entry_model="next_vwap",
    )
    for k, v in overrides.items():
        df[k] = v
    return df


def test_a08_06_validate_signals_contract_enforcement() -> None:
    # flat must be allowed; short must be rejected
    flat_df = _make_valid_signal_df(side="flat", target_weight=0.0)
    validate_signals(flat_df)

    short_df = _make_valid_signal_df(side="short")
    with pytest.raises(ValueError, match="side"):
        validate_signals(short_df)

    # empty source_quality / source_artifact must be rejected
    with pytest.raises(ValueError, match="source_quality"):
        validate_signals(_make_valid_signal_df(source_quality=""))
    with pytest.raises(ValueError, match="source_artifact"):
        validate_signals(_make_valid_signal_df(source_artifact=""))

    # duplicate primary key must be rejected
    dup_df = pd.concat([_make_valid_signal_df(target_weight=0.3), _make_valid_signal_df(target_weight=0.3)], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate"):
        validate_signals(dup_df)

    # separate signal_instance on same day each summing <= 1.0 must be allowed
    inst_a = _make_valid_signal_df(signal_instance="open", target_weight=0.6)
    inst_b = _make_valid_signal_df(signal_instance="close", target_weight=0.6)
    validate_signals(pd.concat([inst_a, inst_b], ignore_index=True))


# ---------------------------------------------------------------------------
# A08-07 [P1]: validate_app_config and validate_config bounds & enum checks
# ---------------------------------------------------------------------------

def test_a08_07_config_validation_bounds() -> None:
    app = default_app_config(PROJECT_ROOT)
    for bad_override in (
        "paper.paper_slippage_bps=-1",
        "paper.min_active_fill_ratio=1.5",
        "paper.max_active_lot_too_small_ratio=-0.1",
        "paper.history_days=0",
        "paper.book_kind=INVALID",
        "paper.max_daily_zero_signal_streak=-1",
        "refresh.sleep_seconds=-0.5",
        "refresh.max_stocks=0",
        "refresh.backfill_start=not-a-date",
    ):
        with pytest.raises(ValueError):
            apply_overrides(app, [bad_override])

    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)
    bad_scenario = replace(runtime.scenarios[0], min_commission_cny=-5.0)
    with pytest.raises(ValueError, match="min_commission_cny|notional|commission"):
        validate_config(replace(runtime, scenarios=(bad_scenario, *runtime.scenarios[1:])))
    bad_pos = replace(runtime.portfolio_risk, min_position_notional_cny=-100.0)
    with pytest.raises(ValueError, match="min_position_notional_cny|notional"):
        validate_config(replace(runtime, portfolio_risk=bad_pos))
    bad_ord = replace(runtime.portfolio_risk, min_order_notional_cny=-100.0)
    with pytest.raises(ValueError, match="min_order_notional_cny|notional"):
        validate_config(replace(runtime, portfolio_risk=bad_ord))


# ---------------------------------------------------------------------------
# A08-08 [P1]: RefreshConfig flags (publish/verify/resume/refresh_slow_sources_if_stale)
# and RetryConfig timeout enforcement
# ---------------------------------------------------------------------------

def test_a08_08_refresh_flags_and_retry_timeout(tmp_path: Path, monkeypatch) -> None:
    app = default_app_config(PROJECT_ROOT)
    runtime = ConfigCatalog.run_config("unified_portfolio_v1", project_root=PROJECT_ROOT)

    # 1) retry timeout enforcement
    fast_app = replace(app, retry=replace(app.retry, max_attempts=3, delay_seconds=0.05))
    calls = {"n": 0}

    def slow_fail():
        calls["n"] += 1
        time.sleep(0.06)
        raise RuntimeError("transient")

    with pytest.raises(TimeoutError):
        retry(slow_fail, fast_app, timeout_seconds=0.04)

    # 2) run_runtime_refresh respects refresh_slow_sources_if_stale=False and publish=False
    slow_called = {"n": 0}
    publish_called = {"n": 0}
    run_publish_args: list[bool] = []

    monkeypatch.setattr(ext_data_refresh, "_token", lambda _p: "dummy-token")
    monkeypatch.setattr(ext_data_refresh, "_completed_open_dates", lambda _d, _t: ["2026-09-08"])
    monkeypatch.setattr(ext_data_refresh, "_missing_receipt_dates", lambda *_a, **_k: ["2026-09-08"])
    monkeypatch.setattr(ext_data_refresh, "_sync_pit_dependencies", lambda *_a, **_k: None)
    monkeypatch.setattr(
        ext_data_refresh,
        "_refresh_profile_slow_pit",
        lambda *_a, **_k: slow_called.__setitem__("n", slow_called["n"] + 1),
    )
    monkeypatch.setattr(
        ext_data_refresh,
        "publish_existing_release",
        lambda *_a, **_k: publish_called.__setitem__("n", publish_called["n"] + 1),
    )

    class _FakeRefresher:
        def __init__(self, *_a, **_k):
            pass

        def run(self, date_value, *, datasets=None, publish=True):
            run_publish_args.append(bool(publish))
            res = MagicMock()
            res.status = "DATA_READY"
            res.results = ()
            return res

    monkeypatch.setattr(ext_data_refresh, "DailyRefresh", _FakeRefresher)
    monkeypatch.setattr(ext_data_refresh, "TushareDailySource", lambda _pro: MagicMock())

    fake_ts = MagicMock()
    monkeypatch.setitem(__import__("sys").modules, "tushare", fake_ts)

    settings = replace(
        app.refresh,
        action="sync",
        publish=False,
        verify=False,
        refresh_slow_sources_if_stale=False,
    )
    result = ext_data_refresh.run_runtime_refresh(
        PROJECT_ROOT, tmp_path / "data", runtime, "2026-09-08", settings,
    )
    assert result["status"] == "DATA_READY"
    assert slow_called["n"] == 0
    assert publish_called["n"] == 0
    assert run_publish_args == [False]


# ---------------------------------------------------------------------------
# A08-09 [P1]: paper.action=replay must honor app.paper.book_kind & history_days
# ---------------------------------------------------------------------------

def test_a08_09_paper_replay_honors_book_kind_and_history_days(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SAA_PROJECT_ROOT", str(PROJECT_ROOT))
    monkeypatch.setenv("SAA_STATE_ROOT", str(tmp_path / "state"))
    captured: dict[str, object] = {}

    def fake_run_due_session(**kwargs):
        captured.update(kwargs)
        sess = tmp_path / "state" / "fake_session"
        sess.mkdir(parents=True, exist_ok=True)
        (sess / "manifest.json").write_text(json.dumps({"status": "COMPLETE"}), encoding="utf-8")
        return sess

    monkeypatch.setattr(paper_cmd, "run_due_session", fake_run_due_session)
    rc = paper_cmd.main([
        "--date", "2026-09-08",
        "--set", "paper.action=replay",
        "--set", "paper.book_kind=REHEARSAL",
        "--set", "paper.history_days=30",
    ])
    assert rc == 0
    assert captured.get("book_kind") == "REHEARSAL"
    assert captured.get("history_start") == "2026-08-09"


# ---------------------------------------------------------------------------
# A08-10 [P1]: trade_cal read failures must fail closed in resolved_trade_date
# and scripts/run_daily_paper_ci.py
# ---------------------------------------------------------------------------

def test_a08_10_trade_cal_errors_fail_closed(tmp_path: Path) -> None:
    cal_dir = tmp_path / "tushare" / "trade_cal"
    cal_dir.mkdir(parents=True)
    (cal_dir / "all.parquet").write_bytes(b"CORRUPT_PARQUET")

    with pytest.raises(RuntimeError, match="trade calendar"):
        resolved_trade_date(None, data_root=tmp_path)

    with pytest.raises(RuntimeError, match="trade calendar"):
        check_a_share_trading_day("2026-10-08", tmp_path, allow_remote_lookup=False)

    with pytest.raises(RuntimeError, match="trade calendar"):
        is_first_trading_day_of_month("2026-10-08", tmp_path)

    # Missing calendar with no remote lookup must also fail closed (not fail open as True)
    empty_data = tmp_path / "empty_data"
    empty_data.mkdir()
    is_open, reason = check_a_share_trading_day("2026-10-01", empty_data, allow_remote_lookup=False)
    assert is_open is False
    assert reason
