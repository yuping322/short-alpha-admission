"""Engine 8: Semi-Annual CSI 1000 / CSI 300 Index Rebalance Additions (``idx_rebal_semiannual_v1``)."""

from __future__ import annotations

from pathlib import Path
import re

import numpy as np
import pandas as pd

from short_alpha_admission.data.api import is_a_share_stock_code, normalize_stock_code, require_unique
from short_alpha_admission.market_data.contracts import policy_known_at

from .jq_complement_common import emit_signals

STRATEGY_ID = "idx_rebal_semiannual_v1"
STRATEGY_VERSION = "v1"
HOLD_DAYS = 10
DEFAULT_CSI1000_TOP_N = 15
DEFAULT_CSI300_LOW_PRE20_QUANTILE = 0.50
EVENT_FEED = "index_rebalance_announcements_pit"


def _security_key(value: object) -> str:
    text = str(value).strip().lower()
    if text.isdigit():
        text = text.zfill(6)
    if not re.fullmatch(r"(?:(?:sh|sz|bj)\.\d{6}|\d{6}(?:\.(?:sh|sz|bj))?)", text):
        raise ValueError(f"Invalid rebalance security: {value!r}")
    key = normalize_stock_code(text)
    if (not is_a_share_stock_code(key) or normalize_stock_code(key[3:]) != key
            or (text[:3] in {"sh.", "sz.", "bj."} and text != key)):
        raise ValueError(f"Invalid A-share exchange or code: {value!r}")
    return key


def _local_time(value: object) -> pd.Timestamp:
    if pd.isna(value):
        return pd.NaT
    stamp = pd.Timestamp(str(value))
    return stamp.tz_localize("Asia/Shanghai") if stamp.tz is None else stamp.tz_convert("Asia/Shanghai")


def _announcement_days(events: pd.DataFrame) -> pd.Series:
    dates = events["trade_date"] if "trade_date" in events else events["ann_date"]
    stamps = pd.to_datetime(dates.map(_local_time), utc=True)
    return stamps.dt.tz_convert("Asia/Shanghai").dt.tz_localize(None).dt.normalize()


def _announced_additions(events: pd.DataFrame) -> pd.DataFrame:
    """The legacy feed is additions-only, keyed by announcement session.

    Never infer an announcement from the later effective date or re-date a
    stale event using signals measured for a different reference session.
    """
    df = events.copy().reset_index(drop=True)
    df["trade_date"] = _announcement_days(df)
    cutoff = policy_known_at([EVENT_FEED], df.trade_date)
    valid = df.trade_date.notna()
    for field in ("ann_date", "published_at", "known_at"):
        if field in df:
            stamps = pd.to_datetime(df[field].map(_local_time), utc=True)
            valid &= stamps.le(cutoff)
            if field == "ann_date":
                valid &= stamps.dt.tz_convert("Asia/Shanghai").dt.normalize().eq(cutoff.dt.normalize())
    for field in ("effective_date", "eff_date"):
        if field in df:
            effective = pd.to_datetime(df[field].map(_local_time), utc=True)
            valid &= effective.gt(cutoff)
    for field in ("action", "direction", "change_type", "in_out", "is_addition"):
        if field in df:
            valid &= df[field].astype(str).str.strip().str.lower().isin(
                {"add", "addition", "in", "include", "调入", "纳入", "true", "1"}
            )
    df = df.loc[valid].copy()
    df["index_code"] = df["index_code"].astype(str).str.split(".").str[0].str.zfill(6)
    df = df.loc[df.index_code.isin(["000300", "000852"])].copy()
    # Keep the selector's public source codes, but reject duplicate aliases
    # before they can bias Top N, quantiles or equal weights.
    df["_security_key"] = df["stock_code"].map(_security_key)
    return require_unique(df, ["trade_date", "index_code", "_security_key"], EVENT_FEED)


def audit_index_market(signals: pd.DataFrame, market: pd.DataFrame) -> pd.DataFrame:
    """Left join the signal-day PIT panel, retaining every unmatched security.

    The review is diagnostic. It never changes ranks, weights or replaces a
    blocked stock. Pass an empty market panel to expose missing coverage.
    """
    keys = ["trade_date", "stock_code"]
    entries = signals.reindex(columns=["signal_date", "stock_code"]).rename(columns={"signal_date": "trade_date"})
    prices = market.reindex(columns=[*keys, "close", "industry", "volume_shares"]).copy()
    for frame in (entries, prices):
        frame["trade_date"] = pd.to_datetime(frame.trade_date).dt.normalize()
        frame["stock_code"] = frame.stock_code.map(_security_key)
    out = entries.merge(prices, on=keys, how="left", validate="1:1", indicator=True)
    close = pd.to_numeric(out.close, errors="coerce").astype(float)
    volume = pd.to_numeric(out.volume_shares, errors="coerce").astype(float)
    out["market_status"] = np.select(
        [out["_merge"].eq("left_only"), volume.eq(0), ~(np.isfinite(close) & close.gt(0)),
         ~(np.isfinite(volume) & volume.gt(0)), out.industry.astype(str).str.strip().str.lower().isin(
             ["", "nan", "none", "<na>", "unknown", "未知"]
         )],
        ["missing_row", "suspended", "missing_price", "missing_volume", "missing_industry"],
        default="matched",
    )
    return out.drop(columns="_merge")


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

    df = _announced_additions(events_df)
    df["adv20_cny"] = pd.to_numeric(df["adv20_cny"], errors="coerce")
    df["pre20_ret"] = pd.to_numeric(df["pre20_ret"], errors="coerce")
    if "is_st" not in df.columns:
        df["is_st"] = False
    tradable = df["is_st"].astype(str).str.lower().isin(["false", "0", "0.0"])
    df = df.loc[tradable & np.isfinite(df.adv20_cny) & df.adv20_cny.ge(float(min_adv20_cny))]
    if df.empty:
        return pd.DataFrame()

    chosen: list[pd.DataFrame] = []
    for _dt, grp in df.groupby("trade_date", sort=True):
        c1000 = grp.loc[grp["index_code"].eq("000852")].sort_values(
            ["adv20_cny", "_security_key"], ascending=[False, True]
        ).head(int(csi1000_top_n)).copy()
        if not c1000.empty:
            c1000["score"] = np.log1p(c1000["adv20_cny"].clip(lower=0.0))
            c1000["sleeve_tag"] = "csi1000_top_liq"
            chosen.append(c1000)

        c300 = grp.loc[grp["index_code"].eq("000300") & np.isfinite(grp["pre20_ret"])].copy()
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
    out = out.drop_duplicates(subset=["trade_date", "_security_key"], keep="first").drop(columns="_security_key")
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

    days = _announcement_days(ev)
    in_window = days.ge(pd.Timestamp(start))
    if end is not None:
        in_window &= days.le(pd.Timestamp(end))
    selected = select_index_rebalance_candidates(
        ev.loc[in_window],
        csi1000_top_n=csi1000_top_n,
        csi300_low_pre20_q=csi300_low_pre20_q,
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = selected.copy()
    selected["stock_code"] = selected["stock_code"].map(_security_key)
    signals, daily = emit_signals(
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
        datasets=[EVENT_FEED, "stock_daily", "st_flags_pit"],
    )
    # Even providers lacking known_at() must respect the after-close policy.
    cutoff = policy_known_at([EVENT_FEED], signals.signal_date)
    signals["known_at"] = signals.known_at.clip(lower=cutoff)
    signals["decision_at"] = signals.known_at
    return signals, daily
