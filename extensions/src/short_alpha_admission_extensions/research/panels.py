"""Materialize Gate 3 / Gate 4 inputs: live engines, benchmarks, and five PIT factors."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.etf.sources import query

# Active sleeves in ``live_low_turnover_v1`` (allocation > 0), stock-only engines.
LIVE_LOW_TURNOVER_ENGINE_IDS: tuple[str, ...] = (
    "val_lowvol_liquid_20d_v1",
    "sniper_panic_pcr_breadth_v1",
    "sue_pead_v1",
    "regime_continuous_allocation_v1",
    "industry_composite_rotation_v1",
    "small_val_lowvol_rev_20d_v1",
    "csi500_ind_pv_val_20d_v1",
    "pead_profit_gap_v1",
    "structure_repair_d15",
    "panic_rebound_v1",
    "regime_timing_sleeve_v1",
    "cgo_disposition_v1_d15",
)

BENCHMARK_INDEX_CODES = ("000300.SH", "000905.SH", "000852.SH")
FACTOR_NAMES = ("MKT", "SMB", "HML", "MOM", "LOWVOL")
DEFAULT_PANEL_ROOT = Path("var/pure_alpha_panels")


def engines_from_standalone(
    path: Path,
    *,
    strategy_ids: tuple[str, ...] | None = LIVE_LOW_TURNOVER_ENGINE_IDS,
    scenario_id: str | None = None,
) -> pd.DataFrame:
    """Wide daily net returns from ``standalone_strategy_daily_pnl.parquet``."""
    frame = pd.read_parquet(path)
    required = {"strategy_id", "trade_date", "net_return"}
    if not required.issubset(frame.columns):
        raise ValueError(f"{path} missing columns {sorted(required - set(frame.columns))}")
    frame = frame.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.normalize()
    if scenario_id is not None and "scenario_id" in frame.columns:
        frame = frame.loc[frame["scenario_id"].astype(str).eq(scenario_id)]
    if strategy_ids is not None:
        frame = frame.loc[frame["strategy_id"].astype(str).isin(strategy_ids)]
    if frame.empty:
        raise ValueError("no engine rows after filtering the standalone panel")
    wide = frame.pivot_table(index="trade_date", columns="strategy_id", values="net_return", aggfunc="mean")
    return wide.sort_index()


def benchmarks_from_index_daily(frame: pd.DataFrame) -> pd.DataFrame:
    """Daily simple returns for HS300 / CSI500 / CSI1000 from long ``index_daily``."""
    required = {"ts_code", "trade_date", "close"}
    if not required.issubset(frame.columns):
        raise ValueError("index_daily must include ts_code, trade_date, close")
    subset = frame.loc[frame["ts_code"].isin(BENCHMARK_INDEX_CODES)].copy()
    subset["trade_date"] = pd.to_datetime(subset["trade_date"]).dt.normalize()
    wide = subset.pivot(index="trade_date", columns="ts_code", values="close").sort_index()
    wide = wide.reindex(columns=list(BENCHMARK_INDEX_CODES))
    return wide.pct_change(fill_method=None).dropna(how="all")


def _index_returns(token: str, start: str, end: str) -> pd.DataFrame:
    frames = []
    for code in BENCHMARK_INDEX_CODES:
        chunk = query(token, "index_daily", ts_code=code, start_date=start.replace("-", ""), end_date=end.replace("-", ""))
        frames.append(chunk)
    daily = pd.concat(frames, ignore_index=True)
    return benchmarks_from_index_daily(daily)


def _load_stock_returns(data_root: Path, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    stock_dir = data_root / "stocks"
    if not stock_dir.is_dir():
        raise FileNotFoundError(f"missing stock bars directory: {stock_dir}")
    rows = []
    for path in sorted(stock_dir.glob("*_*.parquet")):
        code = path.stem.replace("_", ".")
        if not code.startswith(("sh.", "sz.")):
            continue
        bars = pd.read_parquet(path, columns=["trade_date", "pct_change"])
        bars["trade_date"] = pd.to_datetime(bars["trade_date"]).dt.normalize()
        bars = bars.dropna(subset=["trade_date"]).set_index("trade_date").reindex(calendar)
        ret = pd.to_numeric(bars["pct_change"], errors="coerce") / 100.0
        rows.append(ret.rename(code))
    if not rows:
        raise FileNotFoundError(f"no stock parquet files under {stock_dir}")
    return pd.concat(rows, axis=1)


def _load_daily_basic(data_root: Path, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    basic_path = data_root / "tushare/daily_basic/all_daily_basic.parquet"
    if not basic_path.is_file():
        alt = data_root / "daily_refresh/daily_basic/all_daily_basic.parquet"
        basic_path = alt if alt.is_file() else basic_path
    if not basic_path.is_file():
        raise FileNotFoundError(f"missing daily_basic aggregate: {basic_path}")
    basic = pd.read_parquet(basic_path)
    basic["trade_date"] = pd.to_datetime(basic["trade_date"]).dt.normalize()
    basic["stock_code"] = basic["stock_code"].astype(str)
    for column in ("circ_mv", "pb", "pe", "turnover_rate"):
        if column in basic.columns:
            basic[column] = pd.to_numeric(basic[column], errors="coerce")
    return basic.loc[basic["trade_date"].isin(calendar)]


def _quantile_spread(returns: pd.Series, labels: pd.Series, high_q: float = 0.7, low_q: float = 0.3) -> float:
    aligned = pd.concat([returns, labels], axis=1, join="inner").dropna()
    if len(aligned) < 30:
        return np.nan
    high = aligned.iloc[:, 1].quantile(high_q)
    low = aligned.iloc[:, 1].quantile(low_q)
    top = aligned.loc[aligned.iloc[:, 1] >= high, aligned.columns[0]]
    bottom = aligned.loc[aligned.iloc[:, 1] <= low, aligned.columns[0]]
    if top.empty or bottom.empty:
        return np.nan
    return float(top.mean() - bottom.mean())


def _normalize_barcode(code: str) -> str:
    text = str(code).strip()
    if text.startswith(("sh.", "sz.")):
        return text
    if len(text) == 6 and text.isdigit():
        return ("sh." if text.startswith(("5", "6", "9")) else "sz.") + text
    if text.endswith(".SH"):
        return "sh." + text.split(".")[0]
    if text.endswith(".SZ"):
        return "sz." + text.split(".")[0]
    return text.replace("_", ".")


def five_factors_from_local_data(
    data_root: Path,
    start: str,
    end: str,
    *,
    market_factors: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build daily MKT/SMB/HML/MOM/LOWVOL from mounted SAA release data."""
    calendar = pd.bdate_range(pd.Timestamp(start), pd.Timestamp(end))
    stock_ret = _load_stock_returns(data_root, calendar)
    basic = _load_daily_basic(data_root, calendar)
    basic["barcode"] = basic["stock_code"].map(_normalize_barcode)
    records = []
    if market_factors is not None:
        mkt = market_factors.get("000300.SH", market_factors.get("MKT"))
        smb = None
        if "000852.SH" in market_factors.columns and "000300.SH" in market_factors.columns:
            smb = market_factors["000852.SH"] - market_factors["000300.SH"]
        hs300 = mkt.reindex(calendar) if mkt is not None else pd.Series(np.nan, index=calendar)
        smb_series = smb.reindex(calendar) if smb is not None else pd.Series(np.nan, index=calendar)
    else:
        hs300 = smb_series = pd.Series(np.nan, index=calendar)
    for day in calendar:
        day_basic = basic.loc[basic["trade_date"].eq(day)]
        if day_basic.empty:
            continue
        merged = day_basic.copy()
        def _ret(barcode: str) -> float:
            if barcode not in stock_ret.columns:
                return np.nan
            value = stock_ret.at[day, barcode]
            return float(value) if pd.notna(value) else np.nan

        merged["ret"] = merged["barcode"].map(_ret)
        merged = merged.dropna(subset=["ret", "circ_mv"])
        if len(merged) < 100:
            continue

        def _mom(barcode: str) -> float:
            if barcode not in stock_ret.columns:
                return np.nan
            hist = stock_ret.loc[:day, barcode].dropna()
            if len(hist) < 140:
                return np.nan
            return float(hist.iloc[-120:-20].sum())

        def _vol(barcode: str) -> float:
            if barcode not in stock_ret.columns:
                return np.nan
            hist = stock_ret.loc[:day, barcode].dropna()
            if len(hist) < 60:
                return np.nan
            return float(hist.iloc[-60:].std())

        mom_label = merged["barcode"].map(_mom)
        vol_label = merged["barcode"].map(_vol)
        bp = 1.0 / merged["pb"].where(merged["pb"].gt(0))
        records.append({
            "trade_date": day,
            "MKT": float(hs300.get(day, np.nan)),
            "SMB": float(smb_series.get(day, np.nan)),
            "HML": _quantile_spread(merged["ret"], bp),
            "MOM": _quantile_spread(merged["ret"], mom_label),
            "LOWVOL": _quantile_spread(merged["ret"], -vol_label),
        })
    factors = pd.DataFrame(records).set_index("trade_date").sort_index()
    if factors.empty or factors[FACTOR_NAMES].isna().all().all():
        raise ValueError("factor panel is empty; check data_root coverage")
    return factors


def write_panel_bundle(
    destination: Path,
    *,
    engines: pd.DataFrame | None,
    benchmarks: pd.DataFrame,
    factors: pd.DataFrame | None,
    manifest_extra: dict | None = None,
) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    benchmarks.to_csv(destination / "benchmarks.csv")
    if engines is not None:
        engines.to_csv(destination / "engines.csv")
    if factors is not None:
        factors.to_csv(destination / "factors.csv")
    manifest = {
        "schema_version": "pure_alpha_panels/1.0",
        "engine_ids": [] if engines is None else list(engines.columns),
        "benchmark_columns": list(benchmarks.columns),
        "factor_columns": [] if factors is None else list(factors.columns),
        **(manifest_extra or {}),
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def load_panel_paths(root: Path) -> tuple[Path | None, Path | None, Path | None]:
    engines = root / "engines.csv"
    benchmarks = root / "benchmarks.csv"
    factors = root / "factors.csv"
    return (
        engines if engines.is_file() else None,
        benchmarks if benchmarks.is_file() else None,
        factors if factors.is_file() else None,
    )


def fetch_benchmarks_tushare(token: str, start: str, end: str) -> pd.DataFrame:
    if not token:
        raise ValueError("TUSHARE_TOKEN is required to fetch benchmark indices")
    start_s = pd.Timestamp(start).strftime("%Y%m%d")
    end_s = pd.Timestamp(end).strftime("%Y%m%d")
    return _index_returns(token, start_s, end_s)