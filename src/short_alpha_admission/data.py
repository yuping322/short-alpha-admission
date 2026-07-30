from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd


_CACHE: dict[tuple[object, ...], pd.DataFrame] = {}


def require_unique(df: pd.DataFrame, keys: list[str], source: str) -> pd.DataFrame:
    """Fail before a many-to-many join can silently inflate holdings or PnL."""
    if df.empty:
        return df
    duplicate_count = int(df.duplicated(keys).sum())
    if duplicate_count:
        raise ValueError(f"{source} has {duplicate_count} duplicate rows on {keys}")
    return df


def stock_code(value: object) -> str:
    text = str(value).strip()
    if "." in text:
        left, right = text.split(".", 1)
        if left.lower() in {"sh", "sz", "bj"}:
            return f"{left.lower()}.{right.zfill(6)}"
        if right.upper() in {"SH", "SZ", "BJ"}:
            return f"{right.lower()}.{left.zfill(6)}"
    digits = re.sub(r"\D", "", text)
    if len(digits) < 6:
        return ""
    digits = digits[-6:]
    prefix = "sh" if digits.startswith(("5", "6", "9")) else "sz"
    if digits.startswith(("4", "8", "9")):
        prefix = "bj"
    return f"{prefix}.{digits}"


def zscore(values: pd.Series) -> pd.Series:
    std = values.std(ddof=0)
    if not np.isfinite(std) or std == 0:
        return pd.Series(0.0, index=values.index)
    return (values - values.mean()) / std


def amount_to_cny(panel: pd.DataFrame, column: str = "amount") -> pd.Series:
    """Normalize mixed local amount caches to CNY using date-level scale detection.

    Older local files contain raw CNY while newer cache partitions may contain
    thousand-CNY.  The cross-sectional daily median makes the conversion
    explicit and avoids treating a 20m CNY liquidity threshold as 20k.
    """
    amount = pd.to_numeric(panel.get(column), errors="coerce")
    if "trade_date" not in panel:
        return amount
    daily_median = amount.groupby(pd.to_datetime(panel["trade_date"])).transform("median")
    return amount.where(daily_median.ge(10_000_000), amount * 1_000.0)


def normalize_vwap_price(panel: pd.DataFrame, vwap_column: str = "vwap") -> pd.Series:
    """Repair the known 0.1x local VWAP cache scale before execution."""
    vwap = pd.to_numeric(panel.get(vwap_column), errors="coerce")
    close = pd.to_numeric(panel.get("close"), errors="coerce")
    ratio = (vwap / close.replace(0, np.nan)).replace([np.inf, -np.inf], np.nan)
    median_ratio = ratio.median()
    if pd.notna(median_ratio) and 0 < median_ratio < 0.3:
        return vwap * 10.0
    if pd.notna(median_ratio) and median_ratio > 3.0:
        return vwap / 10.0
    return vwap


def universe(root: Path, pool: str = "csi1000") -> list[str]:
    files = sorted((root / "data" / "universe").glob(f"{pool}_*.txt"))
    if files:
        return [stock_code(x) for x in files[-1].read_text().splitlines() if x.strip()]
    return [stock_code(p.stem) for p in (root / "data" / "stocks").glob("*.parquet")]


def stock_panel(root: Path, codes: Iterable[str], start: str, end: str | None) -> pd.DataFrame:
    key = ("stock", str(root), tuple(sorted(set(codes))), start, end)
    if key in _CACHE:
        return _CACHE[key].copy()
    frames: list[pd.DataFrame] = []
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end) if end else None
    for code in sorted(set(codes)):
        path = root / "data" / "stocks" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        if "trade_date" not in df.columns:
            continue
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        df = df[df["trade_date"].ge(start_ts)]
        if end_ts is not None:
            df = df[df["trade_date"].le(end_ts)]
        if not df.empty:
            df["stock_code"] = code
            frames.append(df)
    if not frames:
        return pd.DataFrame()
    panel = pd.concat(frames, ignore_index=True)
    panel["stock_code"] = panel["stock_code"].map(stock_code)
    panel = panel.sort_values(["stock_code", "trade_date"])
    panel = require_unique(panel, ["stock_code", "trade_date"], "stock_panel")
    _CACHE[key] = panel
    return panel.copy()


def benchmark_panel(root: Path, benchmark_id: str = "csi1000") -> pd.DataFrame:
    """Load a point-in-time market benchmark used by regime gates."""
    key = ("benchmark", str(root), benchmark_id)
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "benchmark" / f"benchmark_{benchmark_id}.parquet"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(path).copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame = require_unique(frame, ["trade_date"], f"benchmark_{benchmark_id}")
    _CACHE[key] = frame
    return frame.copy()


def option_pcr(root: Path) -> pd.DataFrame:
    """Return the daily mean option PCR across the locally available contracts."""
    key = ("option_pcr", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "cross_asset" / "option_pcr.parquet"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(path).copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame["pcr_volume"] = pd.to_numeric(frame["pcr_volume"], errors="coerce")
    result = frame.dropna(subset=["trade_date", "pcr_volume"]).groupby("trade_date", as_index=False).agg(
        pcr_volume=("pcr_volume", "mean"),
        pcr_contracts=("option_symbol", "nunique"),
    )
    result = require_unique(result, ["trade_date"], "option_pcr")
    _CACHE[key] = result
    return result.copy()


def daily_basic(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("daily_basic", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    requested = set(codes)
    directory = root / "data" / "tushare" / "daily_basic"
    per_stock_paths = [directory / f"{code.replace('.', '_')}.parquet" for code in sorted(requested)]
    frames = []
    for path in per_stock_paths:
        if not path.exists():
            continue
        frame = pd.read_parquet(path)
        frame["stock_code"] = path.stem
        frames.append(frame)
    if frames:
        df = pd.concat(frames, ignore_index=True)
    else:
        path = directory / "all_daily_basic.parquet"
        if not path.exists():
            return pd.DataFrame()
        df = pd.read_parquet(path)
        if "stock_code" not in df.columns and "ts_code" in df.columns:
            df["stock_code"] = df["ts_code"].map(stock_code)
    if "turnover_rate_f" not in df.columns and "turnover_rate" in df.columns:
        df["turnover_rate_f"] = df["turnover_rate"]
    df["stock_code"] = df["stock_code"].map(stock_code)
    df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    result = df[df["stock_code"].isin(requested)].copy()
    result = require_unique(result, ["stock_code", "trade_date"], "daily_basic")
    _CACHE[key] = result
    return result.copy()


def moneyflow(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("moneyflow", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "moneyflow" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    result = require_unique(result, ["stock_code", "trade_date"], "moneyflow")
    _CACHE[key] = result
    return result.copy()


def industry(root: Path) -> pd.DataFrame:
    key = ("industry", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "industry" / "industry_2026-06.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    df["stock_code"] = df["stock_code"].map(stock_code)
    if "industry_l2" not in df:
        df["industry_l2"] = df.get("industry", "UNKNOWN")
    result = df[[c for c in ["stock_code", "industry_l2", "industry"] if c in df.columns]].drop_duplicates("stock_code")
    _CACHE[key] = result
    return result.copy()


def industry_pit(root: Path, codes: Iterable[str], start: str, end: str | None) -> pd.DataFrame:
    """Load daily SW2021 membership for point-in-time industry assignment."""
    key = ("industry_pit", str(root), tuple(sorted(set(codes))), start, end)
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "industry_pit" / "sw2021_membership_daily.parquet"
    if not path.exists():
        return pd.DataFrame()
    frame = pd.read_parquet(path, columns=["trade_date", "ts_code", "stock_code", "industry", "l2_name"]).copy()
    if "stock_code" not in frame:
        frame["stock_code"] = frame["ts_code"].map(stock_code)
    else:
        frame["stock_code"] = frame["stock_code"].map(stock_code)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame["industry_l2"] = frame["l2_name"].fillna(frame["industry"])
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end) if end else None
    frame = frame[frame["stock_code"].isin(set(codes)) & frame["trade_date"].ge(start_ts)]
    if end_ts is not None:
        frame = frame[frame["trade_date"].le(end_ts)]
    result = frame[["stock_code", "trade_date", "industry_l2"]].dropna(subset=["stock_code", "trade_date"])
    result = require_unique(result, ["stock_code", "trade_date"], "industry_pit")
    _CACHE[key] = result
    return result.copy()


def ths_theme(root: Path) -> pd.DataFrame:
    key = ("ths_theme", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "ths_index" / "static.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "index_code" in df.columns:
        df["index_code"] = df["index_code"].astype(str)
    if "list_date" in df.columns:
        df["list_date"] = pd.to_datetime(df["list_date"], errors="coerce")
    _CACHE[key] = df
    return df.copy()


def ths_member(root: Path) -> pd.DataFrame:
    key = ("ths_member", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "ths_member" / "static.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    for col in ["index_code", "stock_code"]:
        if col in df.columns:
            df[col] = df[col].astype(str)
    for col in ["in_date", "out_date"]:
        if col in df.columns:
            df[col] = pd.to_datetime(df[col], errors="coerce")
    _CACHE[key] = df
    return df.copy()


def hsgt(root: Path) -> pd.DataFrame:
    key = ("hsgt", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "hsgt" / "all.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "trade_date" in df.columns:
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    _CACHE[key] = df
    return df.copy()


def hsgt_top10(root: Path) -> pd.DataFrame:
    key = ("hsgt_top10", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "hsgt_top10" / "hsgt_top10.parquet"
    if not path.exists():
        path = root / "data" / "tushare" / "hsgt_top10" / "all.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "trade_date" in df.columns:
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    if "ts_code" in df.columns and "stock_code" not in df.columns:
        df["stock_code"] = df["ts_code"].map(stock_code)
    _CACHE[key] = df
    return df.copy()


def margin_detail(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("margin_detail", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "margin_detail" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        if "trade_date" in df.columns:
            df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def forecast(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("forecast", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "forecast" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        for col in ["end_date", "ann_date"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def express(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("express", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "express" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        for col in ["end_date", "ann_date"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def fina_indicator(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("fina_indicator", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "fina_indicator" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        for col in ["pub_date", "stat_date"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def block_trade(root: Path) -> pd.DataFrame:
    key = ("block_trade", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "block_trade" / "all.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "trade_date" in df.columns:
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
    if "stock_code" in df.columns:
        df["stock_code"] = df["stock_code"].map(stock_code)
    _CACHE[key] = df
    return df.copy()


def top10_holders(root: Path) -> pd.DataFrame:
    key = ("top10_holders", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    base = root / "data" / "tushare" / "top10_holders"
    files = sorted(base.glob("*.parquet")) if base.exists() else []
    if not files:
        return pd.DataFrame()
    frames = []
    for path in files:
        df = pd.read_parquet(path)
        if "end_date" in df.columns:
            df["end_date"] = pd.to_datetime(df["end_date"], errors="coerce")
        if "stock_code" in df.columns:
            df["stock_code"] = df["stock_code"].map(stock_code)
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def top10_floatholders(root: Path) -> pd.DataFrame:
    key = ("top10_floatholders", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    base = root / "data" / "tushare" / "top10_floatholders"
    files = sorted(base.glob("*.parquet")) if base.exists() else []
    if not files:
        return pd.DataFrame()
    frames = []
    for path in files:
        df = pd.read_parquet(path)
        if "end_date" in df.columns:
            df["end_date"] = pd.to_datetime(df["end_date"], errors="coerce")
        if "stock_code" in df.columns:
            df["stock_code"] = df["stock_code"].map(stock_code)
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def stk_holdernumber(root: Path) -> pd.DataFrame:
    key = ("stk_holdernumber", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    base = root / "data" / "tushare" / "stk_holdernumber"
    files = sorted(base.glob("*.parquet")) if base.exists() else []
    if not files:
        return pd.DataFrame()
    frames = []
    for path in files:
        df = pd.read_parquet(path)
        if "trade_date" in df.columns:
            df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        if "stock_code" in df.columns:
            df["stock_code"] = df["stock_code"].map(stock_code)
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def repurchase(root: Path) -> pd.DataFrame:
    key = ("repurchase", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    path = root / "data" / "tushare" / "repurchase" / "all.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "stock_code" in df.columns:
        df["stock_code"] = df["stock_code"].map(stock_code)
    _CACHE[key] = df
    return df.copy()


def keyword_news(root: Path) -> pd.DataFrame:
    key = ("keyword_news", str(root))
    if key in _CACHE:
        return _CACHE[key].copy()
    kw_dir = root / "data" / "tushare" / "keyword"
    files = sorted(kw_dir.glob("*.parquet")) if kw_dir.exists() else []
    if not files:
        return pd.DataFrame()
    frames = []
    for path in files:
        df = pd.read_parquet(path)
        if "发布时间" in df.columns:
            df["trade_date"] = pd.to_datetime(df["发布时间"], errors="coerce")
        if "stock_code" in df.columns:
            df["stock_code"] = df["stock_code"].map(stock_code)
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    _CACHE[key] = result
    return result.copy()


def limit_panel(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    key = ("limit", str(root), tuple(sorted(set(codes))))
    if key in _CACHE:
        return _CACHE[key].copy()
    frames = []
    for code in sorted(set(codes)):
        path = root / "data" / "tushare" / "stk_limit" / f"{code.replace('.', '_')}.parquet"
        if not path.exists():
            continue
        df = pd.read_parquet(path)
        df["stock_code"] = code
        df["trade_date"] = pd.to_datetime(df["trade_date"], errors="coerce")
        frames.append(df)
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    result = require_unique(result, ["stock_code", "trade_date"], "limit_panel")
    _CACHE[key] = result
    return result.copy()


def static_st_flags(root: Path, codes: Iterable[str]) -> pd.DataFrame:
    """Best available ST fallback; callers must record that it is not PIT history."""
    data_root = root / "data" if (root / "data").exists() else root
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    if not path.exists():
        return pd.DataFrame(columns=["stock_code", "is_st_static"])
    df = pd.read_parquet(path, columns=["stock_code", "name"])
    df["stock_code"] = df["stock_code"].map(stock_code)
    df = df[df["stock_code"].isin(set(codes))].drop_duplicates("stock_code")
    df["is_st_static"] = df["name"].astype(str).str.contains(r"ST|\*ST", regex=True, na=False)
    return df[["stock_code", "is_st_static"]]


def lhb(root: Path, start: str, end: str | None) -> pd.DataFrame:
    paths = [root / "data" / "tushare" / "lhb_detail" / "lhb_detail_full.parquet", root / "data" / "lhb_full.parquet"]
    path = next((p for p in paths if p.exists()), None)
    if path is None:
        return pd.DataFrame()
    df = pd.read_parquet(path)
    df["trade_date"] = pd.to_datetime(df.get("上榜日"), errors="coerce")
    df["stock_code"] = df.get("代码", "").map(stock_code)
    df = df[df["trade_date"].ge(pd.Timestamp(start))]
    if end:
        df = df[df["trade_date"].le(pd.Timestamp(end))]
    df["net_buy"] = pd.to_numeric(df.get("龙虎榜净买额"), errors="coerce")
    df["float_mv"] = pd.to_numeric(df.get("流通市值"), errors="coerce")
    text = df.get("解读", pd.Series("", index=df.index)).astype(str)
    df["inst_hint"] = text.str.contains("机构买入", na=False)
    df["reason_group"] = np.select(
        [df.get("上榜原因", "").astype(str).str.contains("涨幅|收盘价格涨幅"),
         df.get("上榜原因", "").astype(str).str.contains("跌幅|收盘价格跌幅"),
         df.get("上榜原因", "").astype(str).str.contains("连续三个交易日"),
         df.get("上榜原因", "").astype(str).str.contains("换手")],
        ["up", "down", "triple_day", "turnover"], default="other")
    return df.dropna(subset=["trade_date", "stock_code"])
