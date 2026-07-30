"""Tests for pit_st.py — PIT ST flag reconstruction from namechange data.

Item 3a — Historical ST PIT.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pandas as pd
import pytest

_HERE = Path(__file__).resolve().parent.parent
_SRC = _HERE / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from short_alpha_admission.pit_st import (
    _is_st_name,
    build_pit_st_flags,
)


# ── Tests: _is_st_name ───────────────────────────────────────────────────

class TestIsStName:
    """_is_st_name() — detect ST/*ST in security names."""

    def test_st_detected(self):
        assert _is_st_name("ST康美")
        assert _is_st_name("ST康得新")
        assert _is_st_name("*ST盐湖")
        assert _is_st_name("*ST众泰")

    def test_not_st(self):
        assert not _is_st_name("贵州茅台")
        assert not _is_st_name("宁德时代")
        assert not _is_st_name("中国平安")
        assert not _is_st_name("")

    def test_case_insensitive(self):
        assert _is_st_name("st康美")
        assert _is_st_name("St康得新")
        assert _is_st_name("*st盐湖")


# ── Tests: build_pit_st_flags (mock data) ────────────────────────────────

@pytest.fixture
def mock_namechange_dir():
    """Create temporary namechange parquet files."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        namechange_dir = root / "data" / "tushare" / "namechange"
        namechange_dir.mkdir(parents=True, exist_ok=True)

        # Stock A: was ST from 2024-01-01 to 2024-06-30
        df_a = pd.DataFrame({
            "name": ["ST贵州茅台", "贵州茅台"],
            "ann_date": ["2023-12-20", "2024-07-01"],
            "start_date": ["2024-01-01", "2024-07-01"],
            "end_date": [pd.NaT, pd.NaT],
        })
        df_a.to_parquet(namechange_dir / "sh_600519.parquet", index=False)

        # Stock B: never ST
        df_b = pd.DataFrame({
            "name": ["宁德时代", "CATL宁德时代"],
            "ann_date": ["2020-06-15", "2022-08-01"],
            "start_date": ["2020-06-15", "2022-08-01"],
            "end_date": [pd.NaT, "2024-12-31"],
        })
        df_b.to_parquet(namechange_dir / "sz_300750.parquet", index=False)

        yield root


class TestBuildPitStFlags:
    """build_pit_st_flags() — daily PIT ST flag generation."""

    def test_returns_dataframe_with_required_columns(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519", "sz.300750"],
            start="2024-01-01", end="2024-12-31",
        )
        assert isinstance(flags, pd.DataFrame)
        assert set(flags.columns) == {"stock_code", "trade_date", "is_st_pit"}
        assert len(flags) > 0

    def test_st_flag_true_during_st_period(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519"],
            start="2024-03-01", end="2024-03-31",
        )
        stock_a = flags[flags.stock_code.eq("sh.600519")]
        assert not stock_a.empty
        assert stock_a["is_st_pit"].all()

    def test_st_flag_false_after_st_removed(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519"],
            start="2024-08-01", end="2024-08-31",
        )
        stock_a = flags[flags.stock_code.eq("sh.600519")]
        assert not stock_a.empty
        # After 2024-07-01, name changed back to "贵州茅台", is_st_pit should be False
        assert not stock_a["is_st_pit"].any()

    def test_never_st_code(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            ["sz.300750"],
            start="2024-01-01", end="2024-06-30",
        )
        stock_b = flags[flags.stock_code.eq("sz.300750")]
        assert not stock_b.empty
        assert not stock_b["is_st_pit"].any()

    def test_missing_namechange_fallback(self, tmp_path):
        """Code with no namechange data falls back to static snapshot."""
        # Empty directory with no namechange data
        namechange_dir = tmp_path / "data" / "tushare" / "namechange"
        namechange_dir.mkdir(parents=True, exist_ok=True)
        # Create empty stock_basic fallback
        stock_basic_dir = tmp_path / "data" / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "name": ["平安银行"],
            "is_st_static": [False],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        flags = build_pit_st_flags(
            tmp_path,
            ["sz.000001"],
            start="2024-01-01", end="2024-01-31",
        )
        assert isinstance(flags, pd.DataFrame)
        assert "is_st_pit" in flags.columns
        # Should not be in ST period (static is False)
        stock = flags[flags.stock_code.eq("sz.000001")]
        assert not stock.empty
        assert stock["trade_date"].notna().all()
        assert len(stock) == len(pd.date_range("2024-01-01", "2024-01-31", freq="B"))

    def test_missing_namechange_fallback_accepts_data_root(self, tmp_path):
        """Providers pass the canonical data root, not its project parent."""
        data_root = tmp_path / "data"
        stock_basic_dir = data_root / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "name": ["平安银行"],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        flags = build_pit_st_flags(
            data_root,
            ["sz.000001"],
            start="2024-01-01", end="2024-01-02",
        )

        assert len(flags) == 2
        assert not flags["is_st_pit"].any()

    def test_partial_namechange_coverage_uses_static_flag_for_missing_code(self, mock_namechange_dir):
        """A code missing history must not be silently classified as non-ST."""
        stock_basic_dir = mock_namechange_dir / "data" / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sh.600519", "sz.002199"],
            "name": ["贵州茅台", "*ST东晶"],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        flags = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519", "sz.002199"],
            start="2024-03-01", end="2024-03-04",
        )

        missing_history = flags[flags.stock_code.eq("sz.002199")]
        assert len(missing_history) == 2
        assert missing_history["is_st_pit"].all()

    def test_empty_codes(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            [],
            start="2024-01-01", end="2024-01-31",
        )
        assert flags.empty
