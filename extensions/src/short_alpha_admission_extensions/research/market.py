"""Cross-asset market built from Tushare fund_daily, fund_adj and fund_nav.

Adjusted prices are raw bars times the PIT adjustment factor. Premium uses the
same raw-close versus announced unit-NAV rule as ``etf.defense``. Amount is
Tushare's thousand-yuan ``fund_daily.amount`` converted to yuan. A missing
adjustment factor is an error, not a column of ones.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file

from .cross_asset import CrossMarket

SCHEMA = "cross_asset_tushare/1.0"
TABLES = ("fund_daily.parquet", "fund_adj.parquet", "fund_nav.parquet", "index_daily.parquet", "trade_cal.parquet")


def _dates(frame: pd.DataFrame, column: str) -> pd.DataFrame:
    out = frame.copy()
    out[column] = pd.to_datetime(out[column])
    return out


def _premium(
    nav: pd.DataFrame, raw: pd.DataFrame, factor: pd.DataFrame,
) -> pd.DataFrame:
    result = pd.DataFrame(index=raw.index, columns=raw.columns, dtype=float)
    for code in nav["ts_code"].unique():
        if code not in raw.columns:
            continue
        observations = nav.loc[nav["ts_code"].eq(code)].copy()
        observations["unit_nav"] = observations["unit_nav"].where(observations["unit_nav"].gt(0))
        observations = observations.dropna(subset=["unit_nav", "ann_date", "nav_date"])
        observations = observations.loc[observations["ann_date"].ge(observations["nav_date"])]
        observations = observations.sort_values(["ann_date", "nav_date", "update_flag"])
        # A late correction to an older NAV must not replace a newer valuation.
        observations = observations.loc[observations["nav_date"].eq(observations["nav_date"].cummax())]
        known = pd.merge_asof(
            raw.index.to_frame(index=False, name="signal_date"),
            observations[["ann_date", "nav_date", "unit_nav"]],
            left_on="signal_date", right_on="ann_date", allow_exact_matches=False,
        ).set_index("signal_date")
        valuation_date = pd.DatetimeIndex(known["nav_date"])
        location = raw.index.get_indexer(valuation_date)
        age = np.arange(len(raw)) - location
        reference_factor = factor[code].reindex(valuation_date).set_axis(raw.index)
        matched_close = raw[code].reindex(valuation_date).set_axis(raw.index)
        unit_nav = known["unit_nav"]
        result[code] = pd.concat([
            matched_close.div(unit_nav).sub(1),
            raw[code].div(unit_nav).sub(1),
        ], axis=1).max(axis=1, skipna=False).where(
            (location >= 0) & (age <= 5) & factor[code].eq(reference_factor),
        )
    return result


def _wide(frame: pd.DataFrame, field: str, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    wide = frame.pivot(index="trade_date", columns="ts_code", values=field)
    wide.index = pd.DatetimeIndex(pd.to_datetime(wide.index)).as_unit("ns")
    return wide.reindex(calendar)


def build_market_from_frames(
    daily: pd.DataFrame,
    adjustment: pd.DataFrame,
    nav: pd.DataFrame,
    calendar: pd.DatetimeIndex,
    index_daily: pd.DataFrame,
    *,
    fallback_nav_codes: set[str] | None = None,
) -> tuple[CrossMarket, dict[str, str]]:
    """Build one market. ``amount`` in ``daily`` is Tushare thousand-yuan units."""
    daily = _dates(daily, "trade_date")
    adjustment = _dates(adjustment, "trade_date")
    index_daily = _dates(index_daily, "trade_date")
    nav = nav.copy()
    for column in ("ann_date", "nav_date"):
        nav[column] = pd.to_datetime(nav[column]).astype("datetime64[ns]")
    for column in ("open", "close", "amount"):
        daily[column] = pd.to_numeric(daily[column], errors="raise")
    adjustment["adj_factor"] = pd.to_numeric(adjustment["adj_factor"], errors="raise")
    daily = daily.loc[daily["close"].gt(0) & daily["open"].gt(0) & daily["amount"].gt(0)]
    calendar = pd.DatetimeIndex(pd.to_datetime(calendar)).as_unit("ns").sort_values()
    codes = list(dict.fromkeys(daily["ts_code"]))
    raw_close = _wide(daily, "close", calendar).reindex(columns=codes)
    raw_open = _wide(daily, "open", calendar).reindex(columns=codes)
    factor = _wide(adjustment, "adj_factor", calendar).reindex(columns=codes)
    observed = raw_close.notna()
    if ((~np.isfinite(factor) | factor.le(0)) & observed).any().any():
        raise ValueError("positive fund_adj is required on every observed fund_daily bar")
    amount = _wide(daily, "amount", calendar).mul(1_000).reindex(columns=codes)
    premium = _premium(nav, raw_close, factor)
    fallback = fallback_nav_codes or set()
    diagnostics = {}
    for code in premium.columns:
        sample = premium[code].dropna().tail(120)
        if sample.empty:
            diagnostics[code] = "premium missing"
        else:
            median_abs = float(sample.abs().median())
            if code in fallback and median_abs > 0.05:
                premium[code] = np.nan
                diagnostics[code] = f"eastmoney premium scale rejected (median_abs={median_abs:.4f})"
            else:
                diagnostics[code] = f"median_abs_premium={median_abs:.4f}"
    benchmarks = _wide(index_daily, "close", calendar)
    return CrossMarket(
        opens=raw_open.mul(factor),
        closes=raw_close.mul(factor),
        amount=amount,
        premium=premium,
        benchmarks=benchmarks,
    ), diagnostics


def load_snapshot(source: Path) -> tuple[CrossMarket, dict[str, str]]:
    manifest_path = source / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != SCHEMA:
        raise ValueError(
            "cross-asset snapshot must be cross_asset_tushare/1.0; "
            "a Tencent close_raw snapshot is not usable"
        )
    for name in TABLES:
        path = source / name
        if sha256_file(path) != manifest["sha256"][name]:
            raise ValueError(f"snapshot hash mismatch: {name}")
    daily = pd.read_parquet(source / "fund_daily.parquet")
    adjustment = pd.read_parquet(source / "fund_adj.parquet")
    nav = pd.read_parquet(source / "fund_nav.parquet")
    index_daily = pd.read_parquet(source / "index_daily.parquet")
    calendar_frame = pd.read_parquet(source / "trade_cal.parquet")
    calendar_frame["cal_date"] = pd.to_datetime(calendar_frame["cal_date"])
    open_days = calendar_frame.loc[calendar_frame["is_open"].astype(int).eq(1), "cal_date"]
    calendar = pd.DatetimeIndex(open_days).sort_values()
    fallback_codes = set(manifest.get("fallback_nav_codes") or ())
    return build_market_from_frames(
        daily, adjustment, nav, calendar, index_daily, fallback_nav_codes=fallback_codes,
    )
