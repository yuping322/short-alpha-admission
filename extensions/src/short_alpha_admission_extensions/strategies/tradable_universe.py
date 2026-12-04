"""Shared point-in-time tradable-universe policy for executable signals."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from .small_cap_universe import apply_universe_history, load_universe


@dataclass(frozen=True)
class TradableUniversePolicy:
    """Signal-date eligibility that is shared by ranking and execution.

    Execution still rechecks T+1 limits/suspensions.  This policy prevents
    obviously non-tradable stocks from entering a signal ranking in the first
    place and leaves a reason code on every rejected candidate for audit.
    """

    pool: str = "csi1000"
    min_amount_20d_cny: float = 20_000_000.0
    min_history_days: int = 60
    block_star_board: bool = True
    block_beijing_board: bool = True
    block_b_share: bool = True
    block_st: bool = True
    block_limit_locked: bool = True

    @property
    def policy_id(self) -> str:
        return "csi1000_pit_tradable_v1"


def _board_blocked(codes: pd.Series, policy: TradableUniversePolicy) -> pd.Series:
    value = codes.astype(str)
    blocked = pd.Series(False, index=value.index)
    if policy.block_star_board:
        blocked |= value.str.startswith("sh.688")
    if policy.block_beijing_board:
        blocked |= value.str.startswith("bj.")
    if policy.block_b_share:
        blocked |= value.str.startswith(("sh.900", "sz.200"))
    return blocked


def attach_pit_st_flags(panel: pd.DataFrame, data_provider, request: DataRequest) -> pd.DataFrame:
    """Attach complete PIT ST flags; missing rows or columns are blocking."""
    st = data_provider.read("st_flags_pit", request)
    required = {"stock_code", "trade_date", "is_st_pit"}
    if st.empty or not required.issubset(st.columns):
        raise RuntimeError("tradable universe requires point-in-time ST flag coverage")
    result = panel.merge(
        st[["stock_code", "trade_date", "is_st_pit"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    if result["is_st_pit"].isna().any():
        raise RuntimeError("point-in-time ST flags have incomplete stock/date coverage")
    result["is_st_pit"] = result["is_st_pit"].astype(bool)
    return result


def apply_tradable_universe(
    panel: pd.DataFrame,
    data_provider,
    start: str,
    end: str | None,
    *,
    policy: TradableUniversePolicy = TradableUniversePolicy(),
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return signal-date eligible rows plus a complete eligibility audit."""
    if panel.empty:
        return panel.copy(), pd.DataFrame()
    result = panel.copy()
    codes, history = load_universe(data_provider, policy.pool, start, end)
    if not codes:
        raise RuntimeError(f"tradable universe is unavailable or empty: {policy.pool}")
    result = result[result["stock_code"].isin(set(codes))].copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce")
    result = result.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    pre_grouped = result.groupby("stock_code", group_keys=False)
    result["amount_ma20"] = pre_grouped["amount_cny"].transform(lambda values: values.rolling(20, min_periods=5).mean())
    result["observed_history_days"] = pre_grouped.cumcount() + 1
    result = apply_universe_history(result, history)
    if result.empty:
        return result, pd.DataFrame(columns=["stock_code", "trade_date", "eligible", "eligibility_reason"])

    request = DataRequest.build(start=start, end=end, stock_codes=sorted(result["stock_code"].dropna().unique()))
    limits = data_provider.read("stk_limit", request)
    if not limits.empty and {"stock_code", "trade_date", "up_limit", "down_limit"}.issubset(limits.columns):
        result = result.merge(
            limits[[column for column in ["stock_code", "trade_date", "up_limit", "down_limit"] if column in limits]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        raise RuntimeError("tradable universe requires complete stk_limit fields")

    result = attach_pit_st_flags(result, data_provider, request)
    result["st_data_missing"] = False
    result["is_st_signal"] = result["is_st_pit"]
    suspended = result["volume_shares"].fillna(0).le(0) | result["amount_cny"].fillna(0).le(0)
    limit_locked = (
        result["close"].sub(result["up_limit"]).abs().lt(1e-6)
        | result["close"].sub(result["down_limit"]).abs().lt(1e-6)
    )
    limit_data_missing = result[["up_limit", "down_limit"]].isna().any(axis=1)
    board = _board_blocked(result["stock_code"], policy)
    reasons = np.select(
        [
            board,
            result["st_data_missing"],
            result["is_st_signal"].astype(bool) if policy.block_st else pd.Series(False, index=result.index),
            suspended,
            limit_data_missing,
            limit_locked if policy.block_limit_locked else pd.Series(False, index=result.index),
            result["observed_history_days"].lt(policy.min_history_days),
            result["amount_ma20"].fillna(0).lt(policy.min_amount_20d_cny),
        ],
        ["board_excluded", "st_data_missing", "st_signal_date", "suspended_signal_date", "limit_data_missing", "limit_locked_signal_date", "insufficient_history", "liquidity_below_floor"],
        default="eligible",
    )
    result["eligibility_reason"] = reasons
    result["tradable_universe_policy"] = policy.policy_id
    result["eligible_signal_date"] = result["eligibility_reason"].eq("eligible")
    audit = result[[
        "stock_code", "trade_date", "eligible_signal_date", "eligibility_reason",
        "tradable_universe_policy", "amount_ma20", "observed_history_days",
    ]].rename(columns={"eligible_signal_date": "eligible"})
    return result.loc[result["eligible_signal_date"]].copy(), audit
