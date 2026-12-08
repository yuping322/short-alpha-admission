"""Research-only, chronological A-share event replay against the mounted SAA release."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from replay_minute_execution import equity_fee

START = pd.Timestamp("2023-04-03")
END = pd.Timestamp("2026-06-23")
SPLIT = pd.Timestamp("2025-01-02")
BASELINES = ("panic_rebound_v1", "pead_profit_gap_v1")
CAPITAL = 10_000_000
NAME_CAP = 0.05
GROSS_CAP = 0.50
COHORT_CAP = 0.25


def security(code: str) -> bool:
    return code.startswith(("sh.60", "sh.688", "sz.00", "sz.30"))


def read_folder(directory: Path, columns: list[str]) -> pd.DataFrame:
    frames = []
    for path in sorted(directory.glob("*_*.parquet")):
        if security(path.stem.replace("_", ".")):
            frames.append(pd.read_parquet(path, columns=columns))
    if not frames:
        return pd.DataFrame(columns=columns)
    return pd.concat([frame.dropna(axis=1, how="all") for frame in frames], ignore_index=True).reindex(columns=columns)


class Market:
    def __init__(self, root: Path):
        calendar = pd.read_parquet(root / "tushare/trade_cal/all.parquet")
        self.days = pd.DatetimeIndex(sorted(calendar.loc[
            calendar.is_open.eq(1) & calendar.trade_date.between("2023-01-01", END), "trade_date"
        ].unique()))
        self.codes = sorted({p.stem.replace("_", ".") for p in (root / "stocks").glob("*_*.parquet")
                             if security(p.stem.replace("_", "."))})
        self.ids = {code: j for j, code in enumerate(self.codes)}
        keys = ["open", "close", "low", "high", "amount", "ret", "up", "down", "ref", "adv",
                "relative_low", "dry", "r5", "scale", "cash_ref"]
        for key in keys:
            setattr(self, key, np.full((len(self.days), len(self.codes)), np.nan))
        basic = pd.read_parquet(root / "tushare/stock_basic/static.parquet").drop_duplicates("stock_code")
        listed = pd.to_datetime(basic.set_index("stock_code").list_date, errors="coerce")
        self.eligible = np.zeros(self.open.shape, dtype=bool)
        self.root = root
        for j, code in enumerate(self.codes):
            name = code.replace(".", "_") + ".parquet"
            bars = pd.read_parquet(root / "stocks" / name).drop_duplicates("trade_date").set_index("trade_date")
            d = bars.reindex(self.days)
            for key in ("open", "close", "low", "high"):
                getattr(self, key)[:, j] = d[key]
            self.amount[:, j] = d.amount * 1_000
            self.ret[:, j] = d["pct_change"] / 100
            lim_path = root / "tushare/stk_limit" / name
            if lim_path.is_file():
                limits = pd.read_parquet(lim_path).drop_duplicates("trade_date").set_index("trade_date").reindex(self.days)
                self.up[:, j] = limits.up_limit
                self.down[:, j] = limits.down_limit
            quoted = d.close.gt(0)
            previous = d.close.ffill().shift()
            implied = (d.close / (1 + d["pct_change"] / 100)).round(2)
            implied = implied.where(implied.gt(0), previous)
            link = (previous / implied).where(quoted).fillna(1.0)
            scale = link.cumprod()
            self.scale[:, j] = scale
            self.ref[:, j] = implied
            self.cash_ref[:, j] = (d.close * scale).ffill()
            adjusted = d.close * scale
            self.r5[:, j] = adjusted / adjusted.shift(5) - 1
            self.relative_low[:, j] = adjusted / adjusted.rolling(60, min_periods=50).min() - 1
            self.adv[:, j] = d.amount.rolling(20, min_periods=15).median() * 1_000
            self.dry[:, j] = d.amount.rolling(5).mean() / d.amount.rolling(60, min_periods=50).median()
            list_date = listed.get(code, pd.NaT)
            # For ordinary eligible stocks infer the board regime from the vendor limit band.
            # Excludes ST under the historical 5% main-board regime, bands missing, and new listings.
            width = (self.up[:, j] - self.down[:, j]) / (self.up[:, j] + self.down[:, j])
            standard = .20 if code.startswith(("sh.688", "sz.30")) else .10
            self.eligible[:, j] = (
                quoted.to_numpy() & (self.days >= list_date + pd.Timedelta(days=90))
                & (np.abs(width - standard) < .015) & (self.adv[:, j] >= 30_000_000)
                & (self.close[:, j] >= 3)
            )

    def add_asof(self, events: pd.DataFrame, date: str) -> pd.DataFrame:
        events = events.dropna(subset=[date]).copy()
        events["i"] = self.days.searchsorted(events[date], side="right") - 1
        events["j"] = events.stock_code.map(self.ids)
        events = events[events.i.ge(0) & events.i.lt(len(self.days) - 1) & events.j.notna()].copy()
        events["j"] = events.j.astype(int)
        i, j = events.i.to_numpy(), events.j.to_numpy()
        return events[self.eligible[i, j]].copy()


def earnings(market: Market) -> dict[str, pd.DataFrame]:
    ts = market.root / "tushare"
    forecast = read_folder(ts / "forecast", ["stock_code", "end_date", "ann_date", "p_change_min", "p_change_max"])
    express = read_folder(ts / "express", ["stock_code", "end_date", "ann_date"])
    reports = read_folder(ts / "fina_indicator", ["stock_code", "stat_date", "pub_date", "eps", "netprofit_yoy"])
    reports = reports.rename(columns={"stat_date": "end_date", "pub_date": "ann_date"})
    key = ["stock_code", "end_date"]
    for frame in (forecast, express, reports):
        frame["end_date"] = pd.to_datetime(frame.end_date).astype("datetime64[ns]")
        frame["ann_date"] = pd.to_datetime(frame.ann_date).astype("datetime64[ns]")
        frame.dropna(subset=key + ["ann_date"], inplace=True)
        frame.sort_values("ann_date", inplace=True)
    forecast = forecast.groupby(key + ["ann_date"], as_index=False).agg(
        p_change_min=("p_change_min", "min"), p_change_max=("p_change_max", "max"))
    # Collapse duplicate same-day indicator versions conservatively and keep first disclosure only.
    reports = reports.groupby(key + ["ann_date"], as_index=False).agg(
        eps=("eps", "min"), netprofit_yoy=("netprofit_yoy", "min")
    ).sort_values("ann_date").drop_duplicates(key)
    express = express.drop_duplicates(key).rename(columns={"ann_date": "express_date"})
    baseline = reports.rename(columns={"ann_date": "base_date", "eps": "base_eps", "netprofit_yoy": "base_growth"}).copy()
    baseline["end_date"] += pd.DateOffset(years=1)
    # 29 February can occur for fiscal year variants. Match the exact fiscal period after the shift.
    early_report = reports[key + ["ann_date"]].rename(columns={"ann_date": "report_date"})
    first = forecast.sort_values("ann_date").drop_duplicates(key).merge(baseline, on=key, how="left")
    first = first.merge(express, on=key, how="left").merge(early_report, on=key, how="left")
    same_day_or_later = (first.express_date.isna() | first.ann_date.lt(first.express_date))
    same_day_or_later &= first.report_date.isna() | first.ann_date.lt(first.report_date)
    first["score"] = first.p_change_min - first.base_growth
    qualified = (
        first.base_date.lt(first.ann_date) & first.base_eps.gt(0) & first.p_change_min.ge(50)
        & first.score.ge(35) & same_day_or_later
    )
    report = reports.merge(baseline, on=key, how="left").merge(express, on=key, how="left")
    latest = forecast.rename(columns={"ann_date": "forecast_date"}).sort_values("forecast_date")
    report = pd.merge_asof(report.sort_values("ann_date"), latest, by=key,
                           left_on="ann_date", right_on="forecast_date", allow_exact_matches=False)
    report["score"] = report.netprofit_yoy - report.p_change_max
    report_ok = (
        report.base_date.lt(report.ann_date) & report.base_eps.gt(0) & report.eps.gt(0)
        & report.netprofit_yoy.ge(25) & report.score.ge(20)
        & (report.express_date.isna() | report.ann_date.lt(report.express_date))
    )
    return {
        "forecast_gap": market.add_asof(first[qualified], "ann_date"),
        "report_beats_guidance_proxy": market.add_asof(report[report_ok], "ann_date"),
    }


def buybacks(market: Market) -> pd.DataFrame:
    ts = market.root / "tushare"
    rows = pd.read_parquet(ts / "repurchase/repurchase.parquet")
    rows = rows[rows.proc.eq("完成") & rows.end_date.le(rows.ann_date) & rows.amount.gt(0) & rows.vol.gt(0)].copy()
    rows["stock_code"] = rows.ts_code.str[-2:].str.lower() + "." + rows.ts_code.str[:6]
    rows = rows.sort_values("ann_date").drop_duplicates(["stock_code", "end_date", "amount", "vol"])
    rows = market.add_asof(rows, "ann_date")
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    implied = rows.amount / rows.vol / market.close[i, j]
    rows = rows[implied.between(.5, 1.5)].copy()
    return cash_event_filter(market, rows, .005)


def cash_event_filter(market: Market, rows: pd.DataFrame, threshold: float) -> pd.DataFrame:
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    rows = rows[(market.relative_low[i, j] <= .18) & (market.dry[i, j] <= .85)]
    parts = []
    for code, group in rows.groupby("stock_code"):
        path = market.root / "tushare/daily_basic" / (code.replace(".", "_") + ".parquet")
        if not path.is_file():
            continue
        cap = pd.read_parquet(path, columns=["trade_date", "circ_mv"]).drop_duplicates("trade_date").set_index("trade_date")
        group = group.copy()
        group["score"] = group.amount.to_numpy() / (10_000 * cap.circ_mv.reindex(market.days[group.i]).to_numpy())
        parts.append(group)
    if not parts:
        return rows.assign(score=np.nan).iloc[:0]
    result = pd.concat(parts)
    return result[result.score.ge(threshold)]


def read_release(directory: Path, dataset: str) -> pd.DataFrame:
    paths = sorted(directory.glob(f"{dataset}_*.parquet"))
    if not paths:
        raise FileNotFoundError(f"{dataset} parquet partitions missing in {directory}")
    rows = pd.concat([pd.read_parquet(path).dropna(axis=1, how="all") for path in paths], ignore_index=True)
    rows["stock_code"] = rows.ts_code.str[-2:].str.lower() + "." + rows.ts_code.str[:6]
    return rows


def shareholder_buys(market: Market, release: Path) -> pd.DataFrame:
    rows = read_release(release, "stk_holdertrade")
    for key in ("ann_date", "begin_date", "close_date"):
        rows[key] = pd.to_datetime(rows[key], format="%Y%m%d", errors="coerce")
    rows = rows[rows.in_de.eq("IN") & rows.change_vol.gt(0) & rows.avg_price.gt(0)
                & rows.begin_date.le(rows.close_date) & rows.close_date.le(rows.ann_date)].copy()
    rows = rows.sort_values("ann_date").drop_duplicates(
        ["stock_code", "holder_name", "begin_date", "close_date", "change_vol", "avg_price"]
    )
    rows["amount"] = rows.change_vol * rows.avg_price
    rows = market.add_asof(rows, "ann_date")
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    rows = rows[(rows.avg_price / market.close[i, j]).between(.5, 1.5)]
    amounts = rows.groupby(["stock_code", "ann_date", "i", "j"], as_index=False).amount.sum()
    return cash_event_filter(market, amounts, .0025)


def official_earnings(market: Market, release: Path) -> dict[str, pd.DataFrame]:
    forecast = read_folder(market.root / "tushare/forecast", ["stock_code", "end_date", "ann_date", "p_change_max"])
    report = read_release(release, "income_vip")
    if any(release.glob("income_original_*.parquet")):
        report = pd.concat([report, read_release(release, "income_original")], ignore_index=True)
    report = report.rename(columns={"n_income_attr_p": "profit"})
    flash = read_release(release, "express_vip").rename(columns={"n_income": "profit"})
    comparable = read_release(release, "express_comparable")
    join_key = ["stock_code", "ann_date", "end_date"]
    comparable = comparable.reindex(columns=join_key + ["yoy_dedu_np"]).groupby(join_key, as_index=False).yoy_dedu_np.min()
    flash = flash.merge(comparable, on=join_key, how="left")
    keys = ["stock_code", "end_date"]
    for frame in (forecast, report, flash):
        for column in ("end_date", "ann_date"):
            frame[column] = pd.to_datetime(frame[column], errors="coerce").astype("datetime64[ns]")
    report["vendor_ann_date"] = report.ann_date
    report["f_ann_date"] = pd.to_datetime(report.f_ann_date, format="%Y%m%d", errors="coerce").astype("datetime64[ns]")
    report = report[report.report_type.astype(str).isin(["1", "5"]) & report.f_ann_date.notna() & report.ann_date.notna()].copy()
    report["original"] = report.report_type.eq("5")
    report["ann_date"] = report[["ann_date", "f_ann_date"]].max(axis=1).astype("datetime64[ns]")
    for frame in (report, flash):
        frame.loc[frame.ann_date.lt(frame.end_date), "ann_date"] = pd.NaT
    report = (report.dropna(subset=keys + ["ann_date", "profit"])
              .sort_values(["ann_date", "original", "profit"], ascending=[True, False, True]).drop_duplicates(keys))
    flash = (flash.dropna(subset=keys + ["ann_date", "profit"]).sort_values(["ann_date", "profit"])
             .drop_duplicates(keys))
    baseline = report[keys + ["ann_date", "profit"]].rename(columns={"ann_date": "prior_date", "profit": "prior_profit"}).copy()
    baseline["end_date"] += pd.DateOffset(years=1)
    earlier_report = report[keys + ["ann_date"]].rename(columns={"ann_date": "report_date"})
    earlier_flash = flash[keys + ["ann_date"]].rename(columns={"ann_date": "flash_date"})
    guidance = forecast.dropna(subset=keys + ["ann_date"]).groupby(keys + ["ann_date"], as_index=False).p_change_max.max()
    guidance = guidance.rename(columns={"ann_date": "forecast_date"}).sort_values("forecast_date")
    results = {}
    for name, component, earlier in (("flash_beats_guidance", flash, earlier_report),
                                     ("filing_beats_guidance", report, earlier_flash)):
        component = component.merge(baseline, on=keys, how="left").merge(earlier, on=keys, how="left")
        other_date = component[earlier.columns[-1]]
        component = component[other_date.isna() | component.ann_date.lt(other_date)]
        eligible = component.prior_date.lt(component.ann_date) & component.prior_profit.gt(0) & component.profit.gt(0)
        component = pd.merge_asof(component[eligible].sort_values("ann_date"), guidance, by=keys,
                                  left_on="ann_date", right_on="forecast_date", allow_exact_matches=False)
        if name == "flash_beats_guidance":
            comparable_prior = (component.yoy_net_profit / component.prior_profit).between(.95, 1.05)
            fallback = 100 * (component.profit / component.yoy_net_profit.where(comparable_prior) - 1)
            component["growth_pct"] = component.yoy_dedu_np.fillna(fallback)
        else:
            component["growth_pct"] = 100 * (component.profit / component.prior_profit - 1)
        component["score"] = component.growth_pct - component.p_change_max
        results[name] = market.add_asof(component[component.growth_pct.ge(25) & component.score.ge(20)], "ann_date")
    return results


def panic(market: Market) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    quoted = np.isfinite(market.ret) & (market.amount > 0)
    has_limits = quoted & np.isfinite(market.down) & (market.down > 0)
    falling = (quoted & (market.ret < 0)).sum(axis=1)
    rising = (quoted & (market.ret > 0)).sum(axis=1)
    locked = (has_limits & (market.close <= market.down + .005)).sum(axis=1)
    n = quoted.sum(axis=1)
    coverage = has_limits.sum(axis=1) / np.maximum(n, 1)
    ratio = rising / np.maximum(falling, 1)
    hs300 = pd.read_parquet(market.root / "benchmark/benchmark_hs300.parquet").set_index("trade_date").close
    index_r5 = hs300.sort_index().pct_change(5, fill_method=None).reindex(market.days)
    pcr = pd.read_parquet(market.root / "cross_asset/option_pcr.parquet")
    pcr = pcr[pcr.option_symbol.astype(str).eq("510050")].set_index("trade_date").pcr_volume.reindex(market.days)
    high_pcr = pcr.shift(1).rolling(120, min_periods=60).quantile(.90)
    ice = (coverage >= .95) & (ratio <= .30) & (locked >= np.maximum(25, n * .01)) & (index_r5 <= -.03)
    audit = pd.DataFrame({"trade_date": market.days, "quoted": n, "limit_coverage": coverage,
                          "up_down_ratio": ratio, "limit_down_count": locked, "index_r5": index_r5.to_numpy(),
                          "pcr": pcr.to_numpy(), "pcr_q90_lagged": high_pcr.to_numpy(), "ice": ice.to_numpy()})
    results = {}
    for name, mask in (("panic_ice_pcr", ice & pcr.ge(high_pcr)), ("panic_ice_no_pcr", ice)):
        picks = []
        for i in np.flatnonzero(mask.to_numpy()):
            js = np.flatnonzero(market.eligible[i] & (market.r5[i] <= -.08)
                                & (market.close[i] > market.down[i] + .005))
            picks.extend((i, j, -market.r5[i, j]) for j in js)
        results[name] = pd.DataFrame(picks, columns=["i", "j", "score"])
    return results, audit


def index_additions(market: Market, path: Path) -> pd.DataFrame:
    rows = pd.read_csv(path, parse_dates=["ann_date", "effective_date"])
    if not rows.ann_date.lt(rows.effective_date).all():
        raise ValueError("index announcement must precede effective date")
    rows = market.add_asof(rows.drop_duplicates(["stock_code", "ann_date"]), "ann_date")
    rows["score"] = market.adv[rows.i, rows.j]
    return rows


@dataclass
class Lot:
    j: int
    entry: int
    shares: int
    scale: float
    debit: float
    value: float


def replay(market: Market, signals: pd.DataFrame, hold: int, start: pd.Timestamp, end: pd.Timestamp,
           slip_bps: float, *, entry_allowed: np.ndarray | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    start_i, end_i = market.days.searchsorted(start), market.days.searchsorted(end, side="right") - 1
    prequalified = signals.sort_values(["i", "score", "j"], ascending=[True, False, True])
    orders = {i + 1: g.j.drop_duplicates().head(10).to_list()
              for i, g in prequalified.groupby("i") if start_i <= i + 1 <= end_i - hold}
    cash, prev_nav = CAPITAL, CAPITAL
    active: dict[int, Lot] = {}
    ledger, daily = [], []
    slip = slip_bps / 10_000
    for i in range(start_i, end_i + 1):
        date = market.days[i]
        bought = sold = 0.0
        requested = len(orders.get(i, []))
        fills, exits = 0, 0
        for j, lot in list(active.items()):
            open_price = market.open[i, j]
            if i < lot.entry + hold or not (open_price > market.down[i, j] + .005):
                continue
            adjusted = lot.shares * open_price * market.scale[i, j] / lot.scale
            gross = adjusted * (1 - slip)
            net = gross - equity_fee(gross, "sell", date)
            cash += net
            sold += gross
            exits += 1
            ledger.append((market.codes[j], market.days[lot.entry], date, i - lot.entry, lot.debit, net))
            del active[j]
        open_gross = sum(
            lot.shares * market.open[i, j] * market.scale[i, j] / lot.scale
            if np.isfinite(market.open[i, j]) else lot.value for j, lot in active.items()
        )
        open_nav = cash + open_gross
        cohort = open_nav * COHORT_CAP
        candidates = orders.get(i, [])
        for j in candidates:
            price = market.open[i, j]
            # Both sides of the open band are excluded on buys to avoid filling into a locked market.
            if j in active or not (market.down[i, j] + .005 < price < market.up[i, j] - .005):
                continue
            if entry_allowed is not None and not entry_allowed[i, j]:
                continue
            fill = price * (1 + slip)
            if fill >= market.up[i, j]:
                continue
            target = min(open_nav * NAME_CAP, open_nav * COHORT_CAP / len(candidates), cash, cohort,
                         open_nav * GROSS_CAP - open_gross, market.adv[i - 1, j] * .005)
            if target <= 0:
                continue
            minimum = 200 if market.codes[j].startswith("sh.688") else 100
            shares = int(target / fill)
            if minimum == 100:
                shares = shares // 100 * 100
            if shares < minimum:
                continue
            gross = shares * fill
            debit = gross + equity_fee(gross, "buy", date)
            if debit > min(cash, open_nav * NAME_CAP):
                continue
            cash -= debit
            cohort -= gross
            open_gross += gross
            bought += gross
            fills += 1
            active[j] = Lot(j, i, shares, market.scale[i, j], debit, gross)
        for j, lot in active.items():
            lot.value = lot.shares * market.cash_ref[i, j] / lot.scale
        exposure = sum(lot.value for lot in active.values())
        nav = cash + exposure
        daily.append((date, nav, nav / prev_nav - 1, bought, sold, requested, fills, exits, len(active),
                      exposure / nav, max((lot.value / nav for lot in active.values()), default=0.0)))
        prev_nav = nav
    columns = ["trade_date", "nav", "net_return", "bought", "sold", "requested", "fills", "exits", "open_positions",
               "gross_weight", "max_name_weight"]
    trades = ["stock_code", "entry", "exit", "hold_days", "debit", "proceeds"]
    return pd.DataFrame(daily, columns=columns), pd.DataFrame(ledger, columns=trades)


def stats(daily: pd.DataFrame, trades: pd.DataFrame, baselines: pd.DataFrame, benchmark_open: pd.Series) -> dict:
    pnl = trades.proceeds - trades.debit
    returns = pnl / trades.debit
    market_return = trades.exit.map(benchmark_open) / trades.entry.map(benchmark_open) - 1
    cohort = trades.assign(pnl=pnl, count=1, win=pnl.gt(0)).groupby("entry")["pnl"].sum()
    monthly = trades.assign(count=1, win=pnl.gt(0)).groupby(trades.entry.dt.to_period("M"))[["count", "win"]].sum() if len(trades) else pd.DataFrame()
    ci = (np.nan, np.nan)
    excess_ci = (np.nan, np.nan)
    if len(monthly) >= 4:
        draws = np.random.default_rng(1207).integers(len(monthly), size=(3000, len(monthly)))
        samples = monthly.to_numpy()[draws].sum(axis=1)
        ci = tuple(np.quantile(samples[:, 1] / samples[:, 0], [.025, .975]))
        monthly_excess = (returns - market_return).groupby(trades.entry.dt.to_period("M")).agg(["count", "sum"])
        samples = monthly_excess.to_numpy()[draws].sum(axis=1)
        if np.all(samples[:, 0] > 0):
            excess_ci = tuple(np.quantile(samples[:, 1] / samples[:, 0], [.025, .975]))
    nav = np.r_[CAPITAL, daily.nav.to_numpy()]
    corr = daily.set_index("trade_date").net_return.to_frame("candidate").join(baselines, how="inner")
    return {
        "days": len(daily), "open_days": int(daily.fills.gt(0).sum()),
        "open_rate": daily.fills.gt(0).mean(), "signal_days": int(daily.requested.gt(0).sum()),
        "requested": daily.requested.sum(), "filled": daily.fills.sum(), "closed": len(trades),
        "cohort_win_rate": cohort.gt(0).mean(), "win_rate": pnl.gt(0).mean(),
        "win_ci_low": ci[0], "win_ci_high": ci[1],
        "payoff": returns[returns > 0].mean() / -returns[returns < 0].mean(),
        "mean_trade_ret": returns.mean(), "mean_trade_market_excess": (returns - market_return).mean(),
        "market_excess_ci_low": excess_ci[0], "market_excess_ci_high": excess_ci[1],
        "cagr": (nav[-1] / CAPITAL) ** (252 / len(daily)) - 1,
        "max_drawdown": (nav / np.maximum.accumulate(nav) - 1).min(),
        "gross_weight_mean": daily.gross_weight.mean(), "max_mtm_name_weight": daily.max_name_weight.max(),
        "end_open": int(daily.open_positions.iloc[-1]),
        "exit_lag_over_15": int(trades.hold_days.gt(15).sum()),
        **{f"corr_{b}": corr.candidate.corr(corr[b]) if corr.candidate.std() > 0 and corr[b].std() > 0 else np.nan
           for b in BASELINES},
        "correlation_sessions": len(corr),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--index-events", type=Path)
    parser.add_argument("--event-release", type=Path, help="Tushare flash, filing and shareholder-trade parquet partitions")
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    opts.out.mkdir(parents=True, exist_ok=True)
    market = Market(opts.data)
    baseline = pd.read_parquet(opts.baseline)
    baseline = baseline[baseline.strategy_id.isin(BASELINES)].pivot(index="trade_date", columns="strategy_id", values="net_return")
    benchmark_open = pd.read_parquet(opts.data / "benchmark/benchmark_csi1000.parquet").set_index("trade_date").open
    signals = earnings(market)
    signals["buyback_completed_low_dry"] = buybacks(market)
    if opts.event_release:
        signals.update(official_earnings(market, opts.event_release))
        signals["shareholder_buys_low_dry"] = shareholder_buys(market, opts.event_release)
    panic_signals, audit = panic(market)
    signals.update(panic_signals)
    if opts.index_events:
        signals["index_additions_announcement"] = index_additions(market, opts.index_events)
    audit.to_csv(opts.out / "breadth_audit.csv", index=False)
    rows = []
    for strategy, frame in signals.items():
        hold = {"forecast_gap": 7, "report_beats_guidance_proxy": 7, "buyback_completed_low_dry": 10,
                "panic_ice_pcr": 4, "panic_ice_no_pcr": 4, "index_additions_announcement": 7,
                "flash_beats_guidance": 7, "filing_beats_guidance": 7, "shareholder_buys_low_dry": 10}[strategy]
        frame.to_csv(opts.out / f"{strategy}_signals.csv", index=False)
        for label, start, end in (("full", START, END), ("early", START, SPLIT - pd.Timedelta(days=1)),
                                  ("late", SPLIT, END)):
            for slip in (10, 25):
                daily, trades = replay(market, frame, hold, start, end, slip)
                daily.to_csv(opts.out / f"{strategy}_{label}_{slip}_nav.csv", index=False)
                trades.to_csv(opts.out / f"{strategy}_{label}_{slip}_trades.csv", index=False)
                rows.append({"strategy": strategy, "period": label, "slip_bps": slip, "hold": hold,
                             **stats(daily, trades, baseline, benchmark_open)})
        print(f"{strategy}: {len(frame)} stock-day signals", flush=True)
    pd.DataFrame(rows).to_csv(opts.out / "event_comparison.csv", index=False)


if __name__ == "__main__":
    main()
