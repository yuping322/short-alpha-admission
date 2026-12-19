"""Tushare acquisition for the fixed, versioned ETF defense research universe."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file

UNIVERSE = {
    "518880.SH": "gold",
    "511090.SH": "duration",
    "511010.SH": "duration",
    "511880.SH": "reserve",
    "511360.SH": "reserve",
    "510300.SH": "china",
    "510500.SH": "china",
    "512100.SH": "china",
    "512890.SH": "china",
    "513100.SH": "overseas",
    "513500.SH": "overseas",
    "513180.SH": "overseas",
    "513690.SH": "overseas",
}
BENCHMARKS = ("000852.SH", "000300.SH")
FIELDS = {
    "trade_cal": "cal_date,is_open",
    "fund_daily": "ts_code,trade_date,open,close,pre_close,amount",
    "fund_adj": "ts_code,trade_date,adj_factor",
    "fund_nav": "ts_code,ann_date,nav_date,unit_nav,update_flag",
    "index_daily": "ts_code,trade_date,close",
}


PANIC_SNIPER_UNIVERSE = {
    # Broad-market & growth (6 existing + 3 new)
    "510300.SH": "broad",
    "510500.SH": "broad",
    "512100.SH": "broad",
    "159915.SZ": "broad",
    "588000.SH": "broad",
    "510880.SH": "dividend",
    # Sector & thematic (10 new)
    "159928.SZ": "sector",
    "512000.SH": "sector",
    "512010.SH": "sector",
    "512400.SH": "sector",
    "512480.SH": "sector",
    "512660.SH": "sector",
    "512800.SH": "sector",
    "515030.SH": "sector",
    "515220.SH": "sector",
    "515790.SH": "sector",
    # Overseas & defensive / cash park (4)
    "513100.SH": "overseas",
    "513050.SH": "overseas",
    "518880.SH": "gold",
    "511010.SH": "duration",
    "511260.SH": "duration",
    "511360.SH": "reserve",
}
PANIC_SNIPER_CASH_PARK = ("511880.SH", "511010.SH", "511360.SH")
PANIC_SNIPER_FIELDS = {
    **FIELDS,
    "fund_daily": "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
}


def query(token: str, api: str, **params: str) -> pd.DataFrame:
    request = Request(
        "https://api.tushare.pro",
        data=json.dumps({
            "api_name": api, "token": token, "params": params, "fields": FIELDS[api],
        }).encode(),
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=25) as response:
                result = json.load(response)
            break
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    if result["code"] != 0:
        raise ValueError(f"Tushare {api} refused the query (code {result['code']})")
    data = result["data"]
    if data is None:
        return pd.DataFrame(columns=FIELDS[api].split(","))
    return pd.DataFrame(data["items"], columns=data["fields"])


def acquire(token: str, start: str, end: str, destination: Path) -> None:
    if not token:
        raise ValueError("TUSHARE_TOKEN is required")
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    if first > last or last.date() > datetime.now(ZoneInfo("Asia/Shanghai")).date():
        raise ValueError("invalid or future acquisition interval")
    destination.mkdir(parents=True, exist_ok=False)
    periods = [
        (max(first, pd.Timestamp(year, 1, 1)).strftime("%Y%m%d"),
         min(last, pd.Timestamp(year, 12, 31)).strftime("%Y%m%d"))
        for year in range(first.year, last.year + 1)
    ]
    hashes = {}
    for api in FIELDS:
        if api == "trade_cal":
            selectors = [{"exchange": "SSE"}]
        else:
            symbols = UNIVERSE
            if api == "index_daily":
                symbols = BENCHMARKS
            if api == "fund_nav":
                symbols = [code for code in UNIVERSE if UNIVERSE[code] == "overseas"]
            selectors = [{"ts_code": code} for code in symbols]
        frames = []
        for selector in selectors:
            frame = query(token, api, start_date=periods[0][0], end_date=periods[-1][1], **selector)
            # fund_daily has a lower row cap than several other Tushare endpoints.
            if len(frame) >= 1900 or len(periods) > 8 or api == "trade_cal":
                frame = pd.concat([
                    query(token, api, start_date=lo, end_date=hi, **selector)
                    for lo, hi in periods
                ], ignore_index=True)
            if frame.empty:
                raise ValueError(f"empty Tushare {api} history for {selector}")
            frames.append(frame)
        path = destination / f"{api}.parquet"
        pd.concat([frame for frame in frames if not frame.empty], ignore_index=True).to_parquet(
            path, index=False,
        )
        hashes[path.name] = sha256_file(path)
    (destination / "manifest.json").write_text(json.dumps({
        "source": "Tushare Pro", "schema_version": "etf_defense_data/1.0",
        "start": start, "end": end, "retrieved_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "sha256": hashes,
    }, indent=2) + "\n", encoding="utf-8")
