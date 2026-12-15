"""Tests for data_catalog.py — data freshness, moneyflow unit contracts.

Item 3c/3d — Data freshness rules and unit contract checks.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

_HERE = Path(__file__).resolve().parent.parent
from short_alpha_admission.data.catalog import (
    FRESHNESS_RULES,
    SourceSnapshot,
    check_freshness,
    map_freshness_to_hard_blocks,
    verify_publish_time_assumption,
    snapshot_sources,
)
from short_alpha_admission.config.card_loader import load_card


# ── Tests: FRESHNESS_RULES constants ─────────────────────────────────────

class TestFreshnessRules:
    """FRESHNESS_RULES — configuration integrity."""

    def test_required_sources_present(self):
        required = {
            "stock_daily", "stk_limit", "daily_basic", "moneyflow", "benchmark_csi1000",
            "option_pcr", "st_flags_pit", "universe_csi1000_pit",
            "lhb_detail_summary",
        }
        for src in required:
            assert src in FRESHNESS_RULES, f"Missing freshness rule for {src}"

    def test_rules_have_required_keys(self):
        for src, rule in FRESHNESS_RULES.items():
            assert "required_gap_calendar_days" in rule, f"{src} missing required_gap_calendar_days"
            assert "block_if_older_than" in rule, f"{src} missing block_if_older_than"
            assert rule["required_gap_calendar_days"] <= rule["block_if_older_than"], \
                f"{src} has required_gap > block_if_older"

    def test_benchmark_stricter_than_others(self):
        """benchmark_csi1000 is updated daily, stricter freshness."""
        bench = FRESHNESS_RULES["benchmark_csi1000"]
        daily = FRESHNESS_RULES["stock_daily"]
        assert bench["required_gap_calendar_days"] <= daily["required_gap_calendar_days"]

    def test_executable_e5c_cards_declare_every_tradable_universe_source(self):
        cards = _HERE / "extensions" / "src" / "short_alpha_admission_extensions" / "resources" / "strategy_cards"
        required = {"stk_limit", "st_flags_pit", "universe_csi1000_pit"}
        for name in ("e5c.yaml", "e5c_e6_gate_60_40.yaml"):
            card = load_card(cards / name)
            sources = {str(item.get("logical_name")) for item in card.data_sources}
            assert required.issubset(sources)

    def test_every_st_flags_source_declares_its_coverage_universe(self):
        cards = _HERE / "extensions" / "src" / "short_alpha_admission_extensions" / "resources" / "strategy_cards"
        for path in sorted(cards.glob("*.yaml")):
            card = load_card(path)
            for source in card.data_sources:
                if source.get("logical_name") == "st_flags_pit":
                    assert source.get("coverage_universe") in {
                        "csi1000", "csi500", "ah_share_comparison", "stock_daily",
                    }, path.name

    def test_industry_pit_canonical_alias_is_discoverable(self, tmp_path):
        path = tmp_path / "data" / "industry_pit" / "sw2021_membership_daily.parquet"
        path.parent.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "trade_date": pd.to_datetime(["2021-01-04"]),
            "industry_l2": ["银行"],
        }).to_parquet(path, index=False)

        class Card:
            data_sources = [{"logical_name": "industry_pit", "known_at": "T_CLOSE"}]

        snapshots = snapshot_sources(tmp_path, [Card()], "2021-01-04", "2021-01-04")
        assert snapshots[0].logical_name == "industry_pit"
        assert snapshots[0].status == "PASS"

    def test_after_close_source_without_publication_receipt_is_blocked(self, tmp_path):
        path = tmp_path / "data" / "tushare" / "daily_basic"
        path.mkdir(parents=True)
        pd.DataFrame({
            "stock_code": ["sz.000001"],
            "trade_date": pd.to_datetime(["2021-01-04"]),
            "pb": [1.0],
        }).to_parquet(path / "sh_000001.parquet", index=False)

        class Card:
            data_sources = [{"logical_name": "daily_basic", "known_at": "T_after_close"}]

        class Provider:
            carry_forward_sources = set()

            def source_files(self, _name):
                return sorted(path.rglob("*.parquet"))

            def source_required_columns(self, _name):
                return {"trade_date"}

            def published_at(self, _name):
                return None

        snapshots = snapshot_sources(tmp_path, [Card()], "2021-01-04", "2021-01-04", provider=Provider())
        assert snapshots[0].status == "BLOCK"
        assert "pit_publish_timestamp_unavailable" in snapshots[0].issues

    def test_event_source_without_publication_receipt_warns_without_blocking_other_sleeves(self, tmp_path):
        path = tmp_path / "data" / "tushare" / "lhb_detail"
        path.mkdir(parents=True)
        pd.DataFrame({"上榜日": pd.to_datetime(["2021-01-04"]), "代码": ["000001"]}).to_parquet(
            path / "lhb_detail_full.parquet", index=False,
        )

        class Card:
            data_sources = [{"logical_name": "lhb_detail_summary", "known_at": "T_after_close_assumed"}]

        class Provider:
            carry_forward_sources = {"lhb_detail_summary"}

            def source_files(self, _name):
                return [path / "lhb_detail_full.parquet"]

            def source_required_columns(self, _name):
                return {"上榜日", "代码"}

            def published_at(self, _name):
                return None

        snapshots = snapshot_sources(tmp_path, [Card()], "2021-01-04", "2021-01-04", provider=Provider())
        assert snapshots[0].status == "WARN"
        assert "pit_publish_timestamp_unavailable" in snapshots[0].issues

    def test_provider_coverage_issue_blocks_existing_partitioned_source(self, tmp_path):
        path = tmp_path / "data" / "tushare" / "namechange" / "sh_600000.parquet"
        path.parent.mkdir(parents=True)
        pd.DataFrame({
            "name": ["浦发银行"], "start_date": ["19991110"], "end_date": [None],
        }).to_parquet(path, index=False)

        class Card:
            data_sources = [{
                "logical_name": "st_flags_pit",
                "known_at": "T_after_close_policy",
                "coverage_universe": "csi1000",
            }]

        class Provider:
            carry_forward_sources = {"st_flags_pit"}

            def source_files(self, _name):
                return [path]

            def source_required_columns(self, _name):
                return set()

            def source_coverage_issues(self, _name, _start, _end, _spec):
                return ["pit_namechange_missing:1", "pit_namechange_missing_examples:sh.688007"]

            def published_at(self, _name):
                return None

        snapshots = snapshot_sources(
            tmp_path, [Card()], "2026-06-18", "2026-08-07", provider=Provider(),
        )
        assert snapshots[0].status == "BLOCK"
        assert "pit_namechange_missing:1" in snapshots[0].issues


# ── Tests: check_freshness (with mock provider) ──────────────────────────

class MockProvider:
    """Minimal mock that returns empty DataFrames for fresh/cached sources."""

    def __init__(self, source_date_map: dict[str, str]):
        """
        source_date_map: logical_name -> last_available_date (YYYY-MM-DD)
        """
        self.source_date_map = source_date_map

    def read(self, logical_name, request):
        if logical_name not in self.source_date_map:
            return pd.DataFrame()
        date_str = self.source_date_map[logical_name]
        df = pd.DataFrame({"trade_date": pd.to_datetime([date_str])})
        return df


class TestCheckFreshness:
    """check_freshness() — per-source freshness evaluation."""

    def test_all_pass(self):
        today = "2025-06-15"
        provider = MockProvider({
            "stock_daily": "2025-06-10",
            "daily_basic": "2025-06-10",
            "benchmark_csi1000": "2025-06-12",
        })
        result = check_freshness(provider, trade_date=today)
        assert not result.empty
        passes = result[result["status"] == "PASS"]
        # All should pass with 5-day gap (June 10 -> June 15 = 5 days)
        assert len(passes) == 3

    def test_block_when_stale(self):
        today = "2025-06-20"
        provider = MockProvider({
            "stock_daily": "2025-06-01",  # 19 days ago -> BLOCK (> 10)
        })
        result = check_freshness(provider, trade_date=today)
        blocked = result[result["status"] == "BLOCK"]
        assert len(blocked) >= 1
        assert blocked.iloc[0]["logical_source"] == "stock_daily"

    def test_warn_when_slightly_stale(self):
        today = "2025-06-13"
        provider = MockProvider({
            "daily_basic": "2025-06-05",  # 8 days ago, > 5 but <= 10 -> WARN
        })
        result = check_freshness(provider, trade_date=today)
        warns = result[result["status"] == "WARN"]
        assert len(warns) >= 1
        assert "daily_basic" in set(warns["logical_source"])

    def test_block_on_missing_source(self):
        today = "2025-06-15"
        provider = MockProvider({})  # No sources
        result = check_freshness(provider, trade_date=today)
        assert not result.empty
        # Custom rules will try to read all sources and get empty -> BLOCK
        manual_rules = {"my_custom_source": {"required_gap_calendar_days": 5, "block_if_older_than": 10}}
        result2 = check_freshness(provider, manual_rules, trade_date=today)
        assert not result2.empty
        assert result2.iloc[0]["status"] == "BLOCK"

    def test_returns_expected_columns(self):
        today = "2025-06-15"
        provider = MockProvider({"stock_daily": "2025-06-10"})
        result = check_freshness(provider, trade_date=today)
        assert "logical_source" in result.columns
        assert "status" in result.columns
        assert "last_available_date" in result.columns
        assert "days_gap" in result.columns

    def test_event_source_is_warn_not_block_when_empty_or_stale(self):
        today = "2025-06-30"
        empty = check_freshness(MockProvider({}), {
            "lhb_detail_summary": FRESHNESS_RULES["lhb_detail_summary"],
        }, trade_date=today)
        assert empty.iloc[0]["status"] == "WARN"

        stale = check_freshness(MockProvider({"lhb_detail_summary": "2025-05-01"}), {
            "lhb_detail_summary": FRESHNESS_RULES["lhb_detail_summary"],
        }, trade_date=today)
        assert stale.iloc[0]["status"] == "WARN"


# ── Tests: map_freshness_to_hard_blocks ──────────────────────────────────

class TestMapFreshnessToHardBlocks:
    """map_freshness_to_hard_blocks() — convert freshness failures."""

    def test_empty_freshness(self):
        blocks = map_freshness_to_hard_blocks(pd.DataFrame())
        assert blocks == []

    def test_no_blocks(self):
        df = pd.DataFrame({"status": ["PASS", "PASS"]})
        blocks = map_freshness_to_hard_blocks(df)
        assert blocks == []

    def test_block_generates_hard_block(self):
        df = pd.DataFrame({
            "status": ["BLOCK"],
            "logical_source": ["stock_daily"],
        })
        blocks = map_freshness_to_hard_blocks(df)
        assert len(blocks) == 1
        assert "data_source_stale:" in blocks[0]
        assert "stock_daily" in blocks[0]

    def test_warn_does_not_block(self):
        df = pd.DataFrame({
            "status": ["WARN"],
            "logical_source": ["daily_basic"],
        })
        blocks = map_freshness_to_hard_blocks(df)
        assert blocks == []

    def test_mixed_block_and_pass(self):
        df = pd.DataFrame({
            "status": ["BLOCK", "PASS", "WARN"],
            "logical_source": ["stock_daily", "stk_limit", "moneyflow"],
        })
        blocks = map_freshness_to_hard_blocks(df)
        assert len(blocks) == 1


# ── Tests: verify_publish_time_assumption ────────────────────────────────

class TestVerifyPublishTimeAssumption:
    """verify_publish_time_assumption() — known_at policy verification."""

    def test_no_fetch_data(self):
        snap = SourceSnapshot(
            logical_name="lhb_detail_summary",
            paths=(),
            file_count=0,
            byte_count=0,
            date_min=None,
            date_max=None,
            fingerprint="",
            status="WARN",
            issues=("source_publish_time_assumed",),
            known_at_policy="T_after_close_assumed",
            unit_contract=None,
            actual_fetch_ts=None,
        )
        result = verify_publish_time_assumption(snap)
        assert result["status"] == "no_fetch_data"
        assert not result["verified"]

    def test_fetch_after_close_verified(self):
        """Fetch at 16:30 CST → 1.5h after 15:00 close → verified."""
        snap = SourceSnapshot(
            logical_name="stock_daily",
            paths=(),
            file_count=0,
            byte_count=0,
            date_min=None,
            date_max=None,
            fingerprint="",
            status="PASS",
            issues=(),
            known_at_policy="T_CLOSE",
            unit_contract=None,
            actual_fetch_ts="2025-06-15T16:30:00+08:00",
        )
        result = verify_publish_time_assumption(snap)
        assert result["verified"]
        assert result["status"] == "verified"

    def test_fetch_before_close_unverified(self):
        """Fetch at 14:30 CST → before 15:00 close → unverified."""
        snap = SourceSnapshot(
            logical_name="stock_daily",
            paths=(),
            file_count=0,
            byte_count=0,
            date_min=None,
            date_max=None,
            fingerprint="",
            status="PASS",
            issues=(),
            known_at_policy="T_CLOSE",
            unit_contract=None,
            actual_fetch_ts="2025-06-15T14:30:00+08:00",
        )
        result = verify_publish_time_assumption(snap)
        assert not result["verified"]
        assert result["status"] == "assumed_unverified"
