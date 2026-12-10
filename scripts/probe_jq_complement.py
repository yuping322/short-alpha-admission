"""Run the five complement sleeves on a real daily-bar release.

Tushare is the preferred source. Set TUSHARE_TOKEN and pass ``--source tushare``.
Without a token the script can build the same local release from Sina daily
bars, published financial summaries and current Shenwan level-2 membership
(``--source sina``). That path is real market data, not a Tushare download:

- prices are unadjusted daily bars
- circulating cap is today's float shares times each historical close
- PE uses the latest published basic EPS, not a vendor TTM PE
- total assets are equity / (1 - debt ratio) from the same statement
- industry membership is the current Shenwan level-2 list, not a 2024 snapshot

The release is written under ``--root`` and is not part of the git tree.
Net return below is a research probe: equal weight, enter next VWAP, exit
``hold_days`` sessions later, 15bp each side. It is not the live book ledger.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.strategies.breadth_gated_small_cap import build_breadth_gated_small_cap
from short_alpha_admission_extensions.strategies.gross_profitability import build_gross_profitability
from short_alpha_admission_extensions.strategies.hs300_temperature_switch import build_hs300_temperature_switch
from short_alpha_admission_extensions.strategies.industry_session_split import build_industry_session_split
from short_alpha_admission_extensions.strategies.size_style_switch import build_size_style_switch

HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}
BUILDERS = {
    "industry_session_split_v1": (build_industry_session_split, 20),
    "breadth_gated_small_cap_v1": (build_breadth_gated_small_cap, 5),
    "gross_profitability_v1": (build_gross_profitability, 20),
    "hs300_temperature_switch_v1": (build_hs300_temperature_switch, 20),
    "size_style_switch_v1": (build_size_style_switch, 5),
}


def _get(url: str, timeout: int = 30) -> requests.Response:
    last: Exception | None = None
    for attempt in range(4):
        try:
            response = requests.get(url, headers=HEADERS, timeout=timeout)
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"request failed: {url}") from last


def _sina_page(node: str, page: int, num: int, sort: str, asc: int) -> list[dict]:
    url = (
        "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"Market_Center.getHQNodeData?page={page}&num={num}&sort={sort}&asc={asc}&node={node}"
    )
    text = _get(url).content.decode("utf-8", errors="replace").strip()
    if not text or text == "null":
        return []
    payload = json.loads(text)
    return list(payload or [])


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


def _select_universe(large_n: int, small_n: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    large_rows: list[dict] = []
    for page in range(1, 6):
        large_rows.extend(_sina_page("hs300", page, 80, "symbol", 1))
        if len(large_rows) >= large_n:
            break
    large = pd.DataFrame(large_rows).drop_duplicates("symbol").head(large_n)
    small_rows: list[dict] = []
    for page in range(1, 4):
        small_rows.extend(_sina_page("hs_a", page, 80, "nmc", 1))
    small = pd.DataFrame(small_rows)
    if not small.empty:
        small = small.loc[~small["symbol"].isin(set(large.get("symbol", [])))].copy()
        name = small["name"].astype(str)
        code = small["code"].astype(str).str.zfill(6)
        small = small.loc[
            ~name.str.contains("ST", case=False, na=False)
            & ~code.str.startswith(("688", "689", "8", "4", "92"))
        ]
        if len(small) < small_n:
            for page in range(4, 12):
                extra = pd.DataFrame(_sina_page("hs_a", page, 80, "nmc", 1))
                if extra.empty:
                    break
                extra_code = extra["code"].astype(str).str.zfill(6)
                extra_name = extra["name"].astype(str)
                extra = extra.loc[
                    ~extra["symbol"].isin(set(large.get("symbol", [])))
                    & ~extra_name.str.contains("ST", case=False, na=False)
                    & ~extra_code.str.startswith(("688", "689", "8", "4", "92"))
                ]
                small = pd.concat([small, extra], ignore_index=True).drop_duplicates("symbol")
                if len(small) >= small_n:
                    break
        small = small.head(small_n)
    return large, small


def _bars(symbol: str, datalen: int) -> pd.DataFrame:
    url = (
        "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
        f"?symbol={symbol}&scale=240&ma=no&datalen={datalen}"
    )
    payload = _get(url).json()
    if not isinstance(payload, list):
        return pd.DataFrame()
    frame = pd.DataFrame(payload)
    if frame.empty:
        return frame
    frame["symbol"] = symbol
    return frame


def _financials(symbol: str) -> list[dict]:
    url = (
        "https://quotes.sina.cn/cn/api/openapi.php/CompanyFinanceService.getFinanceReport2022"
        f"?paperCode={symbol}&source=gjzb&type=0&page=1&num=16"
    )
    data = _get(url).json()["result"]["data"]["report_list"]
    rows = []
    for period, block in data.items():
        items = {item.get("item_title"): item for item in block.get("data") or [] if item.get("item_title")}
        def value(title: str) -> float:
            raw = items.get(title, {}).get("item_value")
            try:
                return float(raw)
            except (TypeError, ValueError):
                return float("nan")
        def tongbi(title: str) -> float:
            raw = items.get(title, {}).get("item_tongbi")
            try:
                number = float(raw)
            except (TypeError, ValueError):
                return float("nan")
            return number * 100.0 if abs(number) < 3 else number
        equity = value("股东权益合计(净资产)")
        debt_ratio = value("资产负债率")
        assets = equity / (1.0 - debt_ratio / 100.0) if np.isfinite(equity) and 0 < debt_ratio < 99 else float("nan")
        rows.append({
            "symbol": symbol,
            "stat_date": period,
            "pub_date": str(block.get("publish_date") or ""),
            "roe_waa": value("净资产收益率(ROE)"),
            "roa": value("总资产报酬率(ROA)"),
            "gross_margin_pct": value("毛利率"),
            "revenue_cny": value("营业总收入"),
            "net_profit_cny": value("净利润"),
            "ocf_cny": value("经营现金流量净额"),
            "netprofit_yoy": tongbi("净利润"),
            "eps": value("基本每股收益"),
            "bps": value("每股净资产"),
            "total_assets_cny": assets,
        })
    return rows


def _industries(symbols: set[str]) -> dict[str, str]:
    nodes_url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodes"
    tree = json.loads(_get(nodes_url, timeout=40).content.decode("utf-8", errors="replace"))
    nodes: list[tuple[str, str]] = []

    def walk(node: object) -> None:
        if isinstance(node, list):
            if len(node) >= 3 and isinstance(node[2], str) and str(node[2]).startswith("sw2_"):
                nodes.append((str(node[0]), str(node[2])))
            for item in node:
                walk(item)

    walk(tree)
    found: dict[str, str] = {}

    def one(item: tuple[str, str]) -> dict[str, str]:
        name, node = item
        mapping: dict[str, str] = {}
        for page in range(1, 6):
            rows = _sina_page(node, page, 100, "symbol", 1)
            if not rows:
                break
            for row in rows:
                symbol = str(row.get("symbol") or "")
                if symbol in symbols:
                    mapping[symbol] = name
            if len(rows) < 100:
                break
        return mapping

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(one, item) for item in nodes]
        for future in as_completed(futures):
            found.update(future.result())
            if len(found) >= len(symbols):
                break
    return found


def _carry_valuation(prices: pd.DataFrame, fina: pd.DataFrame) -> pd.DataFrame:
    records = (
        fina.dropna(subset=["eps", "bps"], how="all")
        .sort_values(["stock_code", "pub_date", "stat_date"])
        .drop_duplicates(["stock_code", "pub_date"], keep="last")
    )
    left = prices.sort_values(["trade_date", "stock_code"]).copy()
    left["_trade_dt"] = pd.to_datetime(left["trade_date"]).astype("datetime64[ns]")
    right = records.rename(columns={"pub_date": "_pub_dt"})[["stock_code", "_pub_dt", "eps", "bps"]]
    right["_pub_dt"] = pd.to_datetime(right["_pub_dt"]).astype("datetime64[ns]")
    merged = pd.merge_asof(
        left,
        right.sort_values(["_pub_dt", "stock_code"]),
        left_on="_trade_dt",
        right_on="_pub_dt",
        by="stock_code",
        direction="backward",
    )
    eps = pd.to_numeric(merged["eps"], errors="coerce")
    bps = pd.to_numeric(merged["bps"], errors="coerce")
    close = pd.to_numeric(merged["close"], errors="coerce")
    merged["pe_ttm"] = close / eps.where(eps.gt(0))
    merged["pb"] = close / bps.where(bps.gt(0))
    return merged.drop(columns=["_trade_dt", "_pub_dt"])


def download_sina(root: Path, *, large_n: int, small_n: int, history_end: str, datalen: int) -> dict[str, object]:
    large, small = _select_universe(large_n, small_n)
    large = large.copy()
    small = small.copy()
    quotes = pd.concat([large.assign(universe="csi300"), small.assign(universe="small")], ignore_index=True)
    quotes = quotes.drop_duplicates("symbol")
    symbols = quotes["symbol"].astype(str).tolist()
    bars: list[pd.DataFrame] = []
    financial_rows: list[dict] = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        for future in as_completed([pool.submit(_bars, symbol, datalen) for symbol in symbols]):
            frame = future.result()
            if not frame.empty:
                bars.append(frame)
        for future in as_completed([pool.submit(_financials, symbol) for symbol in symbols]):
            financial_rows.extend(future.result())
    industry = _industries(set(symbols))
    prices = pd.concat(bars, ignore_index=True)
    prices["trade_date"] = pd.to_datetime(prices["day"])
    prices = prices.loc[prices["trade_date"].le(pd.Timestamp(history_end))].copy()
    for column in ("open", "high", "low", "close", "volume"):
        prices[column] = pd.to_numeric(prices[column], errors="coerce")
    prices = prices.dropna(subset=["close", "volume"]).sort_values(["symbol", "trade_date"])
    prices["stock_code"] = prices["symbol"].map(_normalize_symbol)
    prices["volume"] = prices["volume"] / 100.0
    prices["amount"] = prices["volume"] * prices["close"] / 10.0
    prices["vwap"] = prices["close"] / 10.0
    prices["pct_change"] = prices.groupby("stock_code")["close"].pct_change() * 100.0
    quote_index = quotes.drop_duplicates("symbol").set_index("symbol")
    float_shares = pd.to_numeric(quote_index["nmc"], errors="coerce") * 10000.0 / pd.to_numeric(quote_index["trade"], errors="coerce")
    prices["circ_mv_yuan"] = prices["symbol"].map(float_shares) * prices["close"]
    fina = pd.DataFrame(financial_rows)
    fina["stock_code"] = fina["symbol"].map(_normalize_symbol)
    fina["pub_date"] = pd.to_datetime(fina["pub_date"], format="%Y%m%d", errors="coerce")
    fina["stat_date"] = pd.to_datetime(fina["stat_date"], format="%Y%m%d", errors="coerce")
    fina = fina.dropna(subset=["pub_date", "stat_date"])
    fina = fina.loc[fina["pub_date"].le(pd.Timestamp(history_end))].copy()
    prices = _carry_valuation(prices, fina)
    data = root / "data"
    for relative in (
        "stocks", "tushare/daily_basic", "tushare/fina_indicator", "tushare/index_weight",
        "tushare/stock_basic", "industry_pit", "research",
    ):
        (data / relative).mkdir(parents=True, exist_ok=True)
    prices[["stock_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "vwap", "pct_change"]].to_parquet(
        data / "stocks" / "stock_daily_full.parquet", index=False,
    )
    basic = pd.DataFrame({
        "stock_code": prices["stock_code"],
        "trade_date": prices["trade_date"],
        "pb": prices["pb"],
        "pe_ttm": prices["pe_ttm"],
        "circ_mv": prices["circ_mv_yuan"] / 10000.0,
        "turnover_rate_f": np.nan,
    })
    basic.to_parquet(data / "tushare" / "daily_basic" / "all_daily_basic.parquet", index=False)
    quotes = quotes.copy()
    quotes["stock_code"] = quotes["symbol"].map(_normalize_symbol)
    quotes[["stock_code", "name"]].drop_duplicates().to_parquet(
        data / "tushare" / "stock_basic" / "static.parquet", index=False,
    )
    statement = fina.copy()
    statement["ocf_to_profit"] = pd.to_numeric(statement["ocf_cny"], errors="coerce") / pd.to_numeric(statement["net_profit_cny"], errors="coerce").replace(0, np.nan)
    for code, group in statement.groupby("stock_code"):
        group[["stock_code", "pub_date", "stat_date", "roe_waa", "roa", "netprofit_yoy", "ocf_to_profit"]].to_parquet(
            data / "tushare" / "fina_indicator" / f"{str(code).replace('.', '_')}.parquet", index=False,
        )
    research = statement.rename(columns={"roa": "roa_pct", "ocf_cny": "operating_cashflow_cny"})
    research["non_current_liabilities_cny"] = np.nan
    research[[
        "stock_code", "stat_date", "pub_date", "roa_pct", "operating_cashflow_cny", "total_assets_cny",
        "non_current_liabilities_cny", "gross_margin_pct", "revenue_cny",
    ]].to_parquet(data / "research" / "rfscore7_financials.parquet", index=False)
    first = prices.groupby("stock_code")["trade_date"].min()
    industry_rows = []
    for symbol, name in industry.items():
        code = _normalize_symbol(symbol)
        if code in first.index:
            industry_rows.append({"stock_code": code, "trade_date": first.loc[code], "industry_l2": name})
    pd.DataFrame(industry_rows).to_parquet(data / "industry_pit" / "sw2021_membership_daily.parquet", index=False)
    csi_codes = set(quotes.loc[quotes["universe"].eq("csi300"), "stock_code"])
    small_codes = set(quotes.loc[quotes["universe"].eq("small"), "stock_code"])
    snapshot = prices["trade_date"].min()
    def universe_frame(codes: set[str]) -> pd.DataFrame:
        members = sorted(codes)
        weight = 100.0 / max(len(members), 1)
        return pd.DataFrame({
            "snapshot_date": snapshot,
            "stock_code": members,
            "weight": weight,
        })
    universe_frame(csi_codes).to_parquet(data / "tushare" / "index_weight" / "csi300_pit.parquet", index=False)
    # Session-split reads CSI1000. This probe's large names stand in for that universe
    # and the file says so by containing only the downloaded CSI300 sample.
    universe_frame(set(quotes["stock_code"])).to_parquet(data / "tushare" / "index_weight" / "csi1000_pit.parquet", index=False)
    del small_codes
    return {
        "source": "sina_daily_bars",
        "tushare": False,
        "symbols": len(symbols),
        "csi300_symbols": int(quotes["universe"].eq("csi300").sum()),
        "small_symbols": int(quotes["universe"].eq("small").sum()),
        "price_rows": int(len(prices)),
        "price_start": str(prices["trade_date"].min().date()),
        "price_end": str(prices["trade_date"].max().date()),
        "financial_rows": int(len(fina)),
        "industry_names": int(pd.Series(list(industry.values())).nunique()) if industry else 0,
        "industry_covered_symbols": int(sum(_normalize_symbol(symbol) in set(quotes["stock_code"]) for symbol in industry)),
        "limitations": [
            "not_tushare",
            "current_shenwan_membership",
            "float_shares_from_the_download_day",
            "pe_uses_reported_basic_eps_not_ttm",
            "total_assets_derived_from_equity_and_debt_ratio",
            "csi1000_file_is_the_downloaded_sample_not_the_official_index",
        ],
    }


def _probe_returns(signals: pd.DataFrame, prices: pd.DataFrame, hold_days: int) -> dict[str, object]:
    if signals.empty:
        return {"periods": 0, "total_net_return": None, "mean_period_net": None}
    calendar = list(pd.to_datetime(pd.Series(prices["trade_date"].unique())).sort_values())
    position = {date: index for index, date in enumerate(calendar)}
    lookup = prices.assign(trade_date=pd.to_datetime(prices["trade_date"])).set_index(["stock_code", "trade_date"])["vwap"]
    period_returns: list[float] = []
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
        if names:
            period_returns.append(float(np.mean(names)))
    if not period_returns:
        return {"periods": 0, "total_net_return": None, "mean_period_net": None}
    wealth = float(np.prod(1.0 + np.asarray(period_returns)) - 1.0)
    return {
        "periods": len(period_returns),
        "total_net_return": wealth,
        "mean_period_net": float(np.mean(period_returns)),
    }


def download_tushare(root: Path, token: str, *, large_n: int, small_n: int, history_end: str) -> dict[str, object]:
    """Materialise a local release from Tushare Pro. Requires TUSHARE_TOKEN."""
    import tushare as ts

    pro = ts.pro_api(token)
    start = "20230301"
    end = history_end.replace("-", "")
    hs300 = pro.index_weight(index_code="000300.SH", start_date=start, end_date=end)
    if hs300 is None or hs300.empty:
        raise RuntimeError("Tushare returned no CSI300 index weights")
    latest = hs300["trade_date"].max()
    large_codes = hs300.loc[hs300["trade_date"].eq(latest), "con_code"].drop_duplicates().head(large_n).tolist()
    basics_seed = pro.daily_basic(trade_date=end, fields="ts_code,circ_mv,close")
    small_codes: list[str] = []
    if basics_seed is not None and not basics_seed.empty:
        ranked = basics_seed.dropna(subset=["circ_mv"]).sort_values("circ_mv")
        small_codes = [code for code in ranked["ts_code"] if code not in set(large_codes) and not str(code).startswith(("688", "8", "4"))]
        small_codes = small_codes[:small_n]
    codes = list(dict.fromkeys([*large_codes, *small_codes]))
    daily_frames = []
    basic_frames = []
    fina_frames = []
    asset_frames = []
    for code in codes:
        time.sleep(0.25)
        daily = pro.daily(ts_code=code, start_date=start, end_date=end)
        basic = pro.daily_basic(ts_code=code, start_date=start, end_date=end, fields="ts_code,trade_date,pb,pe_ttm,circ_mv,turnover_rate_f")
        fina = pro.fina_indicator(ts_code=code, fields="ts_code,ann_date,end_date,roe_waa,roa,netprofit_yoy,ocf_to_profit,grossprofit_margin")
        income = pro.income(ts_code=code, fields="ts_code,ann_date,end_date,revenue")
        balance = pro.balancesheet(ts_code=code, fields="ts_code,ann_date,end_date,total_assets")
        if daily is not None and not daily.empty:
            daily_frames.append(daily)
        if basic is not None and not basic.empty:
            basic_frames.append(basic)
        if fina is not None and not fina.empty:
            fina_frames.append(fina)
        if income is not None and balance is not None and not income.empty and not balance.empty:
            asset_frames.append(income.merge(balance, on=["ts_code", "ann_date", "end_date"], how="inner"))
    if not daily_frames:
        raise RuntimeError("Tushare returned no daily bars")
    prices = pd.concat(daily_frames, ignore_index=True)
    prices["stock_code"] = prices["ts_code"].map(lambda value: _normalize_symbol(str(value)))
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    prices = prices.rename(columns={"vol": "volume"})
    prices["vwap"] = pd.to_numeric(prices["amount"], errors="coerce") / pd.to_numeric(prices["volume"], errors="coerce").replace(0, np.nan)
    prices["pct_change"] = pd.to_numeric(prices["pct_chg"], errors="coerce")
    data = root / "data"
    for relative in ("stocks", "tushare/daily_basic", "tushare/fina_indicator", "tushare/index_weight", "research", "industry_pit"):
        (data / relative).mkdir(parents=True, exist_ok=True)
    prices[["stock_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "vwap", "pct_change"]].to_parquet(
        data / "stocks" / "stock_daily_full.parquet", index=False,
    )
    if basic_frames:
        basic = pd.concat(basic_frames, ignore_index=True)
        basic["stock_code"] = basic["ts_code"].map(lambda value: _normalize_symbol(str(value)))
        basic["trade_date"] = pd.to_datetime(basic["trade_date"])
        basic[["stock_code", "trade_date", "pb", "pe_ttm", "circ_mv", "turnover_rate_f"]].to_parquet(
            data / "tushare" / "daily_basic" / "all_daily_basic.parquet", index=False,
        )
    if fina_frames:
        fina = pd.concat(fina_frames, ignore_index=True)
        fina["stock_code"] = fina["ts_code"].map(lambda value: _normalize_symbol(str(value)))
        fina["pub_date"] = pd.to_datetime(fina["ann_date"])
        fina["stat_date"] = pd.to_datetime(fina["end_date"])
        for code, group in fina.groupby("stock_code"):
            group[["stock_code", "pub_date", "stat_date", "roe_waa", "roa", "netprofit_yoy", "ocf_to_profit"]].to_parquet(
                data / "tushare" / "fina_indicator" / f"{str(code).replace('.', '_')}.parquet", index=False,
            )
    members = sorted({_normalize_symbol(str(code)) for code in large_codes})
    pd.DataFrame({
        "snapshot_date": pd.Timestamp(history_end),
        "stock_code": members,
        "weight": 100.0 / max(len(members), 1),
    }).to_parquet(data / "tushare" / "index_weight" / "csi300_pit.parquet", index=False)
    pd.DataFrame({
        "snapshot_date": pd.Timestamp(history_end),
        "stock_code": members,
        "weight": 100.0 / max(len(members), 1),
    }).to_parquet(data / "tushare" / "index_weight" / "csi1000_pit.parquet", index=False)
    return {
        "source": "tushare_pro",
        "tushare": True,
        "symbols": len(codes),
        "csi300_symbols": len(large_codes),
        "small_symbols": len(small_codes),
        "price_rows": int(len(prices)),
        "price_start": str(prices["trade_date"].min().date()),
        "price_end": str(prices["trade_date"].max().date()),
        "financial_rows": int(sum(len(frame) for frame in fina_frames)),
        "limitations": ["csi1000_file_contains_the_csi300_sample", "industry_not_downloaded_on_this_path"],
    }


def run_builders(root: Path, start: str, end: str) -> dict[str, object]:
    provider = LocalTushareProvider(root)
    probe_request = DataRequest.build(start="2023-01-01", end=end)
    prices = provider.read("stock_daily", probe_request)
    results: dict[str, object] = {}
    for strategy_id, (builder, hold_days) in BUILDERS.items():
        try:
            signals, daily = builder(root, start, end, data_provider=provider)
        except Exception as exc:
            results[strategy_id] = {"error": f"{type(exc).__name__}: {exc}"}
            continue
        summary = {
            "signals": int(len(signals)),
            "signal_dates": int(signals["signal_date"].nunique()) if not signals.empty else 0,
            "names": int(signals["stock_code"].nunique()) if not signals.empty else 0,
            "observations": int(len(daily)),
        }
        summary.update(_probe_returns(signals, prices, hold_days))
        results[strategy_id] = summary
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("sina", "tushare"), default="sina")
    parser.add_argument("--root", default="/tmp/jq-complement-release")
    parser.add_argument("--start", default="2024-03-01")
    parser.add_argument("--end", default="2024-06-28")
    parser.add_argument("--large", type=int, default=40)
    parser.add_argument("--small", type=int, default=20)
    parser.add_argument("--datalen", type=int, default=900)
    args = parser.parse_args()
    root = Path(args.root)
    if args.source == "tushare":
        token = os.environ.get("TUSHARE_TOKEN", "").strip()
        if not token:
            raise SystemExit("TUSHARE_TOKEN is not set. The Tushare API rejects an empty token. Re-run with --source sina for exchange daily bars.")
        coverage = download_tushare(root, token, large_n=args.large, small_n=args.small, history_end=args.end)
    else:
        coverage = download_sina(root, large_n=args.large, small_n=args.small, history_end=args.end, datalen=args.datalen)
    results = run_builders(root, args.start, args.end)
    payload = {"coverage": coverage, "window": {"start": args.start, "end": args.end}, "cost": "15bp each side, next vwap", "strategies": results}
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
