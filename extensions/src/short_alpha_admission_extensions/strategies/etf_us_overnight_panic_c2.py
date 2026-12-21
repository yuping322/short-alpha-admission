"""SAA StrategyBuilder adapter for ``etf_us_overnight_panic_c2_v1`` (C2 159915 1-day MR)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission_extensions.etf.overnight_c2 import (
    DEFAULT_HOLD_DAYS,
    DEFAULT_MAX_OPEN_GAP,
    DEFAULT_SPY_THRESH,
    DEFAULT_TARGET_ETF,
    DEFAULT_VIX_THRESH,
    STRATEGY_ID,
    STRATEGY_VERSION,
    build_overnight_c2_targets,
)
from .jq_complement_common import emit_signals


def build_etf_us_overnight_panic_c2(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    etf_closes: pd.DataFrame | None = None,
    etf_opens: pd.DataFrame | None = None,
    spy_close: pd.Series | None = None,
    vix_close: pd.Series | None = None,
    target_etf: str = DEFAULT_TARGET_ETF,
    spy_thresh: float = DEFAULT_SPY_THRESH,
    vix_thresh: float = DEFAULT_VIX_THRESH,
    max_open_gap: float | None = DEFAULT_MAX_OPEN_GAP,
    cash_park_mode: str = "trend_ma60",
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Emit SAA-standard signals when US overnight panic triggers ``159915.SZ``."""
    del root, kwargs
    if (etf_closes is None or spy_close is None or vix_close is None) and data_provider is not None:
        if hasattr(data_provider, "load_overnight_c2_inputs"):
            etf_closes, spy_close, vix_close = data_provider.load_overnight_c2_inputs(start=start, end=end)
    if etf_opens is None and data_provider is not None and hasattr(data_provider, "load_overnight_c2_opens"):
        etf_opens = data_provider.load_overnight_c2_opens(start=start, end=end)
    if etf_closes is None or spy_close is None or vix_close is None or etf_closes.empty:
        return pd.DataFrame(), pd.DataFrame()

    targets, diag = build_overnight_c2_targets(
        etf_closes,
        spy_close,
        vix_close,
        opens=etf_opens,
        start=start,
        end=end,
        target_etf=target_etf,
        spy_thresh=spy_thresh,
        vix_thresh=vix_thresh,
        max_open_gap=max_open_gap,
        cash_park_mode=cash_park_mode,
    )
    if targets.empty:
        return pd.DataFrame(), pd.DataFrame()

    offensive = targets.loc[targets["role"].eq("offensive_overnight_c2")].copy()
    if offensive.empty:
        return pd.DataFrame(), diag

    offensive["trade_date"] = pd.to_datetime(offensive["signal_date"])
    offensive["stock_code"] = offensive["security_code"].astype(str)
    offensive["score"] = 1.0
    return emit_signals(
        offensive[["trade_date", "stock_code", "score"]],
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=DEFAULT_HOLD_DAYS,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="etf_sleeve_cross_timezone_overnight",
        beta_tag="chinext_159915_etf",
        alpha_tag="us_overnight_panic_mr_1d",
        provider=data_provider,
        datasets=["etf_daily", "us_spy_daily_pit", "cboe_vix_daily_pit"],
    )
