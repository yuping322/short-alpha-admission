"""Score cross-asset candidates on a Tushare fund_daily / fund_adj / fund_nav snapshot.

Tencent raw closes and a column of fake adjustment factors are not accepted.
IC/IM basis is scored only when a caller-supplied contract file covers 2020-2022.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission_extensions.research.cross_asset import (
    DISCOUNT_ETFS,
    DURATION_BUCKETS,
    MACRO_GROUPS,
    RESERVES,
    build_discount_basis_sniper,
    build_duration_rotation,
    build_macro_tsmom,
    simulate,
)
from short_alpha_admission_extensions.research.event_formulas import UNBACKTESTED
from short_alpha_admission_extensions.research.market import SCHEMA, TABLES, load_snapshot
from short_alpha_admission_extensions.research.pure_alpha_gate import (
    GateSeries,
    evaluate_gate,
    strip_accounting_columns,
)

TUSHARE_URL = "https://api.tushare.pro"
TUSHARE_FIELDS = {
    "trade_cal": "cal_date,is_open",
    "fund_daily": "ts_code,trade_date,open,close,pre_close,amount",
    "fund_adj": "ts_code,trade_date,adj_factor",
    "fund_nav": "ts_code,ann_date,nav_date,unit_nav,update_flag",
    "index_daily": "ts_code,trade_date,close",
}


def query(token: str, api: str, **params: str) -> pd.DataFrame:
    if api not in TUSHARE_FIELDS:
        raise KeyError(f"Unsupported Tushare api={api!r}")
    request = Request(
        TUSHARE_URL,
        data=json.dumps({
            "api_name": api,
            "token": token,
            "params": params,
            "fields": TUSHARE_FIELDS[api],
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
        return pd.DataFrame(columns=TUSHARE_FIELDS[api].split(","))
    return pd.DataFrame(data["items"], columns=data["fields"])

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


def _periods(start: str, end: str, span_years: int = 4) -> list[tuple[str, str]]:
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    out = []
    year = first.year
    while year <= last.year:
        hi_year = min(last.year, year + span_years - 1)
        out.append((
            max(first, pd.Timestamp(year, 1, 1)).strftime("%Y%m%d"),
            min(last, pd.Timestamp(hi_year, 12, 31)).strftime("%Y%m%d"),
        ))
        year = hi_year + 1
    return out


def _http_get(url: str, referer: str) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": referer})
    with urlopen(request, timeout=30) as response:
        return response.read()


def _tushare_raw(token: str, api: str, fields: str, **params: str) -> pd.DataFrame:
    payload = json.dumps({
        "api_name": api, "token": token, "params": params, "fields": fields,
    }).encode()
    request = Request(
        "https://api.tushare.pro",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    for attempt in range(4):
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        except (URLError, TimeoutError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
            continue
        if result["code"] == 0:
            data = result["data"]
            if data is None:
                return pd.DataFrame(columns=fields.split(","))
            return pd.DataFrame(data["items"], columns=data["fields"])
        if result["code"] == 40203 and attempt < 3:
            time.sleep(5 * (attempt + 1))
            continue
        raise ValueError(f"Tushare {api} refused the query (code {result['code']})")
    raise ValueError(f"Tushare {api} exhausted retries")


def _eastmoney_nav(code: str) -> pd.DataFrame:
    """Fallback NAV with conservative +2 calendar day PIT disclosure lag for cross-border funds."""
    text = _http_get(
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
    rows = json.loads(text[start : end + 1])
    frame = pd.DataFrame(rows)
    dates = (
        pd.to_datetime(frame["x"], unit="ms", utc=True)
        .dt.tz_convert("Asia/Shanghai")
        .dt.tz_localize(None)
        .dt.normalize()
        .astype("datetime64[ns]")
    )
    return pd.DataFrame({
        "ts_code": code,
        "ann_date": dates + pd.Timedelta(days=2),
        "nav_date": dates,
        "unit_nav": pd.to_numeric(frame["y"], errors="coerce"),
        "update_flag": "0",
    }).dropna(subset=["unit_nav"]).drop_duplicates(["ts_code", "nav_date"])


def _query_with_retry(token: str, api: str, **params: str) -> pd.DataFrame:
    for attempt in range(4):
        try:
            return query(token, api, **params)
        except ValueError as exc:
            if "40203" in str(exc) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise ValueError(f"Tushare {api} exhausted retries")


def _history(token: str, api: str, start: str, end: str, **selector: str) -> pd.DataFrame:
    frames = []
    for lo, hi in _periods(start, end, span_years=4):
        chunk = _query_with_retry(token, api, start_date=lo, end_date=hi, **selector)
        if len(chunk) >= 1800:
            chunk = pd.concat([
                _query_with_retry(token, api, start_date=sub_lo, end_date=sub_hi, **selector)
                for sub_lo, sub_hi in _periods(lo, hi, span_years=1)
            ], ignore_index=True)
        if not chunk.empty:
            frames.append(chunk)
    if not frames:
        raise ValueError(f"empty Tushare {api} history for {selector or 'calendar'}")
    return pd.concat(frames, ignore_index=True).drop_duplicates()


def _fund_nav(token: str, code: str, start: str, end: str) -> tuple[pd.DataFrame, bool]:
    try:
        return _history(token, "fund_nav", start, end, ts_code=code), False
    except ValueError as exc:
        if "40204" not in str(exc):
            raise
    return _eastmoney_nav(code), True


def _third_friday(year: int, month: int) -> pd.Timestamp:
    first = pd.Timestamp(year=year, month=month, day=1)
    return first + pd.Timedelta(days=(4 - first.weekday()) % 7 + 14)


def _fetch_tushare_futures(token: str, start: str, end: str) -> pd.DataFrame:
    basic = _tushare_raw(
        token, "fut_basic", "ts_code,symbol,delist_date",
        exchange="CFFEX", fut_type="1",
    )
    basic = basic.loc[basic["symbol"].astype(str).str.match(r"^(IC|IM)\d{4}$")].copy()
    basic["expiry"] = pd.to_datetime(basic["delist_date"], format="%Y%m%d", errors="coerce")
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    basic = basic.loc[basic["expiry"].ge(first) & basic["expiry"].le(last + pd.Timedelta(days=366))]
    records = list(basic.itertuples(index=False))

    def _one(row) -> pd.DataFrame:
        hi = min(last, row.expiry).strftime("%Y%m%d")
        lo = max(first, row.expiry - pd.Timedelta(days=300)).strftime("%Y%m%d")
        bars = _tushare_raw(
            token, "fut_daily", "ts_code,trade_date,close",
            ts_code=str(row.ts_code), start_date=lo, end_date=hi,
        )
        if bars.empty:
            return pd.DataFrame(columns=["trade_date", "symbol", "expiry", "close"])
        bars = bars.copy()
        bars["trade_date"] = pd.to_datetime(bars["trade_date"], format="%Y%m%d", errors="coerce")
        bars["symbol"] = str(row.symbol)
        bars["expiry"] = row.expiry
        bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
        return bars[["trade_date", "symbol", "expiry", "close"]].dropna()

    with ThreadPoolExecutor(max_workers=4) as pool:
        frames = [f for f in pool.map(_one, records) if not f.empty]
    if not frames:
        return pd.DataFrame(columns=["trade_date", "symbol", "expiry", "close"])
    return pd.concat(frames, ignore_index=True).drop_duplicates(["trade_date", "symbol"])


def _fetch_listed_contracts_sina(prefix: str, start: str, end: str) -> pd.DataFrame:
    months = pd.period_range(start, end, freq="M")

    def one(symbol: str) -> list[list[str]]:
        try:
            payload = json.loads(_http_get(
                "https://stock2.finance.sina.com.cn/futures/api/json.php/"
                f"CffexFuturesService.getCffexFuturesDailyKLine?symbol={symbol}",
                "https://finance.sina.com.cn/",
            ).decode())
        except Exception:
            return []
        return payload or []

    rows = []
    symbols = [f"{prefix}{period.strftime('%y%m')}" for period in months]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for symbol, payload in zip(symbols, pool.map(one, symbols)):
            expiry = _third_friday(2000 + int(symbol[-4:-2]), int(symbol[-2:]))
            for record in payload:
                rows.append((pd.Timestamp(record[0]), symbol, expiry, float(record[4])))
    return pd.DataFrame(rows, columns=["trade_date", "symbol", "expiry", "close"]).dropna()


def front_basis(contracts: pd.DataFrame, index_close: pd.Series) -> pd.Series:
    """Annualize the nearest unexpired contract against the cash index."""
    if contracts.empty:
        return pd.Series(dtype=float)
    contracts = contracts.copy()
    contracts["trade_date"] = pd.DatetimeIndex(pd.to_datetime(contracts["trade_date"])).as_unit("ns")
    spot_index = index_close.copy()
    spot_index.index = pd.DatetimeIndex(pd.to_datetime(spot_index.index)).as_unit("ns")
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
    series.index = pd.DatetimeIndex(pd.to_datetime(series.index)).as_unit("ns")
    return series


def acquire(destination: Path, start: str, end: str) -> None:
    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        raise ValueError("TUSHARE_TOKEN is required; Tencent bars are not an acceptable substitute")
    destination.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=6) as pool:
        daily = pd.concat(
            list(pool.map(lambda code: _history(token, "fund_daily", start, end, ts_code=code), ETF_CODES)),
            ignore_index=True,
        )
        print(f"fetched fund_daily: {len(daily)} rows", flush=True)
        adjustment = pd.concat(
            list(pool.map(lambda code: _history(token, "fund_adj", start, end, ts_code=code), ETF_CODES)),
            ignore_index=True,
        )
        print(f"fetched fund_adj: {len(adjustment)} rows", flush=True)
        nav_results = list(pool.map(lambda code: _fund_nav(token, code, start, end), NAV_CODES))
        nav_frames = [frame for frame, _ in nav_results]
        fallback_nav_codes = [code for code, (_, used) in zip(NAV_CODES, nav_results) if used]
        nav = pd.concat(nav_frames, ignore_index=True)
        print(f"fetched fund_nav: {len(nav)} rows (fallback={fallback_nav_codes})", flush=True)
        indexes = pd.concat(
            list(pool.map(lambda code: _history(token, "index_daily", start, end, ts_code=code), INDEX_CODES)),
            ignore_index=True,
        )
    calendar = _history(token, "trade_cal", start, end, exchange="SSE")
    tables = {
        "fund_daily.parquet": daily,
        "fund_adj.parquet": adjustment,
        "fund_nav.parquet": nav,
        "index_daily.parquet": indexes,
        "trade_cal.parquet": calendar,
    }
    for name, frame in tables.items():
        frame.to_parquet(destination / name, index=False)
    try:
        listed = _fetch_tushare_futures(token, start, end)
        futures_source = "tushare fut_basic+fut_daily"
    except ValueError as exc:
        if "40204" not in str(exc):
            raise
        listed = pd.concat([
            _fetch_listed_contracts_sina("IC", start, end),
            _fetch_listed_contracts_sina("IM", "2022-07", end),
        ], ignore_index=True)
        futures_source = "sina fallback"
    print(f"fetched futures ({futures_source}): {len(listed)} rows", flush=True)
    listed.to_parquet(destination / "futures_listed.parquet", index=False)
    manifest = {
        "source": "Tushare Pro fund_daily+fund_adj+fund_nav",
        "schema_version": SCHEMA,
        "start": start,
        "end": end,
        "nav_source": "eastmoney fallback" if fallback_nav_codes else "tushare fund_nav",
        "fallback_nav_codes": fallback_nav_codes,
        "futures_source": futures_source,
        "sha256": {
            **{name: sha256_file(destination / name) for name in TABLES},
            "futures_listed.parquet": sha256_file(destination / "futures_listed.parquet"),
        },
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "fund_daily": len(daily),
        "fund_nav": len(nav),
        "fallback_nav_codes": fallback_nav_codes,
        "futures": len(listed),
        "futures_source": futures_source,
    }, ensure_ascii=False))


def load_market(source: Path):
    market, diagnostics = load_snapshot(source)
    basis = pd.DataFrame(index=market.closes.index, columns=["IC", "IM"], dtype=float)
    listed_path = source / "futures_listed.parquet"
    diagnostics["basis"] = "no CFFEX contract file; the basis leg is not scored"
    if listed_path.exists():
        listed = pd.read_parquet(listed_path)
        listed["trade_date"] = pd.to_datetime(listed["trade_date"])
        listed["expiry"] = pd.to_datetime(listed["expiry"])
        spot = market.benchmarks
        built = pd.DataFrame({
            "IC": front_basis(listed.loc[listed["symbol"].astype(str).str.startswith("IC")], spot["000905.SH"]),
            "IM": front_basis(listed.loc[listed["symbol"].astype(str).str.startswith("IM")], spot["000852.SH"]),
        }).reindex(market.closes.index)
        covered = set(built.dropna(how="all").index.year.astype(int))
        if {2020, 2021, 2022}.issubset(covered):
            basis = built
            diagnostics["basis"] = f"front-month basis covers {min(covered)}-{max(covered)} ({len(covered)} years)"
        else:
            missing = sorted({2020, 2021, 2022} - covered)
            diagnostics["basis"] = f"futures sample misses {missing}; the basis leg is not scored"
    return market, basis, diagnostics


def _indexed(path: Path | None) -> pd.DataFrame | None:
    if path is None:
        return None
    frame = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    return frame.set_index("trade_date")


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
        f"行情来自 Tushare `fund_daily`、`fund_adj`、`{manifest.get('nav_source', 'fund_nav')}`，"
        f"股指期货来自 `{manifest.get('futures_source', 'unknown')}`。复权价是不复权价乘复权因子，"
        "溢价沿用 `etf.defense._premium` 的不复权收盘对已公告单位净值。成交额是 `fund_daily.amount` 的千元换算成元。",
        "缺复权因子直接失败，不用全 1 的假因子。停牌目标权重回到现金，不放大到其他 ETF。",
        "",
        "## 候选结果",
        "",
        "| 策略 | 频率 | 成本 | 总收益 | 年化 | 夏普 | 最大回撤 | 周双边换手 | Gate 1/2/3/4 | 准入 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        sharpe = f"{row['sharpe']:.2f}" if pd.notna(row["sharpe"]) else "—"
        turnover = row["weekly_turnover"]
        turnover_text = f"{turnover:.2f}x" if pd.notna(turnover) else "—"
        lines.append(
            f"| {row['strategy_id']} | {row['frequency']} | {row['cost_bps']}bp | {pct(row['total'])} | "
            f"{pct(row['cagr'])} | {sharpe} | {pct(row['max_drawdown'])} | {turnover_text} | "
            f"{row['gate_flags']} | {row['verdict']} |"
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
    lines.extend(["", "## 净值与基差口径诊断", ""])
    for code, note in sorted(diagnostics.items()):
        lines.append(f"- `{code}`：{note}")
    lines.extend([
        "",
        "## 四条硬线",
        "",
        "Gate 2 的常驻策略除了周双边换手低于 2 倍，压力成本后的样本收益也必须为正。"
        "Gate 4 在 R² 低于 35% 时仍要求样本净收益和年化 alpha 都为正。",
        "Gate 3 需要 `live_low_turnover_v1` 十个股票引擎的日收益（通过 `--engines` 传入），"
        "Gate 4 还需要五因子日频（通过 `--factors` 传入）。"
        "这两块没有接上之前，没有任何策略可以通过全部四条硬线，也不注册 SHADOW。",
        "贴水腿只有在逐月合约覆盖 2020、2021、2022 时才计分。缺这些年份就整段不评。",
        f"快照 SHA-256：`{json.dumps(manifest.get('sha256', {}), ensure_ascii=False)}`。",
        "",
        "## 没有 PIT 回测的候选",
        "",
    ])
    for item in UNBACKTESTED:
        lines.append(f"- `{item['strategy_id']}`：{item['blocker']}")
    lines.append("")
    return "\n".join(lines)


def run(
    source: Path,
    output: Path,
    docs: Path,
    start: str,
    end: str,
    *,
    engines_path: Path | None = None,
    factors_path: Path | None = None,
) -> None:
    market, basis, diagnostics = load_market(source)
    engines = strip_accounting_columns(_indexed(engines_path))
    factors = strip_accounting_columns(_indexed(factors_path))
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
                engines=engines,
                benchmarks=market.benchmarks.pct_change(fill_method=None),
                factors=factors,
            ))
            (output / f"{strategy_id}_{frequency}_gate.json").write_text(
                json.dumps(verdict, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8",
            )
            g = verdict["gates"]
            gate_flags = "/".join(
                "P" if g[k]["pass"] else "F"
                for k in ("pit_cost", "turnover_or_frequency", "dispersion", "pure_alpha")
            )
            stats = _performance(stress["net_return"])
            record = {
                "strategy_id": strategy_id,
                "frequency": frequency,
                "cost_bps": 25 if style == "sniper" else 20,
                "role": "stress",
                "weekly_turnover": verdict["gates"]["turnover_or_frequency"]["weekly_turnover"],
                "gate_flags": gate_flags,
                "verdict": verdict["verdict"],
                "a_share": float(stress["weight_a_share"].max()) if "weight_a_share" in stress else 0.0,
                "overseas": float(stress["weight_overseas"].max()) if "weight_overseas" in stress else 0.0,
                **stats,
            }
            rows.append(record)
            base_stats = _performance(base["net_return"])
            rows.append({**record, "cost_bps": 10, "role": "base", **base_stats, "years": base_stats["years"]})
            if style == "resident" and record["weekly_turnover"] < 2 and record["total"] > 0 and (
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
    parser.add_argument("--docs", type=Path, default=Path("docs/archive/research/CROSS_ASSET_ROTATION_EXPANSION.md"))
    parser.add_argument("--engines", type=Path, default=None)
    parser.add_argument("--factors", type=Path, default=None)
    parser.add_argument("--fetch-start", default="2017-01-01")
    parser.add_argument("--start", default="2019-01-01")
    parser.add_argument("--end", default="2026-12-08")
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    if args.fetch or not (args.snapshot / "manifest.json").exists():
        acquire(args.snapshot, args.fetch_start, args.end)
    run(
        args.snapshot,
        args.output,
        args.docs,
        args.start,
        args.end,
        engines_path=args.engines,
        factors_path=args.factors,
    )


if __name__ == "__main__":
    main()
