"""Small Tushare pulls for research scripts (no local TuShare root required)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
BAR_CACHE = _PROJECT_ROOT / "var" / "tushare_research" / "stock_daily_bars.parquet"
FINA_CACHE = _PROJECT_ROOT / "var" / "tushare_research" / "fina_indicator.parquet"

_LIQUID_TS_CODES = (
    "000001.SZ",
    "000002.SZ",
    "600000.SH",
    "600519.SH",
    "601318.SH",
    "000858.SZ",
    "002594.SZ",
    "300750.SZ",
    "601012.SH",
    "000333.SZ",
)

_ENGINE_ETF_CODES = (
    "510300.SH",
    "510500.SH",
    "512100.SH",
    "518880.SH",
    "511880.SH",
    "513100.SH",
    "513500.SH",
    "511090.SH",
    "159980.SZ",
    "511010.SH",
)


def _tushare_post(token: str, api: str, fields: str, **params: str) -> pd.DataFrame:
    payload = json.dumps({
        "api_name": api,
        "token": token,
        "params": params,
        "fields": fields,
    }).encode()
    request = Request(
        "https://api.tushare.pro",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(4):
        try:
            with urlopen(request, timeout=60) as response:
                result = json.load(response)
        except (URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)
            continue
        if result.get("code") == 0:
            data = result.get("data") or {}
            items = data.get("items") or []
            cols = data.get("fields") or fields.split(",")
            return pd.DataFrame(items, columns=cols)
        if result.get("code") in {40203, 40204} and attempt < 3:
            time.sleep(5 * (attempt + 1))
            continue
        raise ValueError(f"Tushare {api} code {result.get('code')}: {result.get('msg')}")
    raise ValueError(f"Tushare {api} exhausted retries")


def ts_code_to_stock_code(ts_code: str) -> str:
    code, exch = ts_code.split(".")
    prefix = {"SZ": "sz", "SH": "sh", "BJ": "bj"}.get(exch, exch.lower())
    return f"{prefix}.{code}"


def fetch_stock_daily(
    token: str,
    *,
    start: str,
    end: str,
    ts_codes: tuple[str, ...] | None = None,
    cache_path: Path | None = BAR_CACHE,
) -> pd.DataFrame:
    """OHLCV daily for event-formula research."""
    if cache_path and cache_path.is_file():
        cached = pd.read_parquet(cache_path)
        cached["trade_date"] = pd.to_datetime(cached["trade_date"])
        subset = cached.loc[cached["trade_date"].between(start, end)]
        if not subset.empty:
            return subset
    codes = ts_codes or _LIQUID_TS_CODES
    frames: list[pd.DataFrame] = []
    for ts_code in codes:
        chunk = _tushare_post(
            token,
            "daily",
            "ts_code,trade_date,open,close,vol",
            ts_code=ts_code,
            start_date=start.replace("-", ""),
            end_date=end.replace("-", ""),
        )
        if chunk.empty:
            continue
        chunk["stock_code"] = ts_code_to_stock_code(ts_code)
        chunk["trade_date"] = pd.to_datetime(chunk["trade_date"], format="%Y%m%d")
        chunk["volume"] = pd.to_numeric(chunk["vol"], errors="coerce")
        for col in ("open", "close"):
            chunk[col] = pd.to_numeric(chunk[col], errors="coerce")
        frames.append(
            chunk[["stock_code", "trade_date", "open", "close", "volume"]].dropna(
                subset=["open", "close", "volume"],
            ),
        )
        time.sleep(0.35)
    if not frames:
        raise ValueError("Tushare daily returned no rows for the requested universe")
    out = pd.concat(frames, ignore_index=True)
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        out.to_parquet(cache_path, index=False)
    return out


def fetch_fina_indicator_net_profit(
    token: str,
    *,
    start: str,
    end: str,
    ts_codes: tuple[str, ...] | None = None,
    cache_path: Path | None = FINA_CACHE,
) -> pd.DataFrame:
    if cache_path and cache_path.is_file():
        cached = pd.read_parquet(cache_path)
        for col in ("ann_date", "period"):
            cached[col] = pd.to_datetime(cached[col])
        subset = cached
        if not subset.empty:
            return subset
    codes = ts_codes or _LIQUID_TS_CODES[:5]
    frames: list[pd.DataFrame] = []
    for ts_code in codes:
        chunk = _tushare_post(
            token,
            "income",
            "ts_code,ann_date,end_date,n_income_attr_p",
            ts_code=ts_code,
            start_date=start.replace("-", ""),
            end_date=end.replace("-", ""),
        )
        if chunk.empty:
            continue
        chunk["stock_code"] = ts_code_to_stock_code(ts_code)
        chunk["ann_date"] = pd.to_datetime(chunk["ann_date"], format="%Y%m%d", errors="coerce")
        chunk["period"] = pd.to_datetime(chunk["end_date"], format="%Y%m%d", errors="coerce")
        chunk["net_profit"] = pd.to_numeric(chunk["n_income_attr_p"], errors="coerce")
        frames.append(
            chunk[["stock_code", "ann_date", "period", "net_profit"]].dropna(
                subset=["ann_date", "period", "net_profit"],
            ),
        )
        time.sleep(0.2)
    if not frames:
        return pd.DataFrame(columns=["stock_code", "ann_date", "period", "net_profit"])
    out = pd.concat(frames, ignore_index=True)
    if cache_path:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        out.to_parquet(cache_path, index=False)
    return out


def build_factor_panel_from_index_daily(index_daily: pd.DataFrame) -> pd.DataFrame:
    """Five risk columns from CSI index closes (real prices, research proxy labels)."""
    frame = index_daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    wide = (
        frame.pivot_table(index="trade_date", columns="ts_code", values="close")
        .sort_index()
    )
    required = ("000300.SH", "000905.SH", "000852.SH")
    for code in required:
        if code not in wide.columns:
            raise ValueError(f"index_daily missing {code}")
    ret = wide.pct_change(fill_method=None)
    mkt = ret["000300.SH"]
    smb = ret["000852.SH"] - ret["000300.SH"]
    hml = ret["000905.SH"] - ret["000300.SH"]
    mom = mkt.rolling(20, min_periods=20).sum()
    lowvol = -mkt.rolling(20, min_periods=20).std()
    out = pd.DataFrame(
        {"MKT": mkt, "SMB": smb, "HML": hml, "MOM": mom, "LOWVOL": lowvol},
    ).dropna(how="any")
    out.index.name = "trade_date"
    return out


def build_engine_panel_from_fund_daily(
    fund_daily: pd.DataFrame,
    fund_adj: pd.DataFrame,
    *,
    codes: tuple[str, ...] | None = None,
) -> pd.DataFrame:
    """Daily returns for diversified ETF sleeves (real TuShare fund_daily + fund_adj)."""
    use_codes = codes or _ENGINE_ETF_CODES
    daily = fund_daily.loc[fund_daily["ts_code"].isin(use_codes)].copy()
    adj = fund_adj.loc[fund_adj["ts_code"].isin(use_codes)].copy()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"], format="%Y%m%d", errors="coerce")
    adj["trade_date"] = pd.to_datetime(adj["trade_date"], format="%Y%m%d", errors="coerce")
    daily["close"] = pd.to_numeric(daily["close"], errors="coerce")
    adj["adj_factor"] = pd.to_numeric(adj["adj_factor"], errors="coerce")
    merged = daily.merge(adj[["ts_code", "trade_date", "adj_factor"]], on=["ts_code", "trade_date"], how="left")
    merged["adj_close"] = merged["close"] * merged["adj_factor"]
    merged = merged.dropna(subset=["adj_close"])
    wide = merged.pivot_table(index="trade_date", columns="ts_code", values="adj_close").sort_index()
    rets = wide.pct_change(fill_method=None).dropna(how="all")
    rets.columns = [str(c).replace(".", "_") for c in rets.columns]
    rets.index.name = "trade_date"
    return rets


def write_gate_panels(
    snapshot_dir: Path,
    output_dir: Path,
) -> tuple[Path, Path]:
    """Write factors.csv and engines.csv under output_dir from a cross-asset snapshot."""
    index_path = snapshot_dir / "index_daily.parquet"
    fund_daily_path = snapshot_dir / "fund_daily.parquet"
    fund_adj_path = snapshot_dir / "fund_adj.parquet"
    for path in (index_path, fund_daily_path, fund_adj_path):
        if not path.is_file():
            raise FileNotFoundError(path)
    output_dir.mkdir(parents=True, exist_ok=True)
    factors = build_factor_panel_from_index_daily(pd.read_parquet(index_path))
    engines = build_engine_panel_from_fund_daily(
        pd.read_parquet(fund_daily_path),
        pd.read_parquet(fund_adj_path),
    )
    factors_path = output_dir / "factors.csv"
    engines_path = output_dir / "engines.csv"
    factors.reset_index().to_csv(factors_path, index=False)
    engines.reset_index().to_csv(engines_path, index=False)
    meta = {
        "factors_rows": len(factors),
        "engines_rows": len(engines),
        "engine_columns": list(engines.columns),
        "note": "factors=CSI index proxy; engines=ETF adj returns from same snapshot",
    }
    (output_dir / "gate_panels_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return engines_path, factors_path