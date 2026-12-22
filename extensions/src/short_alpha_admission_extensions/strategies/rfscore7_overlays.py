"""Native SAA research variations on the RFScore7 signal and execution path."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from ..research.testlixingren_overlays import entry_scores, market_overlays, pmi_filter

INDEX_SOURCE = "rfscore7_csi300"
PMI_SOURCE = "rfscore7_pmi"
MINUTE_SOURCE = "rfscore7_minute_bars"
OVERLAY_IDS = {
    "pmi": "rfscore7_pb10_pmi_v1",
    "pe": "rfscore7_pb10_pe_v1",
    "rsrs": "rfscore7_pb10_rsrs_v1",
    "entry": "rfscore7_pb10_entry_v1",
}

SLOTS = pd.Index([
    *pd.date_range("2000-01-01 09:35", "2000-01-01 11:30", freq="5min").strftime("%H:%M"),
    *pd.date_range("2000-01-01 13:05", "2000-01-01 15:00", freq="5min").strftime("%H:%M"),
])
DEADLINE = int(SLOTS.get_loc("14:30"))


def market_adjustment(provider: MarketDataProvider, start: str, end: str | None, overlay: str) -> pd.DataFrame:
    warm = str((pd.Timestamp(start) - pd.Timedelta(days=1100)).date())
    request = DataRequest.build(warm, end)
    cal = provider.read("trade_calendar", request)
    sessions = cal.loc[cal.is_open.astype(int).eq(1), "trade_date"].astype("datetime64[ns]").drop_duplicates()
    sessions = sessions.sort_values().reset_index(drop=True)
    if overlay == "pmi":
        releases = provider.read(PMI_SOURCE, DataRequest.build(end=end))
        frame = pmi_filter(sessions, releases).rename(columns={"pmi_pass": "overlay_multiplier"})
        value = "pmi"
    else:
        index = provider.read(INDEX_SOURCE, request)
        index["trade_date"] = index.trade_date.astype("datetime64[ns]")
        aligned = sessions.to_frame().merge(index, on="trade_date", how="left", validate="one_to_one")
        if overlay == "pe" and "pe_ratio" in aligned:
            aligned["pe_ratio"] = aligned.pe_ratio.shift(1)
        frame = market_overlays(aligned).drop(columns=["pub_date", "pmi", "pmi_pass"])
        size = "pe_equity_weight" if overlay == "pe" else "rsrs_pass"
        frame = frame.rename(columns={size: "overlay_multiplier"})
        value = "pe_zscore" if overlay == "pe" else "rsrs_score"
    result = frame.loc[frame.trade_date.ge(pd.Timestamp(start)), ["trade_date", "overlay_multiplier", value]].copy()
    result["overlay_multiplier"] = result.overlay_multiplier.astype(float)
    if not result.overlay_multiplier.notna().any():
        raise ValueError(f"{overlay} overlay has no covered dates after history warmup")
    return result


def entry_quotes(provider: MarketDataProvider, signals: pd.DataFrame, calendar: pd.DataFrame) -> pd.DataFrame:
    """Select the first eligible minute bar after the closed-bar trigger."""
    source_files = getattr(provider, "source_files", None)
    if not callable(source_files):
        raise ValueError("entry overlay requires a provider with local minute files")
    files = {Path(path).stem: Path(path) for path in source_files(MINUTE_SOURCE)}
    dates = pd.DatetimeIndex(pd.to_datetime(calendar.trade_date)).sort_values().unique()
    next_session = pd.Series(dates[1:], index=dates[:-1])
    columns = ["stock_code", "entry_date", "overlay_entry_price", "overlay_volume_shares", "entry_bar_end",
               "entry_trigger_bar_end", "entry_quote_sha256"]
    rows = []
    for code, group in signals.groupby("stock_code", sort=False):
        path = files.get(code)
        if path is None:
            continue
        if not Path(path).is_file():
            continue
        bars = pd.read_parquet(path, columns=["bar_end", "high", "low", "close", "amount_cny", "volume_shares"])
        bars["bar_end"] = pd.to_datetime(bars.bar_end, errors="raise")
        bars = bars.sort_values("bar_end")
        # Only use fully observed sessions for feature warmup and execution.
        complete = bars.groupby(bars.bar_end.dt.normalize()).filter(
            lambda day: day.bar_end.dt.strftime("%H:%M").reset_index(drop=True).equals(pd.Series(SLOTS)),
        ).copy()
        if complete.empty:
            continue
        complete["score"] = entry_scores(complete)
        planned = set(group.signal_date.map(next_session).dropna())
        digest = sha256_file(path)
        for day, sample in complete.groupby(complete.bar_end.dt.normalize()):
            if day not in planned:
                continue
            hits = np.flatnonzero(sample.score.to_numpy()[:DEADLINE] >= .58)
            trigger_slot = int(hits[0]) if len(hits) else None
            bar = sample.iloc[trigger_slot + 1 if trigger_slot is not None else DEADLINE]
            trigger = sample.bar_end.iloc[trigger_slot] if trigger_slot is not None else pd.NaT
            volume = float(bar.volume_shares)
            price = float(bar.amount_cny) / volume if volume > 0 else np.nan
            if not (np.isfinite(price) and np.isfinite(volume) and bar.low - .011 <= price <= bar.high + .011):
                continue
            rows.append((code, day, price, volume, bar.bar_end, trigger, digest))
    if not rows:
        raise ValueError("entry overlay has no covered next-session five-minute quotes")
    return pd.DataFrame(rows, columns=columns)
