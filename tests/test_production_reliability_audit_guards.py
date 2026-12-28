"""Production reliability audit regressions and repo-wide AST/workflow guards."""
from __future__ import annotations

import ast
import json
import math
from pathlib import Path
import subprocess
import tempfile

import numpy as np
import pandas as pd
import pytest
import yaml

from short_alpha_admission.data.api import zscore
from short_alpha_admission.data.release import _mandatory_daily_health
from short_alpha_admission.execution.accounting import _bar_adjusted_return, _precompute_stock_sessions
from short_alpha_admission.execution.forensics_gate import apply_forensics_gate
from types import SimpleNamespace
from short_alpha_admission.execution.risk import attach_pit_industry, attach_pit_style_metrics
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.execution.small_cap_adapter import SmallCapConfig, build_small_cap_rebalance_plan
from short_alpha_admission.infrastructure.dates import (
    SHANGHAI_TZ,
    normalize_trade_date_series,
    parse_trade_date,
    shanghai_now,
    shanghai_today_iso,
)
from short_alpha_admission.infrastructure.files import (
    atomic_copy_file,
    atomic_write_csv,
    atomic_write_parquet,
)
from short_alpha_admission.refresh.orchestrator import DailyRefresh
from short_alpha_admission_extensions.data_sources.refresh_validate import validate

ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = [ROOT / "src", ROOT / "extensions" / "src", ROOT / "scripts"]


def _iter_python_files(roots: list[Path]) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        if root.exists():
            files.extend(sorted(root.rglob("*.py")))
    return files


# ---------------------------------------------------------------------------
# Repo-wide AST & Workflow Guards
# ---------------------------------------------------------------------------


def test_ast_all_json_dumps_enforce_allow_nan_false() -> None:
    violations: list[str] = []
    for py in _iter_python_files(SCAN_ROOTS):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr in {"dump", "dumps"}
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "json"
                ):
                    kw = {k.arg: k.value for k in node.keywords if k.arg}
                    an = kw.get("allow_nan")
                    if not (isinstance(an, ast.Constant) and an.value is False):
                        violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: json.{node.func.attr}")
    assert not violations, "json.dump/dumps missing allow_nan=False:\n" + "\n".join(violations)


def test_ast_no_naive_datetime_now_or_today() -> None:
    violations: list[str] = []
    for py in _iter_python_files(SCAN_ROOTS):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr == "utcnow":
                    violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: utcnow()")
                elif attr == "now" and isinstance(node.func.value, ast.Name) and node.func.value.id == "datetime":
                    has_tz = bool(node.args) or any(k.arg == "tz" for k in node.keywords)
                    if not has_tz:
                        violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: naive datetime.now()")
                elif attr == "today" and isinstance(node.func.value, ast.Name) and node.func.value.id in {"date", "datetime"}:
                    violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: {node.func.value.id}.today()")
    assert not violations, "Naive datetime calls found:\n" + "\n".join(violations)


def test_ast_shanghai_tz_centralized_to_ssot() -> None:
    ssot = ROOT / "src" / "short_alpha_admission" / "infrastructure" / "dates.py"
    violations: list[str] = []
    for py in _iter_python_files([ROOT / "src", ROOT / "extensions" / "src"]):
        if py == ssot:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "ZoneInfo":
                if node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "Asia/Shanghai":
                    violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: raw ZoneInfo('Asia/Shanghai')")
    assert not violations, "Use SHANGHAI_TZ from infrastructure.dates:\n" + "\n".join(violations)


def test_ast_no_direct_non_atomic_writes_in_src_and_scripts() -> None:
    allowed = {ROOT / "src" / "short_alpha_admission" / "infrastructure" / "files.py"}
    violations: list[str] = []
    for py in _iter_python_files(SCAN_ROOTS):
        if py in allowed:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in {"write_text", "write_bytes", "to_parquet"}:
                    violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: .{attr}()")
                elif attr in {"to_csv", "to_json"}:
                    # In-memory serialization (no positional path arg and no path_or_buf kwarg) is fine.
                    has_path = bool(node.args) or any(k.arg == "path_or_buf" for k in node.keywords)
                    if has_path:
                        violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: .{attr}(<path>)")
                elif attr in {"copyfile", "copy2"} and isinstance(node.func.value, ast.Name) and node.func.value.id == "shutil":
                    violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: shutil.{attr}()")
    assert not violations, "Direct non-atomic file writes found:\n" + "\n".join(violations)


def test_ast_all_subprocess_calls_have_timeout() -> None:
    violations: list[str] = []
    for py in _iter_python_files(SCAN_ROOTS):
        tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if (
                    node.func.attr in {"run", "Popen", "check_output", "check_call", "call"}
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                ):
                    kw = {k.arg for k in node.keywords if k.arg}
                    if "timeout" not in kw:
                        violations.append(f"{py.relative_to(ROOT)}:{node.lineno}: subprocess.{node.func.attr}")
    assert not violations, "subprocess calls missing timeout=:\n" + "\n".join(violations)


def test_workflows_and_shell_scripts_strict_mode_and_syntax() -> None:
    for sh in sorted((ROOT / ".github").rglob("*.sh")):
        res = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True, timeout=10)
        assert res.returncode == 0, f"bash -n failed for {sh}: {res.stderr}"
        assert "set -euo pipefail" in sh.read_text(encoding="utf-8"), f"{sh} missing set -euo pipefail"

    for yml in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        data = yaml.safe_load(yml.read_text(encoding="utf-8"))
        for jname, job in (data.get("jobs", {}) or {}).items():
            if not isinstance(job, dict):
                continue
            for idx, step in enumerate(job.get("steps", []) or []):
                run = step.get("run") if isinstance(step, dict) else None
                if not run:
                    continue
                with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as tf:
                    tf.write(run)
                    tpath = Path(tf.name)
                try:
                    res = subprocess.run(["bash", "-n", str(tpath)], capture_output=True, text=True, timeout=10)
                    assert res.returncode == 0, f"bash -n failed for {yml.name}::{jname}::{idx}: {res.stderr}"
                finally:
                    tpath.unlink(missing_ok=True)
                if len(run.strip().splitlines()) > 1:
                    assert "set -euo pipefail" in run, f"{yml.name}::{jname}::{step.get('name', idx)} missing set -euo pipefail"


# ---------------------------------------------------------------------------
# Functional Regression Tests
# ---------------------------------------------------------------------------


def test_atomic_write_parquet_and_csv_reject_inf(tmp_path: Path) -> None:
    bad = pd.DataFrame({"stock_code": ["sh.600000"], "val": [np.inf]})
    pq_target = tmp_path / "bad.parquet"
    csv_target = tmp_path / "bad.csv"
    with pytest.raises(ValueError, match="non-finite"):
        atomic_write_parquet(bad, pq_target)
    with pytest.raises(ValueError, match="non-finite"):
        atomic_write_csv(bad, csv_target)
    assert not pq_target.exists()
    assert not csv_target.exists()


def test_atomic_copy_file_copies_and_preserves_on_failure(tmp_path: Path) -> None:
    src = tmp_path / "src.txt"
    dst = tmp_path / "dst.txt"
    src.write_text("hello", encoding="utf-8")
    atomic_copy_file(src, dst)
    assert dst.read_text(encoding="utf-8") == "hello"
    with pytest.raises(FileNotFoundError):
        atomic_copy_file(tmp_path / "missing.txt", dst)
    assert dst.read_text(encoding="utf-8") == "hello"


def test_zscore_sanitizes_inf_and_overflow_without_runtime_warning() -> None:
    # 1 inf stock in 5000-stock cross-section must not poison the other 4999 stocks
    vals = pd.Series(np.arange(5000, dtype=float))
    vals.iloc[0] = np.inf
    out = zscore(vals)
    assert np.isnan(out.iloc[0])
    assert np.isfinite(out.iloc[1:]).all()
    assert abs(float(out.iloc[1:].mean())) < 1e-9

    # Extreme overflow values must not emit RuntimeWarning
    overflow = pd.Series([1e308, -1e308])
    out2 = zscore(overflow)
    assert (out2 == 0.0).all()


def test_simulator_rejects_inf_entry_price_as_price_missing() -> None:
    prices = pd.DataFrame([
        {
            "stock_code": "sz.000001", "trade_date": "2026-04-01",
            "open": 10.0, "high": 10.5, "low": 9.8, "close": 10.2,
            "vwap": 10.1, "volume_shares": 1_000_000.0, "amount_cny": 20_000_000.0,
            "up_limit": 11.22, "down_limit": 9.18,
        },
        {
            "stock_code": "sz.000001", "trade_date": "2026-04-02",
            "open": 10.3, "high": 10.8, "low": 10.1, "close": 10.5,
            "vwap": np.inf, "volume_shares": 1_000_000.0, "amount_cny": 20_000_000.0,
            "up_limit": 11.22, "down_limit": 9.18,
        },
    ])
    signals = pd.DataFrame([{
        "strategy_id": "s1", "version": "v1", "signal_date": "2026-04-01",
        "stock_code": "sz.000001", "target_weight": 0.1, "hold_days": 5, "side": "long",
    }])
    res = apply_execution(signals, prices, ExecutionConfig(entry_model="next_vwap"))
    assert bool(res.iloc[0]["can_enter"]) is False
    assert res.iloc[0]["reject_reason"] == "PRICE_MISSING"


def test_accounting_sanitizes_non_finite_vwap_and_close() -> None:
    assert math.isnan(_bar_adjusted_return(float("inf"), 10.0, 1.0, 1.0, float("nan")))
    assert math.isnan(_bar_adjusted_return(10.0, float("inf"), 1.0, 1.0, float("nan")))
    sessions = pd.DatetimeIndex(["2026-04-01"])
    prices = pd.DataFrame([{
        "stock_code": "sz.000001", "trade_date": "2026-04-01",
        "open": 10.0, "close": 10.5, "vwap": float("inf"), "volume": 1000.0,
    }])
    pre = _precompute_stock_sessions(prices, sessions, False, False)
    _, _, _, _, _, exit_models = pre["sz.000001"]
    assert float(exit_models["next_vwap"][0][0]) == pytest.approx(10.5)


def test_forensics_gate_vectorized_pit_strictly_enforces_ann_date_lt_signal_date() -> None:
    signals = pd.DataFrame([
        {"signal_date": "2026-04-01", "stock_code": "sh.600000", "target_weight": 0.5},
        {"signal_date": "2026-04-02", "stock_code": "sh.600000", "target_weight": 0.5},
    ])
    forensics = pd.DataFrame([
        {"stock_code": "sh.600000", "ann_date": "2026-04-01", "gate_action": "VETO"},
    ])
    out, summary = apply_forensics_gate(signals, forensics, drop_veto=False)
    assert out.iloc[0]["forensics_gate_action"] == "PASS"
    assert out.iloc[1]["forensics_gate_action"] == "VETO"
    assert summary["vetoed_count"] == 1


def test_small_cap_adapter_rejects_inf_and_none_in_price_map() -> None:
    candidates = pd.DataFrame([{"stock_code": "sz.000001", "score": 1.0, "price": 10.0, "adv20_cny": 5e7}])
    plan = build_small_cap_rebalance_plan(
        candidates,
        SmallCapConfig(capital_cny=100_000.0, max_positions=1),
        price_map={"sz.000001": float("inf"), "sz.000002": None},  # type: ignore[dict-item]
    )
    assert len(plan["targets"]) == 1


def test_risk_pit_attach_handles_all_nat_trade_dates_safely() -> None:
    class _BoomProvider:
        def read(self, *args, **kwargs):
            raise AssertionError("provider.read should not be called on all-NaT dates")

    df = pd.DataFrame([{"stock_code": "sz.000001", "trade_date": "not-a-date"}])
    ind = attach_pit_industry(df, _BoomProvider())
    assert ind.iloc[0]["industry"] == "UNKNOWN"
    style = attach_pit_style_metrics(df, _BoomProvider(), [SimpleNamespace(metric="circ_mv_cny")])
    assert style.iloc[0]["style_data_issue"] == "invalid_or_empty_trade_dates"


def test_refresh_validate_blocks_non_positive_ohlc_and_invalid_moneyflow_units() -> None:
    bad_ohlc = pd.DataFrame([{
        "stock_code": "sz.000001", "trade_date": "2026-04-01",
        "open": 0.0, "high": 10.0, "low": 9.0, "close": 9.5,
    }])
    res_ohlc = validate("stock_daily", bad_ohlc, "2026-04-01")
    assert res_ohlc.status == "BLOCK"
    assert res_ohlc.reason == "invalid_ohlc"

    bad_mf = pd.DataFrame([{
        "stock_code": "sz.000001", "trade_date": "2026-04-01",
        "buy_lg_vol": -100.0, "net_mf_amount_cny": 1000.0,
    }])
    res_mf = validate("moneyflow", bad_mf, "2026-04-01")
    assert res_mf.status == "BLOCK"
    assert res_mf.reason == "invalid_moneyflow_units"


def test_data_release_blocks_invalid_ohlc_and_duplicate_pk() -> None:
    class _FakeProvider:
        def __init__(self, frame: pd.DataFrame) -> None:
            self._frame = frame

        def universe(self, name: str, trade_date: str) -> list[str]:
            return ["sz.000001"]

        def read(self, dataset_id: str, request: object) -> pd.DataFrame:
            if dataset_id == "stock_daily":
                return self._frame.copy()
            if dataset_id == "stk_limit":
                return pd.DataFrame([{"stock_code": "sz.000001", "trade_date": "2026-04-01", "up_limit": 11.0, "down_limit": 9.0}])
            if dataset_id == "st_flags_pit":
                return pd.DataFrame([{"stock_code": "sz.000001", "trade_date": "2026-04-01", "is_st_pit": False}])
            if dataset_id == "daily_basic":
                return pd.DataFrame([{"stock_code": "sz.000001", "trade_date": "2026-04-01", "circ_mv_cny": 1e9, "turnover_rate_f_pct": 1.0}])
            if dataset_id == "moneyflow":
                return pd.DataFrame([{"stock_code": "sz.000001", "trade_date": "2026-04-01", "net_mf_amount_cny": 1e5}])
            if dataset_id == "benchmark_csi1000":
                return pd.DataFrame([{"trade_date": "2026-04-01", "close": 6000.0, "daily_return": 0.01}])
            if dataset_id == "option_pcr":
                return pd.DataFrame([{"trade_date": "2026-04-01", "pcr_volume": 0.8}])
            return pd.DataFrame([{"trade_date": "2026-04-01", "is_open": 1}])

    bad_px = pd.DataFrame([{
        "stock_code": "sz.000001", "trade_date": "2026-04-01",
        "open": -1.0, "high": 10.0, "low": 9.0, "close": 9.5,
        "volume_shares": 1000.0, "amount_cny": 9500.0,
    }])
    board = _mandatory_daily_health(_FakeProvider(bad_px), "2026-04-01")
    row = board.loc[board["dataset_id"] == "stock_daily"].iloc[0]
    assert row["status"] == "BLOCK"
    assert row["reason"] == "mandatory_invalid_ohlc"

    dup_px = pd.DataFrame([
        {
            "stock_code": "sz.000001", "trade_date": "2026-04-01",
            "open": 9.5, "high": 10.0, "low": 9.0, "close": 9.5,
            "volume_shares": 1000.0, "amount_cny": 9500.0,
        },
        {
            "stock_code": "sz.000001", "trade_date": "2026-04-01",
            "open": 9.5, "high": 10.0, "low": 9.0, "close": 9.5,
            "volume_shares": 1000.0, "amount_cny": 9500.0,
        },
    ])
    board_dup = _mandatory_daily_health(_FakeProvider(dup_px), "2026-04-01")
    row_dup = board_dup.loc[board_dup["dataset_id"] == "stock_daily"].iloc[0]
    assert row_dup["status"] == "BLOCK"
    assert row_dup["reason"] == "mandatory_duplicate_primary_key"


def test_daily_refresh_fails_closed_on_corrupt_receipt_ledger(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True)
    receipt_path = data_root / "source_publish_times.json"
    receipt_path.write_text("{corrupt-json", encoding="utf-8")

    class _MinimalSource:
        source_id = "test_source"

        def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
            if dataset_id == "trade_calendar":
                return pd.DataFrame([
                    {"trade_date": "2026-04-01", "is_open": 1},
                    {"trade_date": "2026-04-02", "is_open": 1},
                ])
            return pd.DataFrame([{"trade_date": "2026-04-01", "close": 100.0, "daily_return": 0.01}])

    refresher = DailyRefresh(
        root=tmp_path,
        source=_MinimalSource(),  # type: ignore[arg-type]
        data_root=data_root,
    )
    # DailyRefresh must fail closed when receipt ledger is corrupt rather than silently overwriting it
    try:
        res = refresher.run("2026-04-01", datasets=("trade_calendar",), publish=True)
        assert res.status != "COMPLETE"
    except RuntimeError as exc:
        assert "Corrupt or unreadable source publication receipt ledger" in str(exc)
    # Original corrupt file untouched (not silently overwritten with empty history)
    assert receipt_path.read_text(encoding="utf-8") == "{corrupt-json"


def test_dates_ssot_parse_trade_date_and_normalize_series() -> None:
    assert shanghai_now().tzinfo == SHANGHAI_TZ
    assert len(shanghai_today_iso()) == 10
    assert parse_trade_date("20260401") == "2026-04-01"
    assert parse_trade_date("2026-04-01T15:30:00+08:00") == "2026-04-01"
    with pytest.raises(ValueError):
        parse_trade_date("not-a-date")
    ser = normalize_trade_date_series(pd.Series(["2026-04-01", "2026-04-02"]))
    assert list(ser.dt.strftime("%Y-%m-%d")) == ["2026-04-01", "2026-04-02"]
    assert json.dumps({"ok": 1}, allow_nan=False) == '{"ok": 1}'


def test_forensics_gate_handles_mixed_datetime_resolutions() -> None:
    """Round 3: merge_asof must normalize datetime64[s]/datetime64[us] vs datetime64[ns]."""
    from short_alpha_admission.execution.forensics_gate import apply_forensics_gate

    signals = pd.DataFrame({
        "signal_date": pd.to_datetime(["2026-01-10", "2026-01-10"]).astype("datetime64[ns]"),
        "stock_code": ["000001.SZ", "000002.SZ"],
        "weight": [0.5, 0.5],
    })
    forensics = pd.DataFrame({
        "stock_code": ["000001.SZ", "000002.SZ"],
        "ann_date": pd.to_datetime(["2026-01-05", "2026-01-05"]).astype("datetime64[s]"),
        "gate_action": ["VETO", "REDUCE"],
    })
    out, _stats = apply_forensics_gate(signals, forensics)
    assert list(out["stock_code"]) == ["000002.SZ"]
    assert float(out["weight"].iloc[0]) == pytest.approx(0.25)


def test_dates_ssot_rejects_nat_and_preserves_8digit_yyyymmdd_ints() -> None:
    """Round 4: parse_trade_date must reject pd.NaT/bool/bad-int; normalize_trade_date_series must not parse YYYYMMDD ints as epoch ns."""
    from short_alpha_admission.infrastructure.dates import (
        normalize_trade_date_series,
        parse_trade_date,
    )

    for bad in (pd.NaT, None, True, False, float("nan"), float("inf"), 12345, "20260230", ""):
        with pytest.raises(ValueError):
            parse_trade_date(bad)

    assert parse_trade_date(20260306) == "2026-03-06"
    assert parse_trade_date(20260306.0) == "2026-03-06"
    assert parse_trade_date(pd.Timestamp("2026-03-06 16:30:00", tz="UTC")) == "2026-03-07"

    s_int = normalize_trade_date_series(pd.Series([20260305, 20260306]))
    assert list(s_int) == [pd.Timestamp("2026-03-05"), pd.Timestamp("2026-03-06")]
    assert s_int.dtype == "datetime64[ns]"

    s_tz = normalize_trade_date_series(
        pd.Series(pd.to_datetime(["2026-03-06 16:30:00"]).tz_localize("UTC"))
    )
    assert list(s_tz) == [pd.Timestamp("2026-03-07")]
    assert s_tz.dtype == "datetime64[ns]"


def test_atomic_write_rejects_inf_inside_object_columns(tmp_path: Path) -> None:
    """Round 4: _reject_non_finite_inf must also inspect object-dtype columns for +/-inf."""
    from short_alpha_admission.infrastructure.files import atomic_write_csv

    df = pd.DataFrame({"mixed": [1.0, float("inf"), "ok"], "x": [1, 2, 3]})
    with pytest.raises(ValueError, match="non-finite"):
        atomic_write_csv(df, tmp_path / "bad_obj.csv")


def test_forensics_gate_handles_tz_aware_and_duplicate_index() -> None:
    """Round 4: apply_forensics_gate must handle tz-aware timestamps, 8-digit ints, and duplicate signal indices."""
    from short_alpha_admission.execution.forensics_gate import apply_forensics_gate

    sig = pd.DataFrame(
        {
            "signal_date": pd.to_datetime(["2026-01-10", "2026-01-10"]).tz_localize("Asia/Shanghai"),
            "stock_code": ["000001.SZ", "000002.SZ"],
            "weight": [0.5, 0.5],
        },
        index=[0, 0],
    )
    fg = pd.DataFrame(
        {
            "stock_code": ["000001.SZ", "000002.SZ"],
            "ann_date": [20260105, 20260105],
            "gate_action": ["VETO", "REDUCE"],
        }
    )
    out, _stats = apply_forensics_gate(sig, fg)
    assert list(out["stock_code"]) == ["000002.SZ"]
    assert float(out["weight"].iloc[0]) == pytest.approx(0.25)


def test_release_mandatory_health_blocks_null_pk_and_corrupt_string_ohlc() -> None:
    """Round 4: _mandatory_daily_health must block null PKs, missing OHLC columns, and non-numeric OHLC corruption."""
    from short_alpha_admission.data.release import _mandatory_daily_health

    class _StubProvider:
        def __init__(self, stock_daily_df: pd.DataFrame) -> None:
            self._df = stock_daily_df

        def universe(self, name: str, date: str) -> list[str]:
            return ["000001.SZ", "000002.SZ"]

        def read(self, dataset_id: str, request=None, *args, **kwargs):
            if dataset_id == "stock_daily":
                return self._df.copy()
            return pd.DataFrame()

    # 1. Null primary key (even when universe coverage is 100%)
    df_null_pk = pd.DataFrame({
        "stock_code": ["000001.SZ", "000002.SZ", None],
        "trade_date": [pd.Timestamp("2026-03-06"), pd.Timestamp("2026-03-06"), pd.Timestamp("2026-03-06")],
        "open": [10.0, 10.0, 10.0], "high": [11.0, 11.0, 11.0], "low": [9.0, 9.0, 9.0], "close": [10.5, 10.5, 10.5],
        "volume_shares": [1e5, 1e5, 1e5], "amount_cny": [1e6, 1e6, 1e6],
    })
    res_null = _mandatory_daily_health(_StubProvider(df_null_pk), "2026-03-06")
    row_null = res_null.loc[res_null["dataset_id"] == "stock_daily"].iloc[0]
    assert row_null["status"] == "BLOCK"
    assert "null_primary_key" in str(row_null["reason"])

    # 2. Non-numeric garbage string in OHLC
    df_bad_str = pd.DataFrame({
        "stock_code": ["000001.SZ", "000002.SZ"],
        "trade_date": [pd.Timestamp("2026-03-06"), pd.Timestamp("2026-03-06")],
        "open": ["BAD", 10.0], "high": [11.0, 11.0], "low": [9.0, 9.0], "close": [10.5, 10.5],
        "volume_shares": [1e5, 1e5], "amount_cny": [1e6, 1e6],
    })
    res_bad = _mandatory_daily_health(_StubProvider(df_bad_str), "2026-03-06")
    row_bad = res_bad.loc[res_bad["dataset_id"] == "stock_daily"].iloc[0]
    assert row_bad["status"] == "BLOCK"
    assert "invalid_ohlc" in str(row_bad["reason"])


def test_reconcile_pending_decrements_matched_key_for_duplicate_orders() -> None:
    """Round 5 audit: reconcile_pending must decrement fill_keys[key_d], not leftover loop variable key."""
    from short_alpha_admission.paper.reconcile import reconcile_pending

    pending = pd.DataFrame([
        {"strategy_id": "s1", "stock_code": "sh.600000", "planned_entry_date": "2026-04-02"},
        {"strategy_id": "s1", "stock_code": "sh.600000", "planned_entry_date": "2026-04-02"},
        {"strategy_id": "s1", "stock_code": "sz.000001", "planned_entry_date": "2026-04-02"},
    ])
    today_fills = pd.DataFrame([
        {"strategy_id": "s1", "stock_code": "sh.600000", "entry_date": "2026-04-02"},
        {"strategy_id": "s1", "stock_code": "sz.000001", "entry_date": "2026-04-02"},
    ])
    broken = reconcile_pending(pending, today_fills, "2026-04-02")
    assert len(broken) == 1
    assert broken.iloc[0]["stock_code"] == "sh.600000"


def test_forensics_gate_vectorized_normalizes_whitespace_and_empty_actions() -> None:
    """Round 5 audit: vectorized apply_forensics_gate must normalize whitespace/empty strings like asof_date path."""
    signals = pd.DataFrame([
        {"signal_date": "2026-04-02", "stock_code": "sh.600000", "weight": 0.5},
        {"signal_date": "2026-04-02", "stock_code": "sz.000001", "weight": 0.5},
    ])
    forensics = pd.DataFrame([
        {"stock_code": "sh.600000", "ann_date": "2026-04-01", "gate_action": "  veto  "},
        {"stock_code": "sz.000001", "ann_date": "2026-04-01", "gate_action": "   "},
    ])
    out, summary = apply_forensics_gate(signals, forensics, drop_veto=False)
    assert out.iloc[0]["forensics_gate_action"] == "VETO"
    assert out.iloc[1]["forensics_gate_action"] == "PASS"
    assert summary["vetoed_count"] == 1
    assert summary["pass_count"] == 1

