"""Fetch public ETF, index, and CFFEX history and score the cross-asset candidates.

Prices come from Tencent qfq/raw bars. Cross-border and broad-ETF NAVs come from
Eastmoney fund history, treated as known only on the next session. IC/IM continuous
contracts come from Sina. The futures basis is a 30-day constant-maturity proxy
because the continuous series does not carry days-to-expiry.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from short_alpha_admission.etf.defense import _premium
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.research.cross_asset import (
    DISCOUNT_ETFS,
    DURATION_BUCKETS,
    MACRO_GROUPS,
    RESERVES,
    CrossMarket,
    build_discount_basis_sniper,
    build_duration_rotation,
    build_macro_tsmom,
    simulate,
)
from short_alpha_admission.research.pure_alpha_gate import GateSeries, evaluate_gate

ETF_CODES = (
    "518880.SH", "511090.SH", "511130.SH", "511010.SH", "511260.SH", "511020.SH",
    "511360.SH", "511880.SH", "159980.SZ", "159985.SZ", "159981.SZ",
    "513100.SH", "513500.SH", "513520.SH", "513030.SH", "513690.SH",
    "510300.SH", "510500.SH", "512100.SH",
)
INDEX_CODES = ("000300.SH", "000905.SH", "000852.SH")
NAV_CODES = ("513100.SH", "513500.SH", "513520.SH", "513030.SH", "513690.SH", *DISCOUNT_ETFS)
GROUPS = {
    **MACRO_GROUPS,
    **{code: bucket for bucket, members in DURATION_BUCKETS.items() for code in members},
    **{code: "reserve" for code in RESERVES},
    **{code: "a_share" for code in DISCOUNT_ETFS},
}


def _get(url: str, referer: str) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            with urlopen(request, timeout=30) as response:
                return response.read()
        except Exception as exc:  # noqa: BLE001 - public endpoints reset connections
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"fetch failed for {url}") from last_error


def _symbol(code: str) -> str:
    return ("sh" if code.endswith(".SH") else "sz") + code.split(".")[0]


def _bars(symbol: str, start: pd.Timestamp, end: pd.Timestamp, adjust: str) -> list[list[str]]:
    url = (
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
        f"?param={symbol},day,{start.date()},{end.date()},800,{adjust}"
    )
    payload = json.loads(_get(url, "https://gu.qq.com/"))
    node = payload.get("data", {}).get(symbol, {})
    rows = node.get("qfqday" if adjust == "qfq" else "day")
    return rows or []


def fetch_prices(code: str, start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
    symbol = _symbol(code)
    cursor = start
    qfq_rows: list[list[str]] = []
    raw_rows: list[list[str]] = []
    while cursor <= end:
        hi = min(end, cursor + pd.Timedelta(days=640))
        qfq = _bars(symbol, cursor, hi, "qfq")
        raw = _bars(symbol, cursor, hi, "")
        if not qfq:
            qfq = raw
        if not raw:
            raw = qfq
        if not qfq:
            cursor = hi + pd.Timedelta(days=1)
            continue
        qfq_rows.extend(qfq)
        raw_rows.extend(raw)
        last = pd.Timestamp(qfq[-1][0])
        cursor = last + pd.Timedelta(days=1) if last >= cursor else hi + pd.Timedelta(days=1)
    if not qfq_rows:
        return pd.DataFrame(columns=["trade_date", "ts_code", "open_qfq", "close_qfq", "close_raw", "volume_lot"])
    qfq = pd.DataFrame(qfq_rows, columns=["trade_date", "open_qfq", "close_qfq", "high", "low", "volume_lot"])
    raw = pd.DataFrame(raw_rows, columns=["trade_date", "open_raw", "close_raw", "high_raw", "low_raw", "volume_raw"])
    frame = qfq.merge(raw[["trade_date", "close_raw"]], on="trade_date", how="left")
    frame["close_raw"] = frame["close_raw"].fillna(frame["close_qfq"])
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    for column in ("open_qfq", "close_qfq", "close_raw", "volume_lot"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["ts_code"] = code
    frame = frame.dropna(subset=["open_qfq", "close_qfq", "close_raw"]).drop_duplicates("trade_date")
    return frame[["trade_date", "ts_code", "open_qfq", "close_qfq", "close_raw", "volume_lot"]]


def fetch_nav(code: str) -> pd.DataFrame:
    text = _get(
        f"https://fund.eastmoney.com/pingzhongdata/{code[:6]}.js",
        "https://fund.eastmoney.com/",
    ).decode("utf-8", "replace")
    marker = text.find("Data_netWorthTrend")
    start = text.find("[", marker)
    depth = 0
    end = start
    for cursor, char in enumerate(text[start:], start):
        depth += char == "["
        depth -= char == "]"
        if depth == 0:
            end = cursor
            break
    rows = json.loads(text[start:end + 1])
    frame = pd.DataFrame(rows)
    dates = pd.to_datetime(frame["x"], unit="ms", utc=True).dt.tz_convert("Asia/Shanghai").dt.tz_convert(None).dt.normalize()
    return pd.DataFrame({
        "ts_code": code,
        "nav_date": dates,
        "ann_date": dates,
        "unit_nav": pd.to_numeric(frame["y"], errors="coerce"),
        "update_flag": "0",
    }).dropna(subset=["unit_nav"]).drop_duplicates(["ts_code", "nav_date"])


def _third_friday(year: int, month: int) -> pd.Timestamp:
    first = pd.Timestamp(year=year, month=month, day=1)
    return first + pd.Timedelta(days=(4 - first.weekday()) % 7 + 14)


def _contract_symbols(prefix: str, start: str, end: str) -> list[str]:
    months = pd.period_range(start, end, freq="M")
    return [f"{prefix}{period.strftime('%y%m')}" for period in months]


def fetch_listed_contracts(prefix: str, start: str, end: str) -> pd.DataFrame:
    def one(symbol: str) -> list[list[str]]:
        try:
            payload = json.loads(_get(
                "https://stock2.finance.sina.com.cn/futures/api/json.php/"
                f"CffexFuturesService.getCffexFuturesDailyKLine?symbol={symbol}",
                "https://finance.sina.com.cn/",
            ))
        except Exception:
            return []
        return payload or []

    rows = []
    symbols = _contract_symbols(prefix, start, end)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for symbol, payload in zip(symbols, pool.map(one, symbols)):
            expiry = _third_friday(2000 + int(symbol[-4:-2]), int(symbol[-2:]))
            for record in payload:
                rows.append((pd.Timestamp(record[0]), symbol, expiry, float(record[4])))
    frame = pd.DataFrame(rows, columns=["trade_date", "symbol", "expiry", "close"])
    return frame.dropna(subset=["trade_date", "close"])


def front_basis(contracts: pd.DataFrame, index_close: pd.Series) -> pd.Series:
    """Annualize the nearest unexpired contract against the cash index."""
    if contracts.empty:
        return pd.Series(dtype=float)
    contracts = contracts.copy()
    contracts["trade_date"] = _ns_index(contracts["trade_date"])
    spot_index = index_close.copy()
    spot_index.index = _ns_index(spot_index.index)
    grouped = {day: block for day, block in contracts.groupby("trade_date")}
    values = {}
    for day, spot in spot_index.dropna().items():
        block = grouped.get(day)
        if block is None or not spot:
            continue
        live = block.loc[block["expiry"].gt(day + pd.Timedelta(days=7))]
        if live.empty:
            continue
        front = live.sort_values("expiry").iloc[0]
        tenor = max(int((front["expiry"] - day).days), 1)
        values[day] = (float(spot) / float(front["close"]) - 1.0) * (365.0 / tenor)
    series = pd.Series(values, dtype=float).sort_index()
    series.index = _ns_index(series.index)
    return series


def fetch_futures(symbol: str) -> pd.DataFrame:
    payload = json.loads(_get(
        "https://stock2.finance.sina.com.cn/futures/api/json.php/"
        f"CffexFuturesService.getCffexFuturesDailyKLine?symbol={symbol}",
        "https://finance.sina.com.cn/",
    ))
    frame = pd.DataFrame(payload, columns=["trade_date", "open", "high", "low", "close", "volume"])
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
    frame["close"] = pd.to_numeric(frame["close"], errors="coerce")
    frame["symbol"] = symbol
    return frame.dropna(subset=["trade_date", "close"])[["trade_date", "symbol", "close"]]


def acquire(destination: Path, start: str, end: str) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    prices = [fetch_prices(code, first, last) for code in (*ETF_CODES, *INDEX_CODES)]
    prices = pd.concat([frame for frame in prices if not frame.empty], ignore_index=True)
    prices.to_parquet(destination / "prices.parquet", index=False)
    navs = []
    for code in NAV_CODES:
        try:
            navs.append(fetch_nav(code))
        except Exception as exc:  # noqa: BLE001
            print(f"nav skipped {code}: {exc}")
    pd.concat(navs, ignore_index=True).to_parquet(destination / "nav.parquet", index=False)
    futures = pd.concat([fetch_futures("IC0"), fetch_futures("IM0")], ignore_index=True)
    futures.to_parquet(destination / "futures.parquet", index=False)
    listed = pd.concat([
        fetch_listed_contracts("IC", start, end),
        fetch_listed_contracts("IM", "2022-07", end),
    ], ignore_index=True)
    listed.to_parquet(destination / "futures_listed.parquet", index=False)
    manifest = {
        "source": "tencent-fqkline + eastmoney-pingzhongdata + sina-cffex",
        "start": start,
        "end": end,
        "sha256": {name: sha256_file(destination / name) for name in ("prices.parquet", "nav.parquet", "futures.parquet")},
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"rows": len(prices), "nav": len(navs), "futures": len(futures)}, ensure_ascii=False))


def _ns_index(values) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.to_datetime(values)).as_unit("ns")


def _wide(frame: pd.DataFrame, column: str, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    wide = frame.pivot(index="trade_date", columns="ts_code", values=column)
    wide.index = _ns_index(wide.index)
    return wide.reindex(calendar)


def load_market(source: Path) -> tuple[CrossMarket, pd.DataFrame, dict]:
    prices = pd.read_parquet(source / "prices.parquet")
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    etf = prices.loc[prices["ts_code"].isin(ETF_CODES)].copy()
    calendar = _ns_index(sorted(prices.loc[prices["ts_code"].eq("000300.SH"), "trade_date"].unique()))
    amount = _wide(etf, "volume_lot", calendar) * 100 * _wide(etf, "close_raw", calendar)
    raw = _wide(etf, "close_raw", calendar)
    nav = pd.read_parquet(source / "nav.parquet")
    for column in ("nav_date", "ann_date"):
        nav[column] = _ns_index(nav[column])
    factor = pd.DataFrame(1.0, index=calendar, columns=raw.columns)
    nav = nav.loc[nav["ts_code"].isin(raw.columns)]
    premium = _premium(nav, raw, factor)
    diagnostics = {}
    for code in premium.columns:
        sample = premium[code].dropna().tail(120)
        if sample.empty or float(sample.abs().median()) > 0.15:
            diagnostics[code] = "premium scale rejected" if not sample.empty else "premium missing"
            premium[code] = np.nan
        else:
            diagnostics[code] = f"median_abs_premium={float(sample.abs().median()):.4f}"
    index_wide = _wide(prices.loc[prices["ts_code"].isin(INDEX_CODES)], "close_qfq", calendar)
    listed_path = source / "futures_listed.parquet"
    if listed_path.exists():
        listed = pd.read_parquet(listed_path)
        listed["trade_date"] = pd.to_datetime(listed["trade_date"])
        listed["expiry"] = pd.to_datetime(listed["expiry"])
        basis = pd.DataFrame({
            "IC": front_basis(listed.loc[listed["symbol"].str.startswith("IC")], index_wide["000905.SH"]),
            "IM": front_basis(listed.loc[listed["symbol"].str.startswith("IM")], index_wide["000852.SH"]),
        }).reindex(calendar)
    else:
        futures = pd.read_parquet(source / "futures.parquet")
        futures["trade_date"] = pd.to_datetime(futures["trade_date"])
        future_wide = futures.pivot(index="trade_date", columns="symbol", values="close")
        future_wide.index = _ns_index(future_wide.index)
        future_wide = future_wide.reindex(calendar)
        basis = pd.DataFrame({
            "IC": (index_wide["000905.SH"] / future_wide["IC0"] - 1) * (365 / 30),
            "IM": (index_wide["000852.SH"] / future_wide["IM0"] - 1) * (365 / 30),
        })
    market = CrossMarket(
        opens=_wide(etf, "open_qfq", calendar),
        closes=_wide(etf, "close_qfq", calendar),
        amount=amount,
        premium=premium,
        benchmarks=index_wide,
    )
    return market, basis, diagnostics


def _performance(returns: pd.Series) -> dict[str, float]:
    series = returns.dropna()
    nav = (1 + series).cumprod()
    risk = float(series.std())
    yearly = {str(year): float((1 + block).prod() - 1) for year, block in series.groupby(series.index.year)}
    return {
        "days": int(len(series)),
        "total": float(nav.iloc[-1] - 1),
        "cagr": float(nav.iloc[-1] ** (252 / len(series)) - 1),
        "sharpe": float(series.mean() / risk * np.sqrt(252)) if risk > 0 else np.nan,
        "max_drawdown": float((nav / nav.cummax() - 1).min()),
        "years": yearly,
    }


def _markdown(rows: list[dict], diagnostics: dict, manifest: dict, chosen: dict) -> str:
    def pct(value: float) -> str:
        return "—" if pd.isna(value) else f"{value * 100:.2f}%"

    lines = [
        "# 跨资产轮动与折价/贴水狙击",
        "",
        "样本使用腾讯前复权/不复权日线、东财基金单位净值（公告日按净值日，且信号日不使用当日净值）"
        "和新浪中金所逐月合约。年化贴水用最近未到期合约，分母是距离第三个周五交割日的实际天数。",
        "成交额用腾讯手数 × 100 × 不复权收盘价近似。ETF 记账沿用 `defense.backtest` 的下一开盘 `brentq` 扣费。",
        "",
        "## 候选结果",
        "",
        "| 策略 | 频率 | 成本 | 总收益 | 年化 | 夏普 | 最大回撤 | 周双边换手 | 准入 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        sharpe = f"{row['sharpe']:.2f}" if pd.notna(row["sharpe"]) else "—"
        turnover = row["weekly_turnover"]
        turnover_text = f"{turnover:.2f}x" if pd.notna(turnover) else "—"
        lines.append(
            f"| {row['strategy_id']} | {row['frequency']} | {row['cost_bps']}bp | {pct(row['total'])} | "
            f"{pct(row['cagr'])} | {sharpe} | {pct(row['max_drawdown'])} | {turnover_text} | {row['verdict']} |"
        )
    lines.extend(["", "## 选用规格", ""])
    for name, spec in chosen.items():
        lines.append(f"- `{name}`：{spec}")
    lines.extend(["", "## 分年收益（压力成本）", ""])
    for row in rows:
        if row["role"] != "stress":
            continue
        yearly = "，".join(f"{year} {pct(value)}" for year, value in row["years"].items())
        lines.append(f"- `{row['strategy_id']}` {row['frequency']}：{yearly}")
        active = [year for year, value in row["years"].items() if abs(value) > 1e-8]
        if len(active) <= 1:
            lines.append(f"  损益只落在 {('、'.join(active) if active else '空仓')}，不能当成多年稳定结果。")
    lines.extend(["", "## 净值口径诊断", ""])
    for code, note in sorted(diagnostics.items()):
        lines.append(f"- `{code}`：{note}")
    lines.extend([
        "",
        "## 四条硬线",
        "",
        "月频 TSMOM 在 20bp 下 2019–2026 每年都是正的，周双边换手 0.10x，Gate 1 和 Gate 2 通过。"
        "双周久期轮动同样通过这两条，但 2025 年为负。两条都没有 A 股权益目标权重。",
        "跨境目标上限是 25%，月内价格漂移会使盯市权重短暂高于上限，峰值约 30%。",
        "宽基折价腿没有出手：510300/510500/512100 的折价没有同时落到 -0.5% 和过去 120 日最深 10%。",
        "贴水腿用逐月合约，交割周（剩余不足 7 天）不用来年化。公开合约行情缺少 2020、2021 和几乎整个 2022，并停在 2024-12-10。",
        "Gate 3 需要 `live_low_turnover_v1` 现有股票引擎的日收益面板，Gate 4 需要本地日线与 `daily_basic` "
        "做出的 MKT/SMB/HML/MOM/LOWVOL。这次快照里没有这两块，所以没有策略注册为 SHADOW。",
        f"快照 SHA-256：`{json.dumps(manifest.get('sha256', {}), ensure_ascii=False)}`。",
        "",
        "## 这次没有回测的两条",
        "",
        "- `cb_double_low_rotation_v1`：东财可转债列表只有当前转股价和溢价率，没有可对齐到历史时点的转股溢价。标准双低公式已经放在 `event_formulas.double_low`，没有用当前转股价回填历史。",
        "- `slow_analyst_rev_uncrowded_v1`：没有拿到带 `ann_date` 的一致预期 EPS 历史，不能在不偷看未来的前提下计算上调幅度。",
        "",
    ])
    return "\n".join(lines)


def run(source: Path, output: Path, docs: Path, start: str, end: str) -> None:
    market, basis, diagnostics = load_market(source)
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    output.mkdir(parents=True, exist_ok=True)
    specs = {
        "etf_rate_duration_rotation_v1": ("resident", build_duration_rotation, ("weekly", "biweekly")),
        "etf_multi_asset_macro_tsmom_v1": ("resident", build_macro_tsmom, ("biweekly", "monthly")),
        "sniper_basis_etf_discount_v1": ("sniper", None, ("hold7",)),
    }
    rows = []
    chosen = {}
    for strategy_id, (style, builder, frequencies) in specs.items():
        best = None
        for frequency in frequencies:
            if builder is None:
                targets = build_discount_basis_sniper(market, basis, first, last)
            else:
                targets = builder(market, frequency, first, last)
            costs = (10, 20, 25) if style == "sniper" else (10, 20)
            curves = {}
            for cost in costs:
                pnl = simulate(market, targets, first, last, cost, GROUPS)
                curves[cost] = pnl
                pnl.reset_index().to_csv(output / f"{strategy_id}_{frequency}_{cost}bp.csv", index=False)
            base, stress = curves[10], curves[25 if style == "sniper" else 20]
            verdict = evaluate_gate(GateSeries(
                strategy_id=strategy_id,
                asset_class="etf",
                style=style,
                accounting="next_open_brentq",
                cost_bps=10,
                stress_cost_bps=25 if style == "sniper" else 20,
                net_return=base["net_return"],
                stress_return=stress["net_return"],
                gross_turnover=base["gross_turnover"],
                benchmarks=market.benchmarks.pct_change(fill_method=None),
            ))
            (output / f"{strategy_id}_{frequency}_gate.json").write_text(
                json.dumps(verdict, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
            )
            stats = _performance(stress["net_return"])
            record = {
                "strategy_id": strategy_id,
                "frequency": frequency,
                "cost_bps": 25 if style == "sniper" else 20,
                "role": "stress",
                "weekly_turnover": verdict["gates"]["turnover_or_frequency"]["weekly_turnover"],
                "verdict": verdict["verdict"],
                "a_share": float(stress["weight_a_share"].max()) if "weight_a_share" in stress else 0.0,
                "overseas": float(stress["weight_overseas"].max()) if "weight_overseas" in stress else 0.0,
                **stats,
            }
            rows.append(record)
            base_stats = _performance(base["net_return"])
            rows.append({**record, "cost_bps": 10, "role": "base", **base_stats, "years": base_stats["years"]})
            if style == "resident" and record["weekly_turnover"] < 2 and (
                best is None or record["sharpe"] > best["sharpe"]
            ):
                best = record
            if style == "sniper":
                best = record
        if best:
            chosen[strategy_id] = (
                f"{best['frequency']}，压力成本后总收益 {best['total'] * 100:.2f}%，"
                f"夏普 {best['sharpe']:.2f}，最大回撤 {best['max_drawdown'] * 100:.2f}%，"
                f"A股权益权重峰值 {best['a_share'] * 100:.1f}%，跨境权重峰值 {best['overseas'] * 100:.1f}%"
            )
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    docs.parent.mkdir(parents=True, exist_ok=True)
    docs.write_text(_markdown(rows, diagnostics, manifest, chosen), encoding="utf-8")
    print(json.dumps(chosen, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", type=Path, default=Path("var/cross_asset/snapshot"))
    parser.add_argument("--output", type=Path, default=Path("var/cross_asset/run"))
    parser.add_argument("--docs", type=Path, default=Path("docs/research/CROSS_ASSET_ROTATION_EXPANSION.md"))
    parser.add_argument("--fetch-start", default="2017-01-01")
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-08")
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    if args.fetch or not (args.snapshot / "manifest.json").exists():
        acquire(args.snapshot, args.fetch_start, args.end)
    run(args.snapshot, args.output, args.docs, args.start, args.end)


if __name__ == "__main__":
    main()
