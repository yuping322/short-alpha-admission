"""Audit research orders against realized 15-minute A-share auction-adjacent bars."""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HOSTS = ("push2his.eastmoney.com", "33.push2his.eastmoney.com")
FIELDS = ["bar_end", "open", "close", "high", "low", "volume_lots", "amount_cny"]
PARTICIPATION = .02


def load_bars(code: str, start: str, end: str, cache: Path) -> pd.DataFrame:
    symbol, exchange = code.split(".")
    market = {"SH": "1", "SZ": "0"}[exchange]
    path = cache / f"{code}_{start}_{end}.json"
    if not path.is_file():
        import requests
        lines = []
        for host in HOSTS:
            try:
                response = requests.get(
                    f"https://{host}/api/qt/stock/kline/get",
                    params={
                        "secid": f"{market}.{symbol}", "klt": "15", "fqt": "0", "beg": start, "end": end,
                        "lmt": "1100", "fields1": "f1,f2,f3,f4,f5,f6",
                        "fields2": "f51,f52,f53,f54,f55,f56,f57",
                    },
                    headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"},
                    timeout=8,
                )
                response.raise_for_status()
                lines = (response.json().get("data") or {}).get("klines", [])
                if lines:
                    path.write_text(json.dumps(lines))
                    break
            except (requests.RequestException, ValueError):
                continue
    else:
        lines = json.loads(path.read_text())
    bars = pd.DataFrame([row.split(",") for row in lines], columns=FIELDS)
    bars["bar_end"] = pd.to_datetime(bars.bar_end)
    bars["trade_date"] = bars.bar_end.dt.strftime("%Y%m%d")
    for field in FIELDS[1:]:
        bars[field] = pd.to_numeric(bars[field], errors="raise")
    return bars.sort_values("bar_end")


def audit_order(
    notional: float, side: int, benchmark: pd.Series, bars: pd.DataFrame, fill: str,
) -> dict:
    if fill not in {"next_open", "next_close"}:
        raise ValueError(f"Unsupported model: {fill}")
    stage = "09:45" if fill == "next_open" else "15:00"
    if bars.bar_end.duplicated().any() or len(bars) != 16 or bars.bar_end.dt.strftime("%H:%M").nunique() != 16:
        return {"audit_status": "incomplete_bars"}
    if not (
        np.isclose(bars.open.iloc[0], benchmark.open, atol=.001, rtol=0)
        and np.isclose(bars.close.iloc[-1], benchmark.close, atol=.001, rtol=0)
        and np.isclose(bars.volume_lots.sum(), benchmark.vol, rtol=.05, atol=0)
        and np.isclose(bars.amount_cny.sum(), 1000 * benchmark["amount"], rtol=.05, atol=0)
    ):
        return {"audit_status": "daily_quote_mismatch"}
    selected = bars.loc[bars.bar_end.dt.strftime("%H:%M").eq(stage)]
    if selected.empty or selected.volume_lots.iloc[0] <= 0:
        return {"audit_status": "no_window_volume"}
    bar = selected.iloc[0]
    volume_shares = 100 * bar.volume_lots
    vwap = bar.amount_cny / volume_shares
    if not bar.low - .001 <= vwap <= bar.high + .001:
        return {"audit_status": "invalid_vwap"}
    ref = benchmark.open if fill == "next_open" else benchmark.close
    fillable_notional = min(notional, PARTICIPATION * volume_shares * ref)
    return {
        "audit_status": "validated",
        "reference_price": ref,
        "bar_vwap": vwap,
        "order_participation": notional / (volume_shares * ref),
        "fillable_notional": fillable_notional,
        "vwap_slippage_bp": side * (vwap / ref - 1) * 10_000,
        "adverse_bar_slippage_bp": side * ((bar.high if side > 0 else bar.low) / ref - 1) * 10_000,
    }


def run(trades_path: Path, root: Path, out: Path, dates: list[str], fill: str) -> None:
    trades = pd.read_parquet(trades_path)
    trades = trades.loc[trades.trade_date.isin(dates) & (trades.bought + trades.sold).gt(0)].copy()
    if trades.empty:
        raise ValueError("No filled research trades fall on the requested days")
    if (trades.bought.gt(0) & trades.sold.gt(0)).any():
        raise ValueError("Expected netted trade directions")
    out.mkdir(parents=True, exist_ok=True)
    cache = out / "minute_cache"
    cache.mkdir(exist_ok=True)
    symbols = trades.execution_ts_code.unique().tolist()
    with ThreadPoolExecutor(max_workers=4) as pool:
        pieces = list(pool.map(lambda symbol: load_bars(symbol, min(dates), max(dates), cache), symbols))
    minutes = {symbol: bars for symbol, bars in zip(symbols, pieces)}
    audit = []
    for date, group in trades.groupby("trade_date", sort=True):
        official = pd.read_parquet(root / "daily" / f"{date}.parquet").set_index("ts_code", verify_integrity=True)
        for order in group.itertuples():
            code, notional = order.execution_ts_code, order.bought + order.sold
            side = 1 if order.bought > 0 else -1
            if code in official.index:
                bars = minutes[code].loc[minutes[code].trade_date.eq(date)]
                result = audit_order(notional, side, official.loc[code], bars, fill)
            else:
                result = {"audit_status": "missing_daily_quote"}
            audit.append(dict(trade_date=date, stock_code=code, order_notional=notional, side=side, **result))
    audit = pd.DataFrame(audit)
    audit.to_csv(out / f"{fill}_capacity_detail.csv", index=False)
    rows = []
    for date, group in audit.groupby("trade_date", sort=True):
        validated = group.loc[group.audit_status.eq("validated")]
        valid_notional = validated.order_notional.sum()
        filled = validated.get("fillable_notional", pd.Series(dtype=float))
        gross = group.order_notional.sum()
        has_fill = filled.sum() > 0
        rows.append({
            "trade_date": date,
            "orders": len(group),
            "validated_orders": len(validated),
            "order_notional": gross,
            "validated_share": valid_notional / gross,
            "capacity_share": filled.sum() / gross,
            "fill_weighted_vwap_slippage_bp": (
                np.average(validated.vwap_slippage_bp, weights=filled) if has_fill else np.nan
            ),
            "fill_weighted_adverse_bar_bp": (
                np.average(validated.adverse_bar_slippage_bp, weights=filled) if has_fill else np.nan
            ),
        })
    pd.DataFrame(rows).to_csv(out / f"{fill}_capacity_summary.csv", index=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trades", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--dates", nargs="+", required=True)
    parser.add_argument("--entry-model", choices=("next_open", "next_close"), required=True)
    args = parser.parse_args()
    run(args.trades, args.data, args.output, args.dates, args.entry_model)
