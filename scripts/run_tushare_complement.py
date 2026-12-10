"""Download a Tushare release and run the five complement sleeves.

Reads TUSHARE_TOKEN from the environment. Writes the release under --root
(outside the git tree by default) and prints signal counts plus a stitched
next-VWAP net return. Daily bars and daily basics are the whole market.
Financial statements come from the period VIP endpoints. Shenwan membership
uses each name's industry entry date, so a later reclassification replaces
the earlier one.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.breadth_gated_small_cap import build_breadth_gated_small_cap
from short_alpha_admission_extensions.strategies.gross_profitability import build_gross_profitability
from short_alpha_admission_extensions.strategies.hs300_temperature_switch import build_hs300_temperature_switch
from short_alpha_admission_extensions.strategies.industry_session_split import build_industry_session_split
from short_alpha_admission_extensions.strategies.size_style_switch import build_size_style_switch

BUILDERS = {
    "industry_session_split_v1": (build_industry_session_split, 20),
    "breadth_gated_small_cap_v1": (build_breadth_gated_small_cap, 5),
    "gross_profitability_v1": (build_gross_profitability, 20),
    "hs300_temperature_switch_v1": (build_hs300_temperature_switch, 20),
    "size_style_switch_v1": (build_size_style_switch, 5),
}


def _normalize_symbol(symbol: str) -> str:
    text = str(symbol).strip().lower().replace(".", "")
    if text.startswith(("sh", "sz", "bj")):
        exchange, digits = text[:2], text[2:]
    elif text.endswith(("sh", "sz", "bj")):
        exchange, digits = text[-2:], text[:-2]
    else:
        digits = text
        exchange = "sh" if digits.startswith(("5", "6", "9")) else "bj" if digits.startswith(("4", "8")) else "sz"
    return f"{exchange}.{digits.zfill(6)[-6:]}"


def _call(pro, name: str, fn):
    last: Exception | None = None
    for attempt in range(8):
        try:
            frame = fn()
            return frame if frame is not None else pd.DataFrame()
        except Exception as exc:
            last = exc
            message = str(exc)
            limited = any(word in message for word in ("每分钟", "限制", "最多访问", "超时", "timeout", "频繁"))
            if not limited and attempt >= 2:
                break
            time.sleep(min(60, 5 * (attempt + 1)))
            print(f"retry {name} attempt {attempt + 1}: {type(exc).__name__}", flush=True)
    raise RuntimeError(f"{name} failed") from last


def _open_dates(pro, start: str, end: str) -> list[str]:
    calendar = _call(
        pro, "trade_cal",
        lambda: pro.trade_cal(exchange="SSE", start_date=start, end_date=end, is_open="1"),
    )
    return sorted(calendar["cal_date"].astype(str).tolist())


def _cache_daily(pro, dates: list[str], cache: Path, kind: str) -> None:
    folder = cache / kind
    folder.mkdir(parents=True, exist_ok=True)
    for index, day in enumerate(dates, start=1):
        path = folder / f"{day}.parquet"
        if path.exists() and path.stat().st_size > 0:
            continue
        if kind == "daily":
            frame = _call(pro, f"daily {day}", lambda day=day: pro.daily(trade_date=day))
        else:
            frame = _call(
                pro, f"basic {day}",
                lambda day=day: pro.daily_basic(
                    trade_date=day,
                    fields="ts_code,trade_date,pb,pe,pe_ttm,circ_mv,turnover_rate_f",
                ),
            )
        if frame.empty:
            pd.DataFrame().to_parquet(path)
        else:
            frame.to_parquet(path, index=False)
        if index % 20 == 0 or index == len(dates):
            print(f"{kind} {index}/{len(dates)} {day}", flush=True)
        time.sleep(0.05)


def _read_cached(folder: Path) -> pd.DataFrame:
    files = sorted(folder.glob("*.parquet"))
    frames = [pd.read_parquet(path) for path in files if path.stat().st_size > 0]
    frames = [frame for frame in frames if not frame.empty]
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def _index_weights(pro, index_code: str, start: str, end: str) -> pd.DataFrame:
    frames = []
    for year in range(int(start[:4]), int(end[:4]) + 1):
        for half, (month_start, month_end) in enumerate((("0101", "0630"), ("0701", "1231")), start=1):
            chunk_start = f"{year}{month_start}"
            chunk_end = f"{year}{month_end}"
            frame = _call(
                pro, f"weight {index_code} {year}H{half}",
                lambda chunk_start=chunk_start, chunk_end=chunk_end: pro.index_weight(
                    index_code=index_code, start_date=chunk_start, end_date=chunk_end,
                ),
            )
            if not frame.empty:
                frames.append(frame)
            time.sleep(0.05)
    if not frames:
        return pd.DataFrame()
    weights = pd.concat(frames, ignore_index=True)
    weights["snapshot_date"] = pd.to_datetime(weights["trade_date"])
    weights["stock_code"] = weights["con_code"].map(_normalize_symbol)
    weights["weight"] = pd.to_numeric(weights["weight"], errors="coerce")
    return (
        weights.dropna(subset=["snapshot_date", "stock_code"])
        .drop_duplicates(["snapshot_date", "stock_code"], keep="last")
        [["snapshot_date", "stock_code", "weight"]]
    )


def _industry(pro) -> pd.DataFrame:
    classified = _call(pro, "index_classify", lambda: pro.index_classify(level="L2", src="SW2021"))
    rows = []
    for record in classified.itertuples(index=False):
        members = _call(
            pro, f"member {record.index_code}",
            lambda code=record.index_code: pro.index_member(index_code=code),
        )
        if members.empty:
            continue
        members = members.copy()
        members["industry_l2"] = record.industry_name
        rows.append(members)
        time.sleep(0.02)
    if not rows:
        return pd.DataFrame()
    membership = pd.concat(rows, ignore_index=True)
    membership["stock_code"] = membership["con_code"].map(_normalize_symbol)
    membership["trade_date"] = pd.to_datetime(membership["in_date"], errors="coerce")
    membership = membership.dropna(subset=["stock_code", "trade_date", "industry_l2"])
    return (
        membership.sort_values(["stock_code", "trade_date"])
        .drop_duplicates(["stock_code", "trade_date"], keep="last")
        [["stock_code", "trade_date", "industry_l2"]]
    )


def _statement(pro, api: str, fields: str, periods: list[str]) -> pd.DataFrame:
    frames = []
    for period in periods:
        frame = _call(pro, f"{api} {period}", lambda period=period: getattr(pro, api)(period=period, fields=fields))
        if not frame.empty:
            frames.append(frame)
        print(f"{api} {period} rows={0 if frame is None else len(frame)}", flush=True)
        time.sleep(0.05)
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    if "report_type" in out.columns:
        consolidated = out["report_type"].astype(str).eq("1")
        if consolidated.any():
            out = out.loc[consolidated].copy()
    return out


def _assemble(cache: Path, root: Path, daily: pd.DataFrame, basic: pd.DataFrame, fina: pd.DataFrame, income: pd.DataFrame, balance: pd.DataFrame, csi300: pd.DataFrame, csi1000: pd.DataFrame, industry: pd.DataFrame, names: pd.DataFrame) -> dict[str, object]:
    data = root / "data"
    for relative in (
        "stocks", "tushare/daily_basic", "tushare/fina_indicator", "tushare/index_weight",
        "tushare/stock_basic", "industry_pit", "research",
    ):
        (data / relative).mkdir(parents=True, exist_ok=True)
    prices = daily.copy()
    prices["stock_code"] = prices["ts_code"].map(_normalize_symbol)
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    prices = prices.rename(columns={"vol": "volume"})
    volume = pd.to_numeric(prices["volume"], errors="coerce")
    amount = pd.to_numeric(prices["amount"], errors="coerce")
    prices["vwap"] = amount / volume.replace(0, np.nan)
    prices["pct_change"] = pd.to_numeric(prices["pct_chg"], errors="coerce")
    prices = prices.dropna(subset=["stock_code", "trade_date", "close"])
    prices = prices.drop_duplicates(["stock_code", "trade_date"], keep="last")
    prices[["stock_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "vwap", "pct_change"]].to_parquet(
        data / "stocks" / "stock_daily_full.parquet", index=False,
    )
    basics = basic.copy()
    basics["stock_code"] = basics["ts_code"].map(_normalize_symbol)
    basics["trade_date"] = pd.to_datetime(basics["trade_date"])
    basics = basics.drop_duplicates(["stock_code", "trade_date"], keep="last")
    basics[["stock_code", "trade_date", "pb", "pe", "pe_ttm", "circ_mv", "turnover_rate_f"]].to_parquet(
        data / "tushare" / "daily_basic" / "all_daily_basic.parquet", index=False,
    )
    csi300.to_parquet(data / "tushare" / "index_weight" / "csi300_pit.parquet", index=False)
    csi1000.to_parquet(data / "tushare" / "index_weight" / "csi1000_pit.parquet", index=False)
    industry.to_parquet(data / "industry_pit" / "sw2021_membership_daily.parquet", index=False)
    names = names.copy()
    names["stock_code"] = names["ts_code"].map(_normalize_symbol)
    names[["stock_code", "name", "list_date"]].drop_duplicates("stock_code").to_parquet(
        data / "tushare" / "stock_basic" / "static.parquet", index=False,
    )

    def dated(frame: pd.DataFrame) -> pd.DataFrame:
        out = frame.copy()
        out["stock_code"] = out["ts_code"].map(_normalize_symbol)
        out["pub_date"] = pd.to_datetime(out["ann_date"], errors="coerce")
        out["stat_date"] = pd.to_datetime(out["end_date"], errors="coerce")
        return out.dropna(subset=["stock_code", "pub_date", "stat_date"])

    fina_dated = dated(fina)
    for column in ("roe_waa", "roa", "netprofit_yoy", "ocf_to_profit", "grossprofit_margin"):
        if column in fina_dated.columns:
            fina_dated[column] = pd.to_numeric(fina_dated[column], errors="coerce")
    # Tushare stores this cashflow ratio in percentage points. The strategy
    # contract compares it as a dimensionless multiple (2.0 means twice).
    ocf = fina_dated.get("ocf_to_profit")
    if ocf is not None and pd.to_numeric(ocf, errors="coerce").abs().median(skipna=True) > 5:
        fina_dated["ocf_to_profit"] = pd.to_numeric(fina_dated["ocf_to_profit"], errors="coerce") / 100.0
    fina_dated = (
        fina_dated.sort_values(["stock_code", "stat_date", "pub_date"])
        .drop_duplicates(["stock_code", "stat_date"], keep="last")
    )
    for code, group in fina_dated.groupby("stock_code"):
        group[["stock_code", "pub_date", "stat_date", "roe_waa", "roa", "netprofit_yoy", "ocf_to_profit"]].to_parquet(
            data / "tushare" / "fina_indicator" / f"{str(code).replace('.', '_')}.parquet", index=False,
        )
    income_dated = dated(income)
    balance_dated = dated(balance)
    income_dated["revenue_cny"] = pd.to_numeric(income_dated["revenue"], errors="coerce")
    balance_dated["total_assets_cny"] = pd.to_numeric(balance_dated["total_assets"], errors="coerce")
    income_key = income_dated.sort_values("pub_date").drop_duplicates(["stock_code", "stat_date"], keep="last")
    balance_key = balance_dated.sort_values("pub_date").drop_duplicates(["stock_code", "stat_date"], keep="last")
    assets = income_key[["stock_code", "stat_date", "pub_date", "revenue_cny"]].merge(
        balance_key[["stock_code", "stat_date", "pub_date", "total_assets_cny"]],
        on=["stock_code", "stat_date"],
        how="inner",
        suffixes=("_income", "_balance"),
    )
    assets["pub_date"] = assets[["pub_date_income", "pub_date_balance"]].max(axis=1)
    assets = assets.drop(columns=["pub_date_income", "pub_date_balance"])
    margin = (
        fina_dated.sort_values("pub_date")
        .drop_duplicates(["stock_code", "stat_date"], keep="last")
        [["stock_code", "stat_date", "pub_date", "grossprofit_margin", "roa"]]
        .rename(columns={"grossprofit_margin": "gross_margin_pct", "roa": "roa_pct", "pub_date": "pub_date_margin"})
    )
    research = assets.merge(margin, on=["stock_code", "stat_date"], how="left")
    research["pub_date"] = research[["pub_date", "pub_date_margin"]].max(axis=1)
    research = research.drop(columns=["pub_date_margin"])
    research["operating_cashflow_cny"] = np.nan
    research["non_current_liabilities_cny"] = np.nan
    research = research.dropna(subset=["revenue_cny", "total_assets_cny"])
    research[[
        "stock_code", "stat_date", "pub_date", "roa_pct", "operating_cashflow_cny", "total_assets_cny",
        "non_current_liabilities_cny", "gross_margin_pct", "revenue_cny",
    ]].to_parquet(data / "research" / "rfscore7_financials.parquet", index=False)
    return {
        "source": "tushare_pro",
        "tushare": True,
        "price_rows": int(len(prices)),
        "symbols": int(prices["stock_code"].nunique()),
        "price_start": str(prices["trade_date"].min().date()),
        "price_end": str(prices["trade_date"].max().date()),
        "basic_rows": int(len(basics)),
        "fina_rows": int(len(fina_dated)),
        "fina_symbols": int(fina_dated["stock_code"].nunique()),
        "gross_profit_rows": int(len(research)),
        "csi300_snapshots": int(csi300["snapshot_date"].nunique()) if not csi300.empty else 0,
        "csi1000_snapshots": int(csi1000["snapshot_date"].nunique()) if not csi1000.empty else 0,
        "industry_rows": int(len(industry)),
        "cache": str(cache),
    }


def _book(signals: pd.DataFrame, prices: pd.DataFrame, hold_days: int) -> dict[str, object]:
    if signals.empty:
        return {"periods": 0, "total_net_return": None, "annualized_net_return": None}
    calendar = list(pd.to_datetime(pd.Series(prices["trade_date"].unique())).sort_values())
    position = {date: index for index, date in enumerate(calendar)}
    lookup = prices.assign(trade_date=pd.to_datetime(prices["trade_date"])).set_index(["stock_code", "trade_date"])["vwap"]
    period_returns = []
    span_start = None
    span_end = None
    for signal_date, group in signals.groupby("signal_date"):
        index = position.get(pd.Timestamp(signal_date))
        if index is None or index + hold_days >= len(calendar):
            continue
        entry_date = calendar[index + 1]
        exit_date = calendar[index + hold_days]
        names = []
        for code in group["stock_code"]:
            try:
                entry = float(lookup.loc[(code, entry_date)])
                exit_price = float(lookup.loc[(code, exit_date)])
            except KeyError:
                continue
            if entry > 0 and np.isfinite(entry) and np.isfinite(exit_price):
                names.append(exit_price / entry - 1.0 - 0.003)
        if not names:
            continue
        period_returns.append(float(np.mean(names)))
        span_start = entry_date if span_start is None else span_start
        span_end = exit_date
    if not period_returns:
        return {"periods": 0, "total_net_return": None, "annualized_net_return": None}
    wealth = np.cumprod(1.0 + np.asarray(period_returns))
    total = float(wealth[-1] - 1.0)
    years = max((pd.Timestamp(span_end) - pd.Timestamp(span_start)).days, 1) / 365.25
    annualized = float((wealth[-1] ** (1.0 / years)) - 1.0) if wealth[-1] > 0 else None
    drawdown = float((wealth / np.maximum.accumulate(wealth) - 1.0).min())
    return {
        "periods": len(period_returns),
        "total_net_return": total,
        "annualized_net_return": annualized,
        "max_drawdown": drawdown,
        "win_rate": float(np.mean(np.asarray(period_returns) > 0)),
        "first_entry": str(pd.Timestamp(span_start).date()),
        "last_exit": str(pd.Timestamp(span_end).date()),
    }


def run(root: Path, start: str, end: str) -> dict[str, object]:
    provider = LocalTushareProvider(root)
    prices = provider.read("stock_daily", DataRequest.build(start="2023-01-01", end=end))
    results = {}
    for strategy_id, (builder, hold_days) in BUILDERS.items():
        print(f"build {strategy_id}", flush=True)
        try:
            signals, _daily = builder(root, start, end, data_provider=provider)
        except Exception as exc:
            results[strategy_id] = {"error": f"{type(exc).__name__}: {exc}"}
            print(results[strategy_id], flush=True)
            continue
        summary = {
            "signals": int(len(signals)),
            "signal_dates": int(signals["signal_date"].nunique()) if not signals.empty else 0,
            "names": int(signals["stock_code"].nunique()) if not signals.empty else 0,
        }
        summary.update(_book(signals, prices, hold_days))
        results[strategy_id] = summary
        print(strategy_id, summary, flush=True)
    return results


def _release_coverage(root: Path) -> dict[str, object]:
    """Row counts from an already assembled release. Does not call Tushare."""
    import pyarrow.parquet as pq

    data = root / "data"
    prices_path = data / "stocks" / "stock_daily_full.parquet"
    if not prices_path.exists():
        return {"source": "tushare_pro", "resumed": True, "release_missing": True}
    prices = pd.read_parquet(prices_path, columns=["stock_code", "trade_date"])
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    basic_path = data / "tushare" / "daily_basic" / "all_daily_basic.parquet"
    fina_dir = data / "tushare" / "fina_indicator"
    research_path = data / "research" / "rfscore7_financials.parquet"
    industry_path = data / "industry_pit" / "sw2021_membership_daily.parquet"
    csi300_path = data / "tushare" / "index_weight" / "csi300_pit.parquet"
    csi1000_path = data / "tushare" / "index_weight" / "csi1000_pit.parquet"

    def rows(path: Path) -> int:
        return int(pq.ParquetFile(path).metadata.num_rows) if path.exists() else 0

    def snapshots(path: Path) -> int:
        if not path.exists():
            return 0
        frame = pd.read_parquet(path, columns=["snapshot_date"])
        return int(frame["snapshot_date"].nunique())

    fina_rows = 0
    fina_symbols = 0
    if fina_dir.exists():
        for path in fina_dir.glob("*.parquet"):
            fina_rows += int(pq.ParquetFile(path).metadata.num_rows)
            fina_symbols += 1
    return {
        "source": "tushare_pro",
        "tushare": True,
        "resumed": True,
        "price_rows": int(len(prices)),
        "symbols": int(prices["stock_code"].nunique()),
        "price_start": str(prices["trade_date"].min().date()),
        "price_end": str(prices["trade_date"].max().date()),
        "basic_rows": rows(basic_path),
        "fina_rows": fina_rows,
        "fina_symbols": fina_symbols,
        "gross_profit_rows": rows(research_path),
        "csi300_snapshots": snapshots(csi300_path),
        "csi1000_snapshots": snapshots(csi1000_path),
        "industry_rows": rows(industry_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="/tmp/tushare-jq-release")
    parser.add_argument("--cache", default="/tmp/tushare-jq-cache")
    parser.add_argument("--history-start", default="20230103")
    parser.add_argument("--history-end", default="20261209")
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default="2026-12-09")
    parser.add_argument("--skip-download", action="store_true")
    args = parser.parse_args()
    root = Path(args.root)
    cache = Path(args.cache)
    if args.skip_download:
        coverage = _release_coverage(root)
    else:
        token = os.environ.get("TUSHARE_TOKEN", "").strip()
        if not token:
            raise SystemExit("TUSHARE_TOKEN is not set")
        import tushare as ts
        pro = ts.pro_api(token)
        dates = _open_dates(pro, args.history_start, args.history_end)
        print(f"open dates {len(dates)} {dates[0]}..{dates[-1]}", flush=True)
        _cache_daily(pro, dates, cache, "daily")
        _cache_daily(pro, dates, cache, "basic")
        print("assembling prices", flush=True)
        daily = _read_cached(cache / "daily")
        basic = _read_cached(cache / "basic")
        periods = [date.strftime("%Y%m%d") for date in pd.date_range("2019-03-31", "2026-09-30", freq="QE")]
        fina = _statement(
            pro, "fina_indicator_vip",
            "ts_code,ann_date,end_date,roe_waa,roa,netprofit_yoy,ocf_to_profit,grossprofit_margin,report_type",
            periods,
        )
        income = _statement(pro, "income_vip", "ts_code,ann_date,end_date,revenue,report_type", periods)
        balance = _statement(pro, "balancesheet_vip", "ts_code,ann_date,end_date,total_assets,report_type", periods)
        csi300 = _index_weights(pro, "000300.SH", "20221101", args.history_end)
        csi1000 = _index_weights(pro, "000852.SH", "20221101", args.history_end)
        print("industry membership", flush=True)
        industry = _industry(pro)
        names = pd.concat([
            _call(pro, "basic L", lambda: pro.stock_basic(exchange="", list_status="L", fields="ts_code,name,list_date")),
            _call(pro, "basic D", lambda: pro.stock_basic(exchange="", list_status="D", fields="ts_code,name,list_date")),
            _call(pro, "basic P", lambda: pro.stock_basic(exchange="", list_status="P", fields="ts_code,name,list_date")),
        ], ignore_index=True)
        coverage = _assemble(cache, root, daily, basic, fina, income, balance, csi300, csi1000, industry, names)
        print(json.dumps(coverage, ensure_ascii=False), flush=True)
    results = run(root, args.start, args.end)
    payload = {
        "coverage": coverage,
        "window": {"start": args.start, "end": args.end},
        "cost": "15bp each side, next vwap, hold for the strategy horizon",
        "strategies": results,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    Path("/tmp/tushare-jq-results.json").write_text(text, encoding="utf-8")
    print(text, flush=True)


if __name__ == "__main__":
    main()
