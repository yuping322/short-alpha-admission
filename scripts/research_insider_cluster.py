"""Clustered secondary-market insider buys, lagged two sessions before the next open.

Eastmoney ``RPT_EXECUTIVE_HOLD_DETAILS`` exposes the transaction date, average
price, and reason, but not a separate announcement timestamp. The backtest
therefore treats the transaction date as known only after two further trading
sessions and buys the next open. Valuation is the latest ``PB_MRQ`` on or
before that disclosure session and must be below 2.5. This is not the SAA lot
engine, so the admission gate stays closed.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from short_alpha_admission_extensions.research.event_formulas import insider_clusters
from short_alpha_admission_extensions.research.pure_alpha_gate import (
    GateSeries,
    evaluate_gate,
    yearly_positive_share,
)

KEEP = ("董事", "监事", "总经理", "总裁", "财务总监", "董秘", "董事会秘书", "高管", "股东", "实控", "实际控制")
COLUMNS = "SECURITY_CODE,CHANGE_DATE,PERSON_NAME,CHANGE_SHARES,AVERAGE_PRICE,CHANGE_AMOUNT,CHANGE_REASON,POSITION_NAME"


def _get(url: str) -> dict:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://data.eastmoney.com/"})
    last: Exception | None = None
    for attempt in range(4):
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(1.2 * (attempt + 1))
    raise RuntimeError(url) from last


def fetch_events(start: str) -> pd.DataFrame:
    filt = quote(f"(CHANGE_SHARES>0)(CHANGE_REASON=\"二级市场买卖\")(CHANGE_DATE>='{start}')", safe="()")
    base = "https://datacenter-web.eastmoney.com/api/data/v1/get"
    first = _get(
        f"{base}?reportName=RPT_EXECUTIVE_HOLD_DETAILS&columns={COLUMNS}&pageSize=500&pageNumber=1"
        f"&sortColumns=CHANGE_DATE&sortTypes=1&filter={filt}"
    )
    pages = int(first["result"]["pages"])
    rows = list(first["result"]["data"])
    for page in range(2, pages + 1):
        payload = _get(
            f"{base}?reportName=RPT_EXECUTIVE_HOLD_DETAILS&columns={COLUMNS}&pageSize=500&pageNumber={page}"
            f"&sortColumns=CHANGE_DATE&sortTypes=1&filter={filt}"
        )
        rows.extend(payload["result"]["data"])
        if page % 10 == 0:
            print(f"events page {page}/{pages}", flush=True)
    frame = pd.DataFrame(rows)
    frame["trade_date"] = pd.to_datetime(frame["CHANGE_DATE"])
    frame["amount"] = pd.to_numeric(frame["CHANGE_AMOUNT"], errors="coerce")
    frame["stock_code"] = frame["SECURITY_CODE"].astype(str).str.zfill(6)
    frame["person"] = frame["PERSON_NAME"].astype(str)
    frame["position"] = frame["POSITION_NAME"].fillna("").astype(str)
    frame = frame.loc[frame["position"].map(lambda text: any(token in text for token in KEEP))]
    frame = frame.loc[frame["stock_code"].str.match(r"^(0|3|6)\d{5}$")]
    return frame[["stock_code", "trade_date", "person", "amount", "position"]]


def fetch_pb(code: str, day: pd.Timestamp) -> float:
    filt = quote(f"(SECURITY_CODE=\"{code}\")(TRADE_DATE<='{day.date()}')", safe="()")
    payload = _get(
        "https://datacenter-web.eastmoney.com/api/data/v1/get?reportName=RPT_VALUEANALYSIS_DET"
        "&columns=TRADE_DATE,PB_MRQ&pageSize=1&pageNumber=1&sortColumns=TRADE_DATE&sortTypes=-1"
        f"&filter={filt}"
    )
    data = payload.get("result", {}).get("data") or []
    if not data:
        return np.nan
    observed = pd.Timestamp(data[0]["TRADE_DATE"])
    if observed < day - pd.Timedelta(days=10):
        return np.nan
    return float(data[0]["PB_MRQ"])


def fetch_bars(code: str, start: str, end: str) -> pd.DataFrame:
    prefix = "sh" if code.startswith("6") else "sz"
    cursor, last = pd.Timestamp(start), pd.Timestamp(end)
    rows: list[list[str]] = []
    while cursor <= last:
        hi = min(last, cursor + pd.Timedelta(days=640))
        payload = _get(
            "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
            f"?param={prefix}{code},day,{cursor.date()},{hi.date()},800,qfq"
        )
        node = payload.get("data", {}).get(f"{prefix}{code}", {})
        batch = node.get("qfqday") or []
        if not batch:
            cursor = hi + pd.Timedelta(days=1)
            continue
        rows.extend(record[:6] for record in batch if len(record) >= 6)
        nxt = pd.Timestamp(batch[-1][0]) + pd.Timedelta(days=1)
        cursor = nxt if nxt > cursor else hi + pd.Timedelta(days=1)
    frame = pd.DataFrame(rows, columns=["trade_date", "open", "close", "high", "low", "volume"])
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    for column in ("open", "close"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    return frame.dropna(subset=["open", "close"]).drop_duplicates("trade_date").sort_values("trade_date")


def _limit(code: str) -> float:
    return 0.20 if code.startswith(("300", "301", "688")) else 0.10


def build_trades(clusters: pd.DataFrame, prices: dict[str, pd.DataFrame], hold_days: int) -> pd.DataFrame:
    rows = []
    for record in clusters.itertuples(index=False):
        bars = prices.get(record.stock_code)
        if bars is None or bars.empty:
            continue
        days = pd.DatetimeIndex(bars["trade_date"])
        origin = int(np.searchsorted(days, record.trade_date, side="left"))
        disclosure = origin + 2
        entry = disclosure + 1
        if entry >= len(days) or disclosure - 60 < 0:
            continue
        close = bars["close"].to_numpy()
        opened = bars["open"].to_numpy()
        rally = close[disclosure] / close[disclosure - 60] - 1
        gap = opened[entry] / close[disclosure] - 1
        if rally >= 0.15 or gap > 0.06:
            continue
        exit_at = entry + hold_days
        deferred = 0
        while exit_at < len(days) and opened[exit_at] / close[exit_at - 1] - 1 <= -_limit(record.stock_code) + 0.005 and deferred < 5:
            exit_at += 1
            deferred += 1
        if exit_at >= len(days):
            continue
        rows.append({
            "stock_code": record.stock_code,
            "signal_date": days[disclosure],
            "entry_date": days[entry],
            "exit_date": days[exit_at],
            "people": record.people,
            "amount": record.amount,
            "rally": rally,
            "gap": gap,
        })
    return pd.DataFrame(rows)


def attach_pb(trades: pd.DataFrame, cache: Path) -> pd.DataFrame:
    cache.parent.mkdir(parents=True, exist_ok=True)
    trades = trades.copy()
    trades["signal_date"] = pd.to_datetime(trades["signal_date"])
    known = pd.read_parquet(cache) if cache.exists() else pd.DataFrame(columns=["stock_code", "signal_date", "pb"])
    known["signal_date"] = pd.to_datetime(known["signal_date"])
    merged = trades.merge(known, on=["stock_code", "signal_date"], how="left")
    missing = merged.loc[merged["pb"].isna(), ["stock_code", "signal_date"]].drop_duplicates()

    def one(record: tuple[str, pd.Timestamp]) -> dict:
        code, day = record
        return {"stock_code": code, "signal_date": day, "pb": fetch_pb(code, day)}

    fresh = []
    if len(missing):
        with ThreadPoolExecutor(max_workers=8) as pool:
            fresh = list(pool.map(one, missing.itertuples(index=False, name=None)))
    if fresh:
        known = pd.concat([known, pd.DataFrame(fresh)], ignore_index=True)
        known["signal_date"] = pd.to_datetime(known["signal_date"])
        known = known.drop_duplicates(["stock_code", "signal_date"], keep="last")
        known.to_parquet(cache, index=False)
        merged = trades.merge(known, on=["stock_code", "signal_date"], how="left")
    return merged.loc[merged["pb"].lt(2.5)].copy()


def portfolio(trades: pd.DataFrame, prices: dict[str, pd.DataFrame], calendar: pd.DatetimeIndex, cost_bps: int) -> pd.DataFrame:
    rate = cost_bps / 10_000
    pieces = []
    for i, record in enumerate(trades.itertuples(index=False)):
        bars = prices[record.stock_code].set_index("trade_date").sort_index().loc[record.entry_date:record.exit_date]
        if len(bars) < 2:
            continue
        ret = bars["close"].pct_change()
        ret.iloc[0] = bars["close"].iloc[0] / bars["open"].iloc[0] - 1 - rate
        ret.iloc[-1] = bars["open"].iloc[-1] / bars["close"].iloc[-2] - 1 - rate
        pieces.append(pd.DataFrame({"trade_date": bars.index, "trade_id": i, "ret": ret.to_numpy()}))
    if not pieces:
        return pd.DataFrame(columns=["trade_date", "net_return", "gross_turnover"])
    panel = pd.concat(pieces, ignore_index=True).dropna()
    daily = []
    for day, group in panel.groupby("trade_date"):
        weight = 1.0 / max(group["trade_id"].nunique(), 20)
        daily.append((day, float((group["ret"] * weight).sum()), weight * group["trade_id"].nunique()))
    out = pd.DataFrame(daily, columns=["trade_date", "net_return", "invested"]).set_index("trade_date").reindex(calendar)
    out.index.name = "trade_date"
    out["net_return"] = out["net_return"].fillna(0.0)
    out["invested"] = out["invested"].fillna(0.0)
    out["gross_turnover"] = out["invested"].diff().abs().fillna(out["invested"])
    return out.reset_index()


def _stats(returns: pd.Series) -> dict[str, float]:
    nav = (1 + returns).cumprod()
    risk = float(returns.std())
    return {
        "total": float(nav.iloc[-1] - 1),
        "cagr": float(nav.iloc[-1] ** (252 / len(returns)) - 1),
        "sharpe": float(returns.mean() / risk * np.sqrt(252)) if risk else np.nan,
        "max_drawdown": float((nav / nav.cummax() - 1).min()),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("var/insider"))
    parser.add_argument("--docs", type=Path, default=Path("docs/archive/research/INSIDER_CLUSTER_VALUE.md"))
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-08")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    events_path = args.output / "events.parquet"
    events = pd.read_parquet(events_path) if events_path.exists() else fetch_events("2018-01-01")
    if not events_path.exists():
        events.to_parquet(events_path, index=False)
    events["trade_date"] = pd.to_datetime(events["trade_date"])
    clusters = insider_clusters(events.loc[events["trade_date"].ge(args.start)])
    print(f"clusters {len(clusters)}", flush=True)
    def load_price(code: str) -> tuple[str, pd.DataFrame]:
        path = args.output / "prices" / f"{code}.parquet"
        if path.exists():
            return code, pd.read_parquet(path)
        frame = fetch_bars(code, "2018-01-01", args.end)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, index=False)
        return code, frame

    codes = sorted(clusters["stock_code"].unique())
    prices = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for done, (code, frame) in enumerate(pool.map(load_price, codes), start=1):
            prices[code] = frame
            if done % 25 == 0:
                print(f"prices {done}/{len(codes)}", flush=True)
    dates = pd.DatetimeIndex(sorted({day for frame in prices.values() for day in frame["trade_date"]}))
    calendar = dates[(dates >= args.start) & (dates <= pd.Timestamp(args.end))]
    lines = ["# 低位集中增持", "", "交易日按自然工作日近似，涨跌停卖出最多顺延 5 个交易日。PB 取披露日前最近一条且不超过 10 个自然日。", ""]
    for hold in (15, 20):
        screened = build_trades(clusters, prices, hold)
        screened = attach_pb(screened, args.output / "pb.parquet")
        print(f"hold {hold} trades {len(screened)}", flush=True)
        lines.append(f"## 持有 {hold} 日，成交 {len(screened)} 笔")
        lines.append("")
        for cost in (20, 25):
            book = portfolio(screened, prices, calendar, cost)
            book.to_csv(args.output / f"insider_h{hold}_{cost}bp.csv", index=False)
            stats = _stats(book["net_return"])
            share, years = yearly_positive_share(book.set_index("trade_date")["net_return"])
            verdict = evaluate_gate(GateSeries(
                strategy_id="event_insider_cluster_value_v1",
                asset_class="stock",
                style="sniper",
                accounting="next_open_all_in_bps",
                cost_bps=cost,
                stress_cost_bps=cost,
                net_return=book.set_index("trade_date")["net_return"],
                stress_return=book.set_index("trade_date")["net_return"],
                gross_turnover=book.set_index("trade_date")["gross_turnover"],
            ))
            yearly = "，".join(f"{year} {value * 100:.1f}%" for year, value in years.items())
            lines.append(
                f"- {cost}bp：总收益 {stats['total'] * 100:.2f}%，年化 {stats['cagr'] * 100:.2f}%，"
                f"夏普 {stats['sharpe']:.2f}，回撤 {stats['max_drawdown'] * 100:.2f}%，"
                f"盈利年份占比 {share:.0%}，准入 {verdict['verdict']}。{yearly}"
            )
        lines.append("")
    lines.append("未过 Gate 1：没有接到 `replay_event_snipers.py` 的整手、印花税和 PIT ST 引擎，因此不注册。")
    lines.append("")
    lines.append("15 日版本平均只投入约 1.5% 资金。稀疏权重是 `1/max(n, 20)`，集群还要再过 60 日涨幅和 PB 过滤。")
    args.docs.parent.mkdir(parents=True, exist_ok=True)
    args.docs.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(args.docs.read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
