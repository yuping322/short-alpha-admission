"""Tests for pit_st.py — PIT ST flag reconstruction from namechange data.

Item 3a — Historical ST PIT.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pandas as pd
import pytest

from short_alpha_admission_extensions.data_sources.pit_st import (
    build_pit_st_flags,
    is_st_name,
)


# ── Tests: _is_st_name ───────────────────────────────────────────────────

class TestIsStName:
    """_is_st_name() — detect ST/*ST in security names."""

    def test_st_detected(self):
        assert is_st_name("ST康美")
        assert is_st_name("ST康得新")
        assert is_st_name("*ST盐湖")
        assert is_st_name("*ST众泰")

    def test_not_st(self):
        assert not is_st_name("贵州茅台")
        assert not is_st_name("宁德时代")
        assert not is_st_name("中国平安")
        assert not is_st_name("")

    def test_case_insensitive(self):
        assert is_st_name("st康美")
        assert is_st_name("St康得新")
        assert is_st_name("*st盐湖")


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

        yield root / "data"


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

    def test_missing_namechange_blocks(self, tmp_path):
        """Code with no namechange data fails closed."""
        # Empty directory with no namechange data
        namechange_dir = tmp_path / "data" / "tushare" / "namechange"
        namechange_dir.mkdir(parents=True, exist_ok=True)
        # A decoy static snapshot must never replace PIT ST history.
        stock_basic_dir = tmp_path / "data" / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "name": ["平安银行"],
            "is_st_static": [False],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        with pytest.raises(FileNotFoundError, match="name-change history is missing"):
            build_pit_st_flags(
                tmp_path,
                ["sz.000001"],
                start="2024-01-01", end="2024-01-31",
            )

    def test_missing_namechange_blocks_for_data_root(self, tmp_path):
        data_root = tmp_path / "data"
        stock_basic_dir = data_root / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "name": ["平安银行"],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        with pytest.raises(FileNotFoundError, match="name-change history is missing"):
            build_pit_st_flags(
                data_root,
                ["sz.000001"],
                start="2024-01-01", end="2024-01-02",
            )

    def test_partial_namechange_coverage_blocks(self, mock_namechange_dir):
        stock_basic_dir = mock_namechange_dir / "tushare" / "stock_basic"
        stock_basic_dir.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sh.600519", "sz.002199"],
            "name": ["贵州茅台", "*ST东晶"],
        }).to_parquet(stock_basic_dir / "static.parquet", index=False)

        with pytest.raises(FileNotFoundError, match="sz.002199"):
            build_pit_st_flags(
                mock_namechange_dir,
                ["sh.600519", "sz.002199"],
                start="2024-03-01", end="2024-03-04",
            )

    def test_empty_codes(self, mock_namechange_dir):
        flags = build_pit_st_flags(
            mock_namechange_dir,
            [],
            start="2024-01-01", end="2024-01-31",
        )
        assert flags.empty

    def test_consolidated_cache_created_reused_and_invalidated_on_source_change(self, mock_namechange_dir):
        from short_alpha_admission_extensions.data_sources.pit_st import (
            _cache_path,
            clear_pit_st_cache,
        )

        clear_pit_st_cache()
        cache_file = _cache_path(mock_namechange_dir)
        assert not cache_file.exists()

        first = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519", "sz.300750"],
            start="2024-06-28", end="2024-07-03",
        )
        assert cache_file.is_file()

        # Clear in-process cache to exercise warm on-disk parquet cache
        clear_pit_st_cache()
        second = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519", "sz.300750"],
            start="2024-06-28", end="2024-07-03",
        )
        pd.testing.assert_frame_equal(first, second)

        # Modify a source file -> cache signature must auto-invalidate immediately
        updated = pd.DataFrame({
            "name": ["ST宁德时代"],
            "ann_date": ["2024-06-01"],
            "start_date": ["2024-06-01"],
            "end_date": [pd.NaT],
        })
        updated.to_parquet(mock_namechange_dir / "tushare" / "namechange" / "sz_300750.parquet", index=False)
        third = build_pit_st_flags(
            mock_namechange_dir,
            ["sh.600519", "sz.300750"],
            start="2024-06-28", end="2024-07-03",
        )
        assert third.loc[third["stock_code"].eq("sz.300750"), "is_st_pit"].all()
        assert not first.loc[first["stock_code"].eq("sz.300750"), "is_st_pit"].any()
