from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import re

from short_alpha_admission.data import require_unique
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals

# ── Best reason codes (price deviation) ──────────────────────
_BEST_REASONS = [
    "日收盘价格涨幅偏离值达到7%的前三只证券",
    "连续三个交易日内，涨幅偏离值累计达到20%的证券",
    "非ST、*ST和S证券连续三个交易日内收盘价格涨幅偏离值累计",
    "日涨幅偏离值达到7%的前五只证券",
]


# ── Research-grade inst_buy from raw text (方向1) ──────────
_INST_BUY_KEYWORDS = ["机构买入", "机构专用", "机构"]


def _parse_inst_buy_text(events: pd.DataFrame) -> pd.Series:
    """Parse the raw 解读 column for institution-buy keywords.

    Returns a boolean Series where True means the raw text contains
    institution-buy indicators. Falls back to inst_hint if available.
    """
    if "解读" not in events.columns and "reason_detail" not in events.columns:
        if "inst_hint" in events.columns:
            return events["inst_hint"].fillna(False).astype(bool)
        return pd.Series(False, index=events.index)
    text_col = "解读" if "解读" in events.columns else "reason_detail"
    return events[text_col].fillna("").astype(str).apply(
        lambda t: any(kw in t for kw in _INST_BUY_KEYWORDS)
    )


def _apply_inst_buy_text_filter(events: pd.DataFrame) -> pd.DataFrame:
    """Filter events where raw 解读 text contains institution-buy keywords."""
    mask = _parse_inst_buy_text(events)
    return events[mask].copy()


# ── Board classification ─────────────────────────────────────


def _board_type(stock_code: str) -> str:
    """Classify a stock code into board type.

    Returns one of 'main', 'star', 'chinet', 'b_share', 'beijing'.
    """
    code = stock_code.strip()
    m = re.match(r"(?:sh|sz|bj)\.(\d+)", code, re.IGNORECASE)
    if m:
        digits = m.group(1)
    else:
        digits = re.sub(r"\D", "", code)
    if not digits or len(digits) < 3:
        return "main"
    prefix = digits[:3]
    if code.lower().startswith("bj.") or prefix in ("830", "400", "430", "420", "410"):
        return "beijing"
    if prefix == "688":
        return "star"
    if prefix in ("300", "301"):
        return "chinet"
    if prefix in ("200", "900"):
        return "b_share"
    return "main"


def _is_limit_up_pct(pct_change: float, stock_code: str) -> bool:
    """Return True if pct_change equals/exceeds the limit-up threshold for the board type.

    Thresholds (with rounding tolerance):
    - Main board: >= 9.8%  (10%% limit, allow 0.2%% rounding)
    - STAR / ChiNext: >= 19.5%%  (20%% limit, allow 0.5%% rounding)
    - Beijing: >= 29.5%%  (30%% limit, allow 0.5%% rounding)
    - B-share: >= 9.8%%  (same as main board)
    """
    bt = _board_type(stock_code)
    thresholds = {"main": 9.8, "star": 19.5, "chinet": 19.5, "b_share": 9.8, "beijing": 29.5}
    threshold = thresholds.get(bt, 9.8)
    return float(pct_change) >= threshold


def _mark_signal_limitup(events: pd.DataFrame) -> pd.DataFrame:
    """Mark which event rows occurred on a limit-up day, and assign a tradeability grade.

    Tradeability:
    A — normal, no limit-up signal day
    B — special board (STAR/ChiNext) without limit-up
    C — limit-up signal day (T+1 gap risk is high)
    """
    if events.empty:
        return events.copy()
    out = events.copy()
    out["signal_limit_up"] = out.apply(
        lambda r: _is_limit_up_pct(r.get("pct_change", 0), r.get("stock_code", "")), axis=1
    )
    bt = out["stock_code"].map(_board_type)
    out["tradeability"] = "A"
    out.loc[bt.isin(["star", "chinet"]) & ~out["signal_limit_up"], "tradeability"] = "B"
    out.loc[out["signal_limit_up"], "tradeability"] = "C"
    return out


# ── Filter presets ──────────────────────────────────────────
# Each preset is a list of (column, operator, value) tuples applied as AND chain.
# Column names match the provider output from _lhb_detail_summary.
_FILTER_PRESETS: dict[str, dict[str, object]] = {
    "net_buy_pos": {
        "display": "龙虎榜净买额 > 0",
        "filters": [("net_buy_cny", "gt", 0)],
    },
    "inst_hint": {
        "display": "机构买入提示",
        "filters": [("inst_hint", "eq", True)],
    },
    "best_reasons": {
        "display": "最佳涨幅偏离值原因",
        "filters": [("reason_text", "isin_best", None), ("net_buy_cny", "gt", 0)],
    },
    "net_buy_ratio_10": {
        "display": "净买占比 > 10% 且净买额为正",
        "filters": [("net_buy_ratio", "gt", 10), ("net_buy_cny", "gt", 0)],
    },
    "inst_buy_enhanced": {
        "display": "机构买入提示且净买额为正",
        "filters": [("inst_hint", "eq", True), ("net_buy_cny", "gt", 0)],
    },
    "s_grade": {
        "display": "S 级: 最佳原因 + 净买占比 > 10% + 净买额为正",
        "filters": [
            ("reason_text", "isin_best", None),
            ("net_buy_ratio", "gt", 10),
            ("net_buy_cny", "gt", 0),
        ],
    },
    "inst_buy_pos": {
        "display": "机构买入提示且净买额为正",
        "filters": [("inst_hint", "eq", True), ("net_buy_cny", "gt", 0)],
    },
    "inst_buy_pos_neglect_hi": {
        "display": "机构买入 + 净买额为正 + 高忽视",
        "filters": [
            ("inst_hint", "eq", True),
            ("net_buy_cny", "gt", 0),
            ("net_buy_ratio", "gt", 2),
        ],
    },
    "net_buy_pos_neglect_hi": {
        "display": "净买额为正 + 高忽视（净买占比 2-10%）",
        "filters": [
            ("net_buy_cny", "gt", 0),
            ("net_buy_ratio", "gt", 2),
            ("net_buy_ratio", "lt", 30),
        ],
    },
    "best_reasons_neglect_hi": {
        "display": "最佳原因 + 净买额为正 + 低拥挤",
        "filters": [
            ("reason_text", "isin_best", None),
            ("net_buy_cny", "gt", 0),
            ("net_buy_ratio", "gt", 2),
        ],
    },
    "union": {
        "display": "所有满足净买额>0的上榜事件",
        "filters": [("net_buy_cny", "gt", 0)],
    },
    "gap_controlled_5pct": {
        "display": "净买额为正 + 当日涨幅 < 5%",
        "filters": [("net_buy_cny", "gt", 0), ("pct_change", "lt", 5)],
    },    # ── Composite presets ──────────────────────────────────
    "neglect_hi": {
        "display": "高忽视（低换手率）",
        "type": "composite",
        "composite_type": "neglect",
        "composite_params": {"quantile": 0.3, "direction": "low"},
    },
    "multi_vote_any_two": {
        "display": "至少满足两个条件：净买额>0 / 机构买入 / 最佳原因",
        "type": "composite",
        "composite_type": "multi_vote",
        "composite_params": {
            "conditions": [
                ("net_buy_cny", "gt", 0),
                ("reason_text", "isin_best", None),
                ("inst_hint", "eq", True),
            ],
            "logic": "at_least_n",
            "min_active": 2,
        },
    },
    "multi_vote_at_least_one": {
        "display": "至少满足一个条件：净买额>0 / 机构买入 / 最佳原因",
        "type": "composite",
        "composite_type": "multi_vote",
        "composite_params": {
            "conditions": [
                ("net_buy_cny", "gt", 0),
                ("reason_text", "isin_best", None),
                ("inst_hint", "eq", True),
            ],
            "logic": "at_least_n",
            "min_active": 1,
        },
    },
    "triple_day": {
        "display": "连续3日以上上榜",
        "type": "composite",
        "composite_type": "triple_day",
        "composite_params": {"min_consecutive": 3},
    },

}


# ── Composite filter implementations ───────────────────────

def _eval_condition(df: pd.DataFrame, column: str, operator: str, value: object) -> pd.Series:
    """Evaluate a single filter condition returning a boolean Series."""
    if operator == "isin_best":
        return df[column].isin(_BEST_REASONS)
    if operator == "gt":
        return pd.to_numeric(df[column], errors="coerce").gt(float(value))
    if operator == "ge":
        return pd.to_numeric(df[column], errors="coerce").ge(float(value))
    if operator == "lt":
        return pd.to_numeric(df[column], errors="coerce").lt(float(value))
    if operator == "le":
        return pd.to_numeric(df[column], errors="coerce").le(float(value))
    if operator == "eq":
        if isinstance(value, bool):
            return df[column] == value
        return df[column].astype(str).eq(str(value))
    raise ValueError(f"unknown filter operator: {column} {operator} {value}")


def _apply_composite_filter(events: pd.DataFrame, composite_type: str, params: dict) -> pd.DataFrame:
    """Apply a composite (non-AND-chain) filter to events.

    Supported composite types:
    - multi_vote: At least N of M conditions must be true.
    - neglect: Keep events in a quantile of turnover_rate (low = neglected).
    - triple_day: Keep stocks appearing on consecutive trading days.
    """
    if events.empty:
        return events.copy()

    if composite_type == "multi_vote":
        conditions = params.get("conditions", [])
        logic = params.get("logic", "at_least_n")
        min_active = int(params.get("min_active", 1))
        if logic == "at_least_n":
            active = pd.DataFrame(
                {str(i): _eval_condition(events, col, op, val)
                 for i, (col, op, val) in enumerate(conditions)}
            )
            mask = active.sum(axis=1) >= min_active
            return events[mask].copy()
        return events.copy()

    if composite_type == "neglect":
        quantile = float(params.get("quantile", 0.3))
        direction = str(params.get("direction", "low"))
        col = "turnover_rate"
        if col in events.columns:
            valid = pd.to_numeric(events[col], errors="coerce")
            threshold = valid.quantile(quantile)
            if direction == "low":
                return events[valid <= threshold].copy()
            return events[valid >= threshold].copy()
        return events.copy()

    if composite_type == "triple_day":
        min_consecutive = int(params.get("min_consecutive", 3))
        if "trade_date" not in events.columns or "stock_code" not in events.columns:
            return events.copy()
        tmp = events.copy()
        tmp["_d"] = pd.to_datetime(tmp["trade_date"])
        tmp = tmp.sort_values(["stock_code", "_d"])
        tmp["_gap"] = tmp.groupby("stock_code")["_d"].diff().dt.days.fillna(1)
        tmp["_group"] = (tmp["_gap"] != 1).cumsum()
        consec = tmp.groupby(["stock_code", "_group"]).size().reset_index(name="_n")
        keep_codes = set(consec.loc[consec["_n"] >= min_consecutive, "stock_code"])
        return tmp[tmp["stock_code"].isin(keep_codes)].drop(columns=["_d", "_gap", "_group"]).copy()
    return events.copy()


def _apply_preset_to_events(events: pd.DataFrame, preset: dict[str, object]) -> pd.DataFrame:
    """Apply a preset (filter chain, composite, or hybrid) to events."""
    if events.empty:
        return events.copy()
    result = events.copy()
    preset_type = str(preset.get("type", "filter"))
    if preset_type in ("composite", "hybrid"):
        composite_type = str(preset.get("composite_type", ""))
        composite_params = dict(preset.get("composite_params", {}))
        # Apply filter chain first (if hybrid)
        filters = preset.get("filters")
        if filters:
            result = _apply_filter_chain(result, list(filters))
        # Then apply composite
        if composite_type:
            result = _apply_composite_filter(result, composite_type, composite_params)
    else:
        filters = preset.get("filters", [])
        result = _apply_filter_chain(result, list(filters))
    return result


def list_presets() -> dict[str, dict[str, object]]:
    """Return a copy of all available filter presets (public API)."""
    return dict(_FILTER_PRESETS)


def _aggregate_events(events: pd.DataFrame) -> pd.DataFrame:
    """Aggregate multiple event rows per (date, stock) pair.

    When a stock has multiple LHB events on the same day (e.g. different
    reason categories), this collapses them by taking the max for numeric
    fields and first for categorical fields.
    """
    if events.empty:
        return events
    agg_rules = {}
    for col in events.columns:
        if col in ("trade_date", "stock_code", "event_id"):
            continue
        if col == "net_buy_cny":
            agg_rules[col] = "max"
        elif col == "grade_multiplier":
            agg_rules[col] = "max"
        elif col == "gap_risk_weight_factor":
            agg_rules[col] = "max"
        elif pd.api.types.is_numeric_dtype(events[col]):
            agg_rules[col] = "max"
        else:
            agg_rules[col] = "first"
    return events.groupby(["trade_date", "stock_code"], as_index=False).agg(agg_rules)


def _union_variant_results(frames: list[pd.DataFrame]) -> pd.DataFrame:
    """Union multiple variant DataFrames, keeping the first occurrence on duplicates."""
    if not frames:
        return pd.DataFrame()
    result = pd.concat(frames, ignore_index=True)
    if "trade_date" in result.columns and "stock_code" in result.columns:
        result = result.drop_duplicates(subset=["trade_date", "stock_code"], keep="first")
    return result
_NEGLECT_HI_VARIANTS = {
    "inst_buy_pos": "inst_buy_pos_neglect_hi",
    "net_buy_pos": "net_buy_pos_neglect_hi",
    "best_reasons": "best_reasons_neglect_hi",
}




def build_lhb_overlay_with_presets(
    root: Path,
    start: str,
    end: str | None,
    preset_names: list[str] | None = None,
    entry_model: str = "next_vwap",
    max_open_gap_up: float | None = 0.05,
    hold_days: int = 3,
    top_n: int | None = None,
    grade_filter: str | None = None,
    *,
    data_provider: MarketDataProvider,
) -> dict[str, tuple[pd.DataFrame, pd.DataFrame]]:
    """Build multiple LHB overlay variants in one call (方向1).

    Parameters
    ----------
    preset_names : list[str] | None
        List of preset names from ``_FILTER_PRESETS``. If None, uses a
        default set covering all research-grade filters from the original study.

    Returns
    -------
    dict[str, tuple[pd.DataFrame, pd.DataFrame]]
        Mapping of variant name to (signals, daily) tuples.
    """
    if preset_names is None:
        preset_names = [
            "net_buy_pos", "net_buy_ratio_10", "best_reasons",
            "inst_buy_enhanced", "s_grade", "inst_buy_pos_neglect_hi",
            "net_buy_pos_neglect_hi", "best_reasons_neglect_hi",
            "gap_controlled_5pct", "multi_vote_any_two",
        ]
    results = {}
    for pname in preset_names:
        signals, daily = build_lhb_overlay(
            root, start, end, variant=pname,
            entry_model=entry_model, max_open_gap_up=max_open_gap_up,
            hold_days=hold_days, top_n=top_n, grade_filter=grade_filter,
            data_provider=data_provider,
        )
        results[pname] = (signals, daily)
    return results


def list_research_presets() -> dict[str, dict[str, object]]:
    """Return presets matching the original research filters (方向1).

    Maps each research-grade filter concept to the concrete preset name(s)
    that implement it in the admission system.
    """
    return {
        "净买额>0 (research baseline)": {"preset": "net_buy_pos", "source": "全线研究"},
        "净买占比>10% + 净买>0": {"preset": "net_buy_ratio_10", "source": "_lhb_strategies.py"},
        "最佳涨幅偏离值原因 + 净买>0": {"preset": "best_reasons", "source": "_lhb_strategies.py"},
        "机构买入 + 净买>0": {"preset": "inst_buy_enhanced", "source": "lhb_event_strategy.py"},
        "S级(最佳原因+净买占比>10%+净买>0)": {"preset": "s_grade", "source": "lhb_live_signals.py"},
        "机构+净买>0+高忽视(低换手)": {"preset": "inst_buy_pos_neglect_hi", "source": "lhb_live_signals.py"},
        "净买>0+高忽视": {"preset": "net_buy_pos_neglect_hi", "source": "研究组合"},
        "最佳原因+净买>0+低拥挤": {"preset": "best_reasons_neglect_hi", "source": "研究组合"},
        "净买>0+当日涨幅<5%": {"preset": "gap_controlled_5pct", "source": "修复入场偏差"},
        "至少2个条件(净买>0/最佳原因/机构买入)": {"preset": "multi_vote_any_two", "source": "研究组合"},
        "至少1个条件(净买>0/最佳原因/机构买入)": {"preset": "multi_vote_at_least_one", "source": "研究组合"},
        "连续3日上榜+净买>0": {"preset": "triple_day", "source": "lhb_triple_day_probe"},
    }


def _apply_research_grade_filter(events: pd.DataFrame, grade_level: str = "S") -> pd.DataFrame:
    """Filter events by S/A/B grade after grading (方向1).

    Parameters
    ----------
    grade_level : str
        One of "S" (S-only), "A" (A and above), "B" (B and above).
    """
    graded = _grade_events(events)
    grade_order = {"S": 0, "A": 1, "B": 2}
    min_order = grade_order.get(grade_level, 0)
    mask = graded["grade"].map(lambda g: grade_order.get(g, 99) <= min_order)
    return graded[mask].copy()


def _composite_gap_gate(events: pd.DataFrame, max_gap: float = 0.05) -> pd.DataFrame:
    """Composite gate: gap-up + limit-up check for T+1 tradability (方向2).

    Flags entries where the stock surged > max_gap on signal day AND
    was near limit-up (T+1 gap risk is excessive).
    """
    result = events.copy()
    if "pct_change" in result.columns:
        pct = pd.to_numeric(result["pct_change"], errors="coerce").fillna(0)
        result["_gap_risk_composite"] = pct > 9.0
        result["_gap_risk_large"] = pct > max_gap * 100
        result["gap_reject"] = result["_gap_risk_composite"] & result["_gap_risk_large"]
    else:
        result["gap_reject"] = False
    return result

# ── Internal helpers ────────────────────────────────────────


def _apply_filter_chain(events: pd.DataFrame, filters: list[tuple]) -> pd.DataFrame:
    """Apply an AND chain of filters to the event DataFrame."""
    if events.empty:
        return events.copy()
    result = events.copy()
    for column, operator, value in filters:
        if operator == "isin_best":
            result = result[result[column].isin(_BEST_REASONS)]
        elif operator == "gt":
            result = result[pd.to_numeric(result[column], errors="coerce").gt(float(value))]
        elif operator == "ge":
            result = result[pd.to_numeric(result[column], errors="coerce").ge(float(value))]
        elif operator == "lt":
            result = result[pd.to_numeric(result[column], errors="coerce").lt(float(value))]
        elif operator == "le":
            result = result[pd.to_numeric(result[column], errors="coerce").le(float(value))]
        elif operator == "top_quantile":
            threshold = pd.to_numeric(result[column], errors="coerce").quantile(float(value))
            result = result[pd.to_numeric(result[column], errors="coerce") >= threshold]
        elif operator == "eq":
            if isinstance(value, bool):
                result = result[result[column] == value]
            else:
                result = result[result[column].astype(str).eq(str(value))]
        else:
            raise ValueError(f"unknown filter operator: {column} {operator} {value}")
    return result


def _grade_events(events: pd.DataFrame) -> pd.DataFrame:
    """Assign S / A / B grade and a weight multiplier.

    S — best reasons + net_buy_ratio > 10 %  -> multiplier 2.0
    A — net_buy_ratio > 10 % (not S)         -> multiplier 1.5
    B — institution hint + net_buy_cny > 0   -> multiplier 1.0 (default)
    """
    out = events.copy()
    out["grade"] = "B"
    out["grade_multiplier"] = 1.0

    if "reason_text" in out.columns and "net_buy_ratio" in out.columns:
        ratio = pd.to_numeric(out.get("net_buy_ratio", pd.NA), errors="coerce")
        s_mask = out["reason_text"].isin(_BEST_REASONS) & ratio.gt(10) & ratio.notna()
        out.loc[s_mask, "grade"] = "S"
        out.loc[s_mask, "grade_multiplier"] = 2.0

        a_mask = (~s_mask) & ratio.gt(10) & ratio.notna()
        out.loc[a_mask, "grade"] = "A"
        out.loc[a_mask, "grade_multiplier"] = 1.5
    return out


def _mark_gap_risk(events: pd.DataFrame) -> pd.DataFrame:
    """Flag events where the stock surged > 9 % on signal day (high T+1 gap risk)."""
    out = events.copy()
    if "pct_change" in out.columns:
        pct = pd.to_numeric(out["pct_change"], errors="coerce").fillna(0)
    else:
        pct = pd.Series(0.0, index=out.index)
    out["gap_risk"] = pct > 9.0
    out["gap_risk_weight_factor"] = np.where(out["gap_risk"], 0.5, 1.0)
    return out


def _weighted_target_weight(events: pd.DataFrame) -> pd.DataFrame:
    """Compute grade- and gap-adjusted target weights, renormalised per day."""
    out = events.copy()
    daily_n = out.groupby("trade_date")["stock_code"].transform("count").replace(0, 1)
    out["_base"] = 1.0 / daily_n
    raw_w = out["_base"] * out["grade_multiplier"] * out["gap_risk_weight_factor"]
    daily_sum = out.groupby("trade_date")["stock_code"].transform(lambda x: raw_w[x.index].sum())
    out["target_weight"] = raw_w / daily_sum.replace(0, 1)
    out.drop(columns="_base", inplace=True)
    return out


# ── Public builders ─────────────────────────────────────────


def build_lhb_overlay(
    root: Path,
    start: str,
    end: str | None,
    variant: str = "net_buy_pos",
    entry_model: str = "next_vwap",
    max_open_gap_up: float | None = 0.05,
    hold_days: int = 3,
    top_n: int | None = None,
    grade_filter: str | None = None,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build an additive overlay from a single filter preset.

    Parameters
    ----------
    variant : str
        One of ``_FILTER_PRESETS`` keys.
    top_n : int | None
        If set, keep only top N events per trade_date (sorted by net_buy_ratio desc),
        replicating the original research methodology.
    """
    events = data_provider.read("lhb_detail_summary", DataRequest.build(start=start, end=end))
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()

    preset = _FILTER_PRESETS.get(variant)
    if preset is None:
        msg = f"unknown lhb filter preset: {variant!r}; available: {list(_FILTER_PRESETS)}"
        raise ValueError(msg)

    events = _apply_preset_to_events(events, preset)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()

    events = _grade_events(events)
    if grade_filter is not None:
        events = _apply_research_grade_filter(events, grade_level=grade_filter)
    events = _mark_gap_risk(events)
    events = _mark_signal_limitup(events)
    events = _composite_gap_gate(events, max_gap=max_open_gap_up or 0.05)

    # Research-style top-N selection: sort by net_buy_ratio descending, pick top N per date
    if top_n is not None and top_n > 0 and not events.empty:
        events = events.sort_values(["trade_date", "net_buy_ratio"], ascending=[True, False])
        events = events.groupby("trade_date").head(top_n).reset_index(drop=True)

    # Aggregate per date-stock (multiple event_ids can exist for one code-day)
    events = (
        events.groupby(["trade_date", "stock_code"], as_index=False)
        .agg(
            net_buy_cny=("net_buy_cny", "max"),
            float_mv_cny=("float_mv_cny", "first"),
            inst_hint=("inst_hint", "max"),
            grade=("grade", "first"),
            grade_multiplier=("grade_multiplier", "max"),
            gap_risk=("gap_risk", "max"),
            gap_risk_weight_factor=("gap_risk_weight_factor", "max"),
            signal_limit_up=("signal_limit_up", "max"),
            tradeability=("tradeability", "first"),
            reason_text=("reason_text", "first"),
        )
    )
    events = require_unique(events, ["trade_date", "stock_code"], "lhb event board")

    events["score"] = events.net_buy_cny / events.float_mv_cny.replace(0, pd.NA)
    events["rank_pct"] = events.groupby("trade_date")["score"].rank(pct=True)

    events = _weighted_target_weight(events)

    events["known_at"] = data_provider.known_at(
        ["lhb_detail_summary"], events["trade_date"]
    )

    signals = normalise_signals(
        events.rename(columns={"trade_date": "signal_date"}),
        "lhb_overlay",
        "vendor_event_v1",
        hold_days,
        "overlay",
        "local_contract_v1",
        "local_tushare:lhb_detail_summary",
        entry_model=entry_model,
    )
    # Signal-level gap-up protection
    # Triggers execution.py GAP_UP_TOO_HIGH reject for entries where
    # T+1 open / T close - 1 > max_open_gap_up (default 5%)
    if max_open_gap_up is not None:
        signals["max_open_gap_up"] = max_open_gap_up

    signals["beta_tag"] = "event"
    signals["alpha_tag"] = variant
    signals["capacity_tag"] = "tiny"
    defects = ["sample_sparse;capacity_tiny;summary_field_risk"]
    if events["gap_risk"].any():
        defects.append("gap_sensitive")
    if events["signal_limit_up"].any():
        defects.append("limit_up_signal")
    signals["defect_tags"] = ";".join(defects)

    daily = (
        events.groupby("trade_date")
        .agg(n_names=("stock_code", "nunique"), event_count=("stock_code", "size"))
        .reset_index()
    )
    daily["strategy_id"] = "lhb_overlay"
    daily["strategy_version"] = "vendor_event_v1"
    daily["source_quality"] = "external_research"
    return signals, daily


def build_lhb_enhancement(
    root: Path,
    start: str,
    end: str | None,
    variant: str = "s_grade",
    entry_model: str = "next_vwap",
    hold_days: int = 3,
    grade_filter: str | None = None,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build a *multiplicative* enhancement signal.

    Instead of taking independent portfolio weight this produces a ``boost_factor``
    column that the runner (or downstream) uses to multiply the target weight of
    core strategies that overlap with the same stock on the same date.

    The strategy card sets ``max_portfolio_weight: 0.0`` and
    ``overlay_semantics: multiplicative`` so the runner treats it differently.
    """
    events = data_provider.read("lhb_detail_summary", DataRequest.build(start=start, end=end))
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()

    preset = _FILTER_PRESETS.get(variant)
    if preset is None:
        msg = f"unknown lhb filter preset: {variant!r}; available: {list(_FILTER_PRESETS)}"
        raise ValueError(msg)

    events = _apply_preset_to_events(events, preset)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()

    events = _grade_events(events)
    if grade_filter is not None:
        events = _apply_research_grade_filter(events, grade_level=grade_filter)
    events = _mark_gap_risk(events)
    events = _mark_signal_limitup(events)
    events = _composite_gap_gate(events)

    events = (
        events.groupby(["trade_date", "stock_code"], as_index=False)
        .agg(
            net_buy_cny=("net_buy_cny", "max"),
            float_mv_cny=("float_mv_cny", "first"),
            grade=("grade", "first"),
            grade_multiplier=("grade_multiplier", "max"),
            gap_risk=("gap_risk", "max"),
            gap_risk_weight_factor=("gap_risk_weight_factor", "max"),
        )
    )
    events = require_unique(events, ["trade_date", "stock_code"], "lhb enhancement board")

    events["score"] = events.net_buy_cny / events.float_mv_cny.replace(0, pd.NA)
    events["rank_pct"] = events.groupby("trade_date")["score"].rank(pct=True)

    # boost_factor = grade_multiplier * gap_risk adjustment
    events["boost_factor"] = events["grade_multiplier"] * events["gap_risk_weight_factor"]

    events["known_at"] = data_provider.known_at(
        ["lhb_detail_summary"], events["trade_date"]
    )

    signals = normalise_signals(
        events.rename(columns={"trade_date": "signal_date"}),
        "lhb_enhancement",
        "vendor_event_v1",
        hold_days,
        "overlay",
        "local_contract_v1",
        "local_tushare:lhb_detail_summary",
        entry_model=entry_model,
    )
    signals["beta_tag"] = "event"
    signals["alpha_tag"] = f"boost_{variant}"
    signals["capacity_tag"] = "tiny"
    signals["defect_tags"] = "sample_sparse;capacity_tiny;requires_core_signal"
    # Extra columns the runner uses for multiplicative overlay
    signals["boost_factor"] = events["boost_factor"].values
    signals["overlay_semantics"] = "multiplicative"

    daily = (
        events.groupby("trade_date")
        .agg(n_names=("stock_code", "nunique"), event_count=("stock_code", "size"))
        .reset_index()
    )
    daily["strategy_id"] = "lhb_enhancement"
    daily["strategy_version"] = "vendor_event_v1"
    daily["source_quality"] = "external_research"
    return signals, daily


def _rebrand_signals(
    strategy_id: str,
    strategy_version: str,
    result: tuple[pd.DataFrame, pd.DataFrame],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Override strategy_id and strategy_version on returned signals."""
    signals, daily = result
    signals = signals.copy()
    signals["strategy_id"] = strategy_id
    signals["strategy_version"] = strategy_version
    return signals, daily


def build_lhb_overlay_variants(root: Path, start: str, end: str | None = None,
                               *, data_provider=None,
                               variant: str = "best_reasons",
                               entry_model: str = "next_vwap",
                               max_open_gap_up: float | None = 0.05,
                               hold_days: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Alias: variant-aware LHB overlay builder."""
    return _rebrand_signals(
        "lhb_overlay_variants", "vendor_event_v2",
        build_lhb_overlay(root, start, end, data_provider=data_provider, variant=variant,
                          entry_model=entry_model, max_open_gap_up=max_open_gap_up, hold_days=hold_days),
    )


def build_lhb_enhancement_variants(root: Path, start: str, end: str | None = None,
                                   *, data_provider=None,
                                   variant: str = "inst_buy_enhanced",
                                   entry_model: str = "next_vwap",
                                   hold_days: int = 3) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Alias: variant-aware LHB enhancement builder."""
    return _rebrand_signals(
        "lhb_enhancement_variants", "vendor_event_v2",
        build_lhb_enhancement(root, start, end, data_provider=data_provider, variant=variant,
                              entry_model=entry_model, hold_days=hold_days),
    )


def build_lhb_research(
    root: Path,
    start: str,
    end: str | None,
    variant: str = "inst_buy_enhanced",
    top_n: int = 3,
    *,
    data_provider: MarketDataProvider,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build an overlay mimicking original research conditions.

    Research methodology (from strategies/_lhb_strategies.py):
    - Top-N selection per signal day (default 3, matching the study's Top-1/3)
    - hold_days=5 (matching 5 calendar day holding period)
    - entry_model="next_open" (T+1 open, not VWAP)
    - No max_open_gap_up rejection (research didn't use hard gap-up rejection)
    - Uses inst_buy_enhanced variant (closest to research's inst_buy filter)

    This is intended for validation and signal-quality comparison, not for
    live overlay allocation. See strategy_cards/lhb_research.yaml.
    """
    return _rebrand_signals(
        "lhb_research", "vendor_event_v1",
        build_lhb_overlay(
            root, start, end,
            variant=variant,
            entry_model="next_open",
            max_open_gap_up=None,
            hold_days=5,
            top_n=top_n,
            data_provider=data_provider,
        ),
    )
def build_lhb_inst_buy_top30(root: Path, start: str, end: str | None = None,
                             *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_inst_buy_top30", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="inst_buy_enhanced"),
    )


def build_lhb_inst_buy_neglect_hi(root: Path, start: str, end: str | None = None,
                                  *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_inst_buy_neglect_hi", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="inst_buy_pos_neglect_hi"),
    )


def build_lhb_inst_buy_neglect_hi_variants(root: Path, start: str, end: str | None = None,
                                          *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_inst_buy_neglect_hi_variants", "vendor_event_v2",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="best_reasons_neglect_hi"),
    )


def build_lhb_best_reasons_neglect_hi(root: Path, start: str, end: str | None = None,
                                     *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_best_reasons_neglect_hi", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="best_reasons_neglect_hi"),
    )


def build_lhb_s_grade_neglect_hi(root: Path, start: str, end: str | None = None,
                                *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_s_grade_neglect_hi", "vendor_event_v1",
         build_lhb_enhancement(root, start, end, data_provider=data_provider, variant="s_grade"),
    )


def build_lhb_s_grade(root: Path, start: str, end: str | None = None,
                      *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_s_grade", "vendor_event_v1",
         build_lhb_enhancement(root, start, end, data_provider=data_provider, variant="s_grade"),
    )


def build_lhb_union(root: Path, start: str, end: str | None = None,
                    *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_union", "vendor_event_v2",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="net_buy_pos"),
    )


def build_lhb_net_buy_pos_neglect_hi(root: Path, start: str, end: str | None = None,
                                    *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_net_buy_pos_neglect_hi", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="net_buy_pos_neglect_hi"),
    )


def build_lhb_gap_controlled_5pct(root: Path, start: str, end: str | None = None,
                                  *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_gap_controlled_5pct", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="gap_controlled_5pct"),
    )


def build_lhb_inst_buy_pos(root: Path, start: str, end: str | None = None,
                           *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_inst_buy_pos", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="inst_buy_enhanced"),
    )


def build_lhb_net_buy_ratio_10(root: Path, start: str, end: str | None = None,
                               *, data_provider=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    return _rebrand_signals(
        "lhb_net_buy_ratio_10", "vendor_event_v1",
         build_lhb_overlay(root, start, end, data_provider=data_provider, variant="net_buy_ratio_10"),
    )
