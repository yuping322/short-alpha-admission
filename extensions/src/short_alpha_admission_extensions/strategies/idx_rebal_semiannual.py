"""Engine 8: Semi-Annual CSI 1000 / CSI 300 Index Rebalance Additions (``idx_rebal_semiannual_v1``)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .jq_complement_common import emit_signals

STRATEGY_ID = "idx_rebal_semiannual_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 10
DEFAULT_CSI1000_TOP_N = 15
DEFAULT_CSI300_LOW_PRE20_QUANTILE = 0.50


def select_index_rebalance_candidates(
    events_df: pd.DataFrame,
    *,
    csi1000_top_n: int = DEFAULT_CSI1000_TOP_N,
    csi300_low_pre20_q: float = DEFAULT_CSI300_LOW_PRE20_QUANTILE,
    min_adv20_cny: float = 30_000_000.0,
) -> pd.DataFrame:
    """Strictly causal cohort selection from announced CSI 1000 & CSI 300 additions."""
    if events_df is None or events_df.empty:
        return pd.DataFrame()

    df = events_df.copy()
    if "trade_date" not in df.columns and "ann_date" in df.columns:
        df["trade_date"] = df["ann_date"]
    df["trade_date"] = pd.to_datetime(df["trade_date"])
    df["index_code"] = df["index_code"].astype(str).str.slice(0, 6)
    df["adv20_cny"] = pd.to_numeric(df["adv20_cny"], errors="coerce")
    df["pre20_ret"] = pd.to_numeric(df["pre20_ret"], errors="coerce")
    if "is_st" not in df.columns:
        df["is_st"] = False
    df = df.loc[~df["is_st"].fillna(False) & df["adv20_cny"].ge(float(min_adv20_cny))]
    if df.empty:
        return pd.DataFrame()

    chosen: list[pd.DataFrame] = []
    for _dt, grp in df.groupby("trade_date", sort=True):
        c1000 = grp.loc[grp["index_code"].eq("000852")].sort_values(
            ["adv20_cny", "stock_code"], ascending=[False, True]
        ).head(int(csi1000_top_n)).copy()
        if not c1000.empty:
            c1000["score"] = np.log1p(c1000["adv20_cny"].clip(lower=0.0))
            c1000["sleeve_tag"] = "csi1000_top_liq"
            chosen.append(c1000)

        c300 = grp.loc[grp["index_code"].eq("000300") & grp["pre20_ret"].notna()].copy()
        if not c300.empty:
            cut = float(c300["pre20_ret"].quantile(float(csi300_low_pre20_q)))
            c300_sel = c300.loc[c300["pre20_ret"].le(cut)].sort_values(
                ["pre20_ret", "stock_code"], ascending=[True, True]
            ).copy()
            if not c300_sel.empty:
                c300_sel["score"] = -c300_sel["pre20_ret"]
                c300_sel["sleeve_tag"] = "csi300_low_pre20"
                chosen.append(c300_sel)

    if not chosen:
        return pd.DataFrame()
    out = pd.concat(chosen, ignore_index=True)
    out = out.drop_duplicates(subset=["trade_date", "stock_code"], keep="first")
    return out.sort_values(["trade_date", "score", "stock_code"], ascending=[True, False, True]).reset_index(drop=True)


def build_idx_rebal_semiannual(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: object,
    events_df: pd.DataFrame | None = None,
    csi1000_top_n: int = DEFAULT_CSI1000_TOP_N,
    csi300_low_pre20_q: float = DEFAULT_CSI300_LOW_PRE20_QUANTILE,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """SAA StrategyBuilder entrypoint for ``idx_rebal_semiannual_v1``."""
    del root, kwargs
    ev = events_df
    if ev is None and data_provider is not None and hasattr(data_provider, "load_index_rebalance_events"):
        ev = data_provider.load_index_rebalance_events(start=start, end=end)
    if ev is None or ev.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = select_index_rebalance_candidates(
        ev,
        csi1000_top_n=csi1000_top_n,
        csi300_low_pre20_q=csi300_low_pre20_q,
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    start_ts = pd.Timestamp(start)
    selected = selected.loc[selected["trade_date"].ge(start_ts)]
    if end is not None:
        selected = selected.loc[selected["trade_date"].le(pd.Timestamp(end))]
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    return emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="semi_annual_event_sparse_windows",
        beta_tag="csi1000_csi300_additions",
        alpha_tag="idx_rebal_passive_flow",
        provider=data_provider,
        datasets=["index_rebalance_announcements_pit", "stock_daily", "st_flags_pit"],
    )
