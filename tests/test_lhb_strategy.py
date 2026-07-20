"""Unit tests for lhb.py strategy module.

Tests cover filter chain operations, grade events, gap risk marking,
board classification, limit-up detection, composite filters, and edge cases.
"""

from __future__ import annotations


import numpy as np
import pandas as pd

from short_alpha_admission.strategies.lhb import (
    _board_type,
    _is_limit_up_pct,
    _apply_filter_chain,
    _apply_composite_filter,
    _apply_preset_to_events,
    _grade_events,
    _mark_gap_risk,
    _weighted_target_weight,
    _mark_signal_limitup,
    list_presets,
    _union_variant_results,
    _aggregate_events,
    _FILTER_PRESETS,
    _BEST_REASONS,
)


# ── Helpers ─────────────────────────────────────────────────

def make_events(*, n: int = 5, seed: int = 42, nan_ratio: float = 0.0) -> pd.DataFrame:
    """Build a standard test events DataFrame."""
    rng = np.random.default_rng(seed)
    codes = ["sh.600000", "sz.000001", "sh.600888", "sz.300750", "sh.688001"][:max(n, 1)]
    if n > len(codes):
        codes = codes * ((n // len(codes)) + 1)
        codes = codes[:n]
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    events = pd.DataFrame({
        "stock_code": codes[:n],
        "trade_date": dates,
        "event_id": [f"evt_{i}" for i in range(n)],
        "net_buy_cny": rng.uniform(-1e8, 1e8, n),
        "float_mv_cny": rng.uniform(5e8, 5e9, n),
        "net_buy_ratio": rng.uniform(0, 25, n),
        "inst_hint": rng.choice([True, False], n),
        "reason_text": rng.choice(_BEST_REASONS + ["其他原因", "日换手率达到20%的前三只证券"], n),
        "pct_change": rng.uniform(-3, 12, n),
        "turnover_rate": rng.uniform(1, 15, n),
    })
    if nan_ratio > 0:
        mask = rng.random(n) < nan_ratio
        events.loc[mask, "net_buy_cny"] = np.nan
        mask2 = rng.random(n) < nan_ratio
        events.loc[mask2, "net_buy_ratio"] = np.nan
    return events


# ── Board type tests ────────────────────────────────────────

class TestBoardType:
    def test_main_board(self):
        assert _board_type("sh.600000") == "main"
        assert _board_type("sh.601111") == "main"
        assert _board_type("sh.603000") == "main"
        assert _board_type("sh.605000") == "main"

    def test_star_board(self):
        assert _board_type("sh.688001") == "star"
        assert _board_type("sh.688999") == "star"

    def test_chinet_board(self):
        assert _board_type("sz.300001") == "chinet"
        assert _board_type("sz.300999") == "chinet"

    def test_b_share_board(self):
        assert _board_type("sz.200001") == "b_share"
        assert _board_type("sz.200999") == "b_share"

    def test_beijing_board(self):
        assert _board_type("bj.400000") == "beijing"
        assert _board_type("bj.830000") == "beijing"
        assert _board_type("bj.888888") == "beijing"

    def test_raw_code_without_prefix(self):
        assert _board_type("600000") == "main"
        assert _board_type("688001") == "star"
        assert _board_type("300750") == "chinet"


# ── Limit-up detection tests ────────────────────────────────

class TestIsLimitUp:
    def test_main_board_limit(self):
        assert _is_limit_up_pct(10.0, "sh.600000")
        assert not _is_limit_up_pct(9.0, "sh.600000")
        assert _is_limit_up_pct(9.8, "sh.600000")

    def test_star_board_limit(self):
        assert _is_limit_up_pct(20.0, "sh.688001")
        assert _is_limit_up_pct(19.5, "sh.688001")
        assert not _is_limit_up_pct(19.0, "sh.688001")

    def test_chinet_board_limit(self):
        assert _is_limit_up_pct(20.0, "sz.300750")
        assert _is_limit_up_pct(19.5, "sz.300750")
        assert not _is_limit_up_pct(19.0, "sz.300750")

    def test_beijing_board_limit(self):
        assert _is_limit_up_pct(30.0, "bj.830000")
        assert _is_limit_up_pct(29.5, "bj.830000")
        assert not _is_limit_up_pct(28.0, "bj.830000")


# ── Filter chain tests ──────────────────────────────────────

class TestFilterChain:
    def test_gt_filter(self):
        events = make_events(n=10)
        result = _apply_filter_chain(events, [("net_buy_cny", "gt", 0)])
        assert len(result) <= len(events)
        assert (result["net_buy_cny"] > 0).all()

    def test_gt_zero_is_strict(self):
        events = pd.DataFrame({"val": [0.0, 0.1, -1.0, np.nan, 10.0]})
        result = _apply_filter_chain(events, [("val", "gt", 0)])
        assert len(result) == 2
        assert list(result["val"]) == [0.1, 10.0]

    def test_eq_bool_filter(self):
        events = make_events(n=10)
        result = _apply_filter_chain(events, [("inst_hint", "eq", True)])
        assert len(result) <= len(events)
        assert (result["inst_hint"]).all()

    def test_isin_best(self):
        events = make_events(n=20)
        result = _apply_filter_chain(events, [("reason_text", "isin_best", None)])
        assert (result["reason_text"].isin(_BEST_REASONS)).all()

    def test_lt_filter(self):
        events = make_events(n=10)
        result = _apply_filter_chain(events, [("pct_change", "lt", 7.0)])
        assert (result["pct_change"] < 7.0).all()

    def test_le_filter(self):
        events = make_events(n=10)
        result = _apply_filter_chain(events, [("pct_change", "le", 9.0)])
        assert (result["pct_change"] <= 9.0).all()

    def test_top_quantile_filter(self):
        events = make_events(n=20)
        # top_quantile(0.7) keeps values in top 30%
        result = _apply_filter_chain(events, [("net_buy_cny", "top_quantile", 0.7)])
        assert len(result) <= len(events)
        threshold = events["net_buy_cny"].quantile(0.7)
        assert (result["net_buy_cny"] >= threshold).all()

    def test_empty_input(self):
        events = pd.DataFrame()
        result = _apply_filter_chain(events, [("net_buy_cny", "gt", 0)])
        assert result.empty

    def test_all_filtered_out(self):
        events = make_events(n=5)
        result = _apply_filter_chain(events, [("net_buy_cny", "gt", 9.99e9)])
        assert result.empty

    def test_multi_column_and_chain(self):
        events = make_events(n=30)
        result = _apply_filter_chain(events, [
            ("net_buy_cny", "gt", 0),
            ("net_buy_ratio", "gt", 10),
            ("reason_text", "isin_best", None),
        ])
        assert (result["net_buy_cny"] > 0).all()
        assert (result["net_buy_ratio"] > 10).all()
        assert (result["reason_text"].isin(_BEST_REASONS)).all()


# ── Composite filter tests ──────────────────────────────────

class TestCompositeFilter:
    def test_multi_vote_at_least_one(self):
        events = make_events(n=20)
        result = _apply_composite_filter(events, "multi_vote", {
            "conditions": [("net_buy_cny", "gt", 0), ("inst_hint", "eq", True)],
            "logic": "at_least_n", "min_active": 1,
        })
        assert len(result) > 0
        for _, evt in result.iterrows():
            cond1 = pd.notna(evt["net_buy_cny"]) and evt["net_buy_cny"] > 0
            cond2 = bool(evt["inst_hint"])
            assert cond1 or cond2

    def test_multi_vote_at_least_two(self):
        events = make_events(n=20)
        result = _apply_composite_filter(events, "multi_vote", {
            "conditions": [
                ("net_buy_cny", "gt", 0),
                ("reason_text", "isin_best", None),
                ("inst_hint", "eq", True),
            ],
            "logic": "at_least_n", "min_active": 2,
        })
        for _, evt in result.iterrows():
            conds = [
                pd.notna(evt["net_buy_cny"]) and evt["net_buy_cny"] > 0,
                evt["reason_text"] in _BEST_REASONS,
                bool(evt["inst_hint"]),
            ]
            assert sum(conds) >= 2

    def test_neglect_low(self):
        events = make_events(n=50)
        result = _apply_composite_filter(events, "neglect", {
            "quantile": 0.3, "direction": "low",
        })
        assert len(result) <= len(events)
        # The result should have relatively low turnover_rate values
        if len(result) > 0 and "turnover_rate" in result.columns:
            median_tr = events["turnover_rate"].median()
            assert result["turnover_rate"].median() <= median_tr + 1e-6

    def test_triple_day(self):
        # Build events where some stocks appear on consecutive days
        events = pd.DataFrame({
            "stock_code": ["sh.600000"] * 5 + ["sh.688001"] * 2,
            "trade_date": pd.date_range("2024-01-02", periods=5, freq="B").tolist()
                         + pd.date_range("2024-01-02", periods=2, freq="B").tolist(),
            "net_buy_cny": [1e7] * 7,
        })
        result = _apply_composite_filter(events, "triple_day", {"min_consecutive": 3})
        # sh.600000 appears 5 consecutive days -> should be included
        assert "sh.600000" in result["stock_code"].values
        # sh.688001 appears only 2 days -> should not be included
        assert "sh.688001" not in result["stock_code"].values

    def test_empty_input_composite(self):
        result = _apply_composite_filter(pd.DataFrame(), "multi_vote", {
            "conditions": [("net_buy_cny", "gt", 0)],
            "logic": "at_least_n", "min_active": 1,
        })
        assert result.empty


# ── Grade events tests ──────────────────────────────────────

class TestGradeEvents:
    def test_s_grade_requires_best_reasons_and_high_ratio(self):
        events = pd.DataFrame({
            "reason_text": _BEST_REASONS[:1] * 2 + ["其他原因"],
            "net_buy_ratio": [15.0, 5.0, 20.0],
            "inst_hint": [True, True, False],
        })
        result = _grade_events(events)
        assert result.iloc[0]["grade"] == "S"
        assert result.iloc[0]["grade_multiplier"] == 2.0
        assert result.iloc[1]["grade"] == "B"
        assert result.iloc[2]["grade"] == "A"

    def test_a_grade_high_ratio_not_best(self):
        events = pd.DataFrame({
            "reason_text": _BEST_REASONS[:1] + ["其他原因"],
            "net_buy_ratio": [5.0, 15.0],
            "inst_hint": [True, False],
        })
        result = _grade_events(events)
        assert result.iloc[1]["grade"] == "A"
        assert result.iloc[1]["grade_multiplier"] == 1.5

    def test_b_grade_default(self):
        events = pd.DataFrame({
            "reason_text": ["其他原因"],
            "net_buy_ratio": [5.0],
            "inst_hint": [False],
        })
        result = _grade_events(events)
        assert result.iloc[0]["grade"] == "B"
        assert result.iloc[0]["grade_multiplier"] == 1.0

    def test_empty_input(self):
        result = _grade_events(pd.DataFrame())
        assert "grade" in result.columns
        assert result.empty

    def test_na_ratio_handling(self):
        events = pd.DataFrame({
            "reason_text": [_BEST_REASONS[0]],
            "net_buy_ratio": [pd.NA],
        })
        result = _grade_events(events)
        assert result.iloc[0]["grade"] == "B"


# ── Gap risk tests ──────────────────────────────────────────

class TestGapRisk:
    def test_gap_high_flagged(self):
        events = pd.DataFrame({"pct_change": [10.0, 9.5, -5.0, 9.0]})
        result = _mark_gap_risk(events)
        assert list(result["gap_risk"]) == [True, True, False, False]
        expected_weight = [0.5, 0.5, 1.0, 1.0]
        assert list(result["gap_risk_weight_factor"]) == expected_weight

    def test_empty_input(self):
        result = _mark_gap_risk(pd.DataFrame())
        assert "gap_risk" in result.columns
        assert result.empty

    def test_na_pct_change(self):
        events = pd.DataFrame({"pct_change": [pd.NA, 10.0]})
        result = _mark_gap_risk(events)
        assert not result.iloc[0]["gap_risk"]
        assert result.iloc[1]["gap_risk"]


# ── Weighted target weight tests ────────────────────────────

class TestWeightedTargetWeight:
    def test_weights_normalize_per_day(self):
        events = pd.DataFrame({
            "trade_date": pd.to_datetime(["2024-01-02", "2024-01-02", "2024-01-03"]),
            "stock_code": ["sh.600000", "sz.000001", "sh.600888"],
            "grade_multiplier": [1.0, 2.0, 1.0],
            "gap_risk_weight_factor": [1.0, 1.0, 0.5],
        })
        result = _weighted_target_weight(events)
        for date in result["trade_date"].unique():
            day_mask = result["trade_date"] == date
            total = result.loc[day_mask, "target_weight"].sum()
            assert abs(total - 1.0) < 0.01, f"Weights sum to {total} on {date}"


# ── Signal limit-up marking tests ───────────────────────────

class TestSignalLimitUp:
    def test_mark_signal_limitup(self):
        events = pd.DataFrame({
            "stock_code": ["sh.600000", "sz.300750", "sh.688001"],
            "pct_change": [10.0, 20.0, 19.0],
        })
        result = _mark_signal_limitup(events)
        assert "signal_limit_up" in result.columns
        assert "tradeability" in result.columns
        # Main board (600000): limit at >=9.8 -> True
        assert result.iloc[0]["signal_limit_up"]
        # Chinet board (300750): limit at >=19.5 -> True
        assert result.iloc[1]["signal_limit_up"]
        # STAR board (688001): pct=19.0 < 19.5 -> False
        assert not result.iloc[2]["signal_limit_up"]
        # Tradeability
        assert result.iloc[0]["tradeability"] == "C"  # limit-up
        assert result.iloc[1]["tradeability"] == "C"  # limit-up
        assert result.iloc[2]["tradeability"] == "B"  # star board, not limit-up


# ── Helper function tests ──────────────────────────────────

class TestHelpers:
    def test_aggregate_events(self):
        events = pd.DataFrame({
            "trade_date": ["2024-01-02"] * 2,
            "stock_code": ["sh.600000"] * 2,
            "net_buy_cny": [1e7, 2e7],
            "float_mv_cny": [1e9] * 2,
            "grade": ["S", "A"],
            "grade_multiplier": [2.0, 1.5],
        })
        result = _aggregate_events(events)
        assert len(result) == 1  # one (date, stock) pair
        assert result["net_buy_cny"].iloc[0] == 2e7  # max

    def test_union_variant_results(self):
        df1 = pd.DataFrame({
            "trade_date": ["2024-01-02"], "stock_code": ["sh.600000"], "val": [1]
        })
        df2 = pd.DataFrame({
            "trade_date": ["2024-01-02"], "stock_code": ["sz.000001"], "val": [2]
        })
        result = _union_variant_results([df1, df2])
        assert len(result) == 2

    def test_union_variant_dedup(self):
        df1 = pd.DataFrame({
            "trade_date": ["2024-01-02"], "stock_code": ["sh.600000"], "val": [1]
        })
        df2 = pd.DataFrame({
            "trade_date": ["2024-01-02"], "stock_code": ["sh.600000"], "val": [99]
        })
        result = _union_variant_results([df1, df2])
        assert len(result) == 1
        # First result should be kept
        assert result["val"].iloc[0] == 1

    def test_apply_preset_simple(self):
        events = make_events(n=10)
        preset = _FILTER_PRESETS["net_buy_pos"]
        result = _apply_preset_to_events(events, preset)
        assert (result["net_buy_cny"] > 0).all()

    def test_apply_preset_composite(self):
        events = make_events(n=20)
        preset = _FILTER_PRESETS["inst_buy_pos_neglect_hi"]
        result = _apply_preset_to_events(events, preset)
        # Should have inst_buy=True, net_buy>0 and be in low-turnover band
        assert (result["inst_hint"]).all()
        assert (result["net_buy_cny"] > 0).all()


# ── Preset registry tests ───────────────────────────────────

class TestPresetRegistry:
    def test_list_presets_count(self):
        presets = list_presets()
        assert len(presets) >= 15

    def test_all_presets_have_required_keys(self):
        for name, preset in _FILTER_PRESETS.items():
            assert "display" in preset, f"{name} missing display"

    def test_composite_presets_have_type(self):
        for name, preset in _FILTER_PRESETS.items():
            if preset.get("type") == "composite":
                assert "composite_type" in preset

    def test_s_grade_preset_completeness(self):
        s_grade = _FILTER_PRESETS["s_grade"]
        assert ("reason_text", "isin_best", None) in s_grade["filters"]
        assert ("net_buy_ratio", "gt", 10) in s_grade["filters"]
        assert ("net_buy_cny", "gt", 0) in s_grade["filters"]

    def test_neglect_presets_have_composite_params(self):
        neglect = _FILTER_PRESETS["neglect_hi"]
        assert neglect["composite_type"] == "neglect"
    def test_multi_vote_presets_have_conditions(self):
        mv = _FILTER_PRESETS["multi_vote_any_two"]
        assert mv.get("composite_params") is not None
        assert "conditions" in mv["composite_params"]
        assert mv["composite_params"]["min_active"] == 2



# ── Edge case tests ─────────────────────────────────────────

class TestEdgeCases:
    def test_all_na_column_does_not_break_filter(self):
        events = pd.DataFrame({
            "stock_code": ["sh.600000"],
            "trade_date": pd.to_datetime(["2024-01-02"]),
            "net_buy_cny": [np.nan],
            "inst_hint": [False],
        })
        result = _apply_filter_chain(events, [("net_buy_cny", "gt", 0)])
        assert result.empty

    def test_single_row(self):
        events = make_events(n=1)
        result = _apply_filter_chain(events, [("net_buy_cny", "gt", -1e9)])
        assert len(result) == 1

    def test_pct_change_missing_column(self):
        events = make_events(n=3).drop(columns=["pct_change"])
        result = _mark_gap_risk(events)
        assert not result.iloc[0]["gap_risk"]
        assert result["gap_risk_weight_factor"].sum() == 3.0

    def test_empty_union(self):
        result = _union_variant_results([])
        assert result.empty

    def test_single_union(self):
        df = make_events(n=3)
        result = _union_variant_results([df])
        assert len(result) == 3

    def test_empty_preset_apply(self):
        events = pd.DataFrame()
        preset = _FILTER_PRESETS["net_buy_pos"]
        result = _apply_preset_to_events(events, preset)
        assert result.empty
