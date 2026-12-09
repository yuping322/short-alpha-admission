"""Additional A-share event and liquidity-shock hypotheses for SAA."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from replay_event_snipers import BASELINES, replay, security, stats

from short_alpha_admission_extensions.research.open_flush import open_flush_mask

WARMUP = "2022-12-01"
START = pd.Timestamp("2023-04-03")
END = pd.Timestamp("2026-12-07")
WINDOWS = {
    "full": (START, END),
    "early": (START, pd.Timestamp("2024-12-31")),
    "middle": (pd.Timestamp("2025-01-02"), pd.Timestamp("2026-06-23")),
    "recent": (pd.Timestamp("2026-06-24"), END),
}
HOLDS = {
    "limit_down_reclaim": 4, "idiosyncratic_open_flush": 4, "compressed_volume_breakout": 7,
    "suspension_reopen_absorption": 5, "cash_ex_date_reclaim": 5, "unlock_supply_absorption": 5,
    "institutional_block_discount": 5, "institutional_block_premium": 5,
}


def codes(series: pd.Series) -> pd.Series:
    return series.str[-2:].str.lower() + "." + series.str[:6]


def dates(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, format="%Y%m%d", errors="raise").astype("datetime64[ns]")


class RawMarket:
    """Daily grid with unadjusted execution prices and historical ST and halt status."""

    def __init__(self, raw: Path, data: Path):
        calendar = pd.read_parquet(data / "tushare/trade_cal/all.parquet")
        opened = calendar.is_open.eq(1) & calendar.trade_date.between(WARMUP, END)
        self.days = pd.DatetimeIndex(sorted(calendar.loc[opened, "trade_date"].unique()))
        first = self.days[0].strftime("%Y%m%d")
        last = self.days[-1].strftime("%Y%m%d")
        files = sorted(p for p in (raw / "daily").glob("*.parquet") if first <= p.stem <= last)
        if [p.stem for p in files] != list(self.days.strftime("%Y%m%d")):
            raise ValueError("Missing daily market slices")
        _symbols = set()
        for path in files:
            _symbols.update(pd.read_parquet(path, columns=["ts_code"]).ts_code)
        universe = codes(pd.Series(sorted(_symbols)))
        universe = universe[universe.map(security)]
        self.codes = sorted(universe.unique())
        self.ids = {ticker: j for j, ticker in enumerate(self.codes)}
        shape = (len(self.days), len(self.codes))
        names = ("open", "high", "low", "close", "ref", "amount", "up", "down")
        for name in names:
            setattr(self, name, np.full(shape, np.nan))
        self.st = np.zeros(shape, dtype=bool)
        self.resumed = np.zeros(shape, dtype=bool)
        for i, file in enumerate(files):
            raw_day = pd.read_parquet(file)
            if not raw_day.trade_date.eq(file.stem).all():
                raise ValueError(f"daily slice date mismatch {file}")
            raw_day = self.indexed(raw_day)
            day, js = raw_day.index, raw_day.index.to_numpy()
            for key in ("open", "high", "low", "close"):
                getattr(self, key)[i, js] = raw_day[key].to_numpy()
            self.ref[i, js] = raw_day.pre_close
            self.amount[i, js] = raw_day.amount * 1_000
            limits = self.indexed(pd.read_parquet(raw / "stk_limit" / file.name))
            self.up[i, limits.index] = limits.up_limit
            self.down[i, limits.index] = limits.down_limit
            st = self.indexed(pd.read_parquet(raw / "stock_st" / file.name))
            self.st[i, st.index] = True
            halts = pd.read_parquet(raw / "suspend_d" / file.name)
            # A halt beginning at the open blocks the daily open fill model.
            resumed = self.indexed(halts[halts.suspend_type.eq("R")].drop_duplicates("ts_code"))
            self.resumed[i, resumed.index] = True
            at_open = halts.suspend_timing.fillna("").astype(str).str.match(r"^$|^(?:09:30|9:30)")
            halts = self.indexed(halts[halts.suspend_type.eq("S") & at_open].drop_duplicates("ts_code"))
            self.open[i, day.intersection(halts.index)] = np.nan
        self.ret = self.close / np.where(self.ref > 0, self.ref, np.nan) - 1
        self.fresh = np.isfinite(self.close) & (self.amount > 0)
        previous_close = pd.DataFrame(self.close).ffill().shift().to_numpy()
        link = previous_close / np.where(self.ref > 0, self.ref, np.nan)
        self.scale = np.cumprod(np.where(np.isfinite(link) & (link > 0), link, 1), axis=0)
        adjusted = pd.DataFrame(self.close * self.scale)
        self.cash_ref = adjusted.ffill().to_numpy()
        amount = pd.DataFrame(self.amount)
        self.adv = amount.rolling(20, min_periods=15).median().to_numpy()
        self.prior_adv = amount.shift().rolling(20, min_periods=15).median().to_numpy()
        self.quote_count = pd.DataFrame(self.fresh).rolling(60, min_periods=1).sum().to_numpy()
        self.r5 = adjusted.pct_change(5, fill_method=None).to_numpy()
        self.prior_high = adjusted.shift().rolling(20, min_periods=18).max().to_numpy()
        range_pct = pd.DataFrame((self.high - self.low) / np.where(self.ref > 0, self.ref, np.nan)).shift()
        self.compression = (range_pct.rolling(5).mean() / range_pct.rolling(20, min_periods=18).mean()).to_numpy()
        self.entry_allowed = (~self.st & np.isfinite(self.down) & np.isfinite(self.up)
                              & (self.down > 0) & (self.up > self.down))
        self.eligible = (self.fresh & self.entry_allowed & (self.quote_count >= 45)
                         & (self.close >= 3) & (self.prior_adv >= 30_000_000))

    def indexed(self, frame: pd.DataFrame) -> pd.DataFrame:
        frame = frame.drop_duplicates()
        frame = frame.assign(j=codes(frame.ts_code).map(self.ids))
        frame = frame[frame.j.notna()].copy()
        frame["j"] = frame.j.astype(int)
        return frame.set_index("j", verify_integrity=True)

    def attach(self, rows: pd.DataFrame, day_column: str) -> pd.DataFrame:
        rows = rows.copy()
        rows["i"] = self.days.get_indexer(rows[day_column])
        rows["j"] = rows.stock_code.map(self.ids)
        rows = rows[rows.i.ge(0) & rows.j.notna()].copy()
        rows["j"] = rows.j.astype(int)
        return rows


def grid_signals(mask: np.ndarray, score: np.ndarray) -> pd.DataFrame:
    i, j = np.nonzero(mask & np.isfinite(score))
    return pd.DataFrame({"i": i, "j": j, "score": score[i, j]})


def price_events(m: RawMarket) -> dict[str, pd.DataFrame]:
    volume_surge = m.amount / np.where(m.prior_adv > 0, m.prior_adv, np.nan)
    intraday_range = m.high - m.low
    close_rank = (m.close - m.low) / np.where(intraday_range > 0, intraday_range, np.nan)
    gap = m.open / np.where(m.ref > 0, m.ref, np.nan) - 1
    day_recovery = m.close / np.where(m.open > 0, m.open, np.nan) - 1
    breadth = (m.ret > 0).sum(axis=1) / np.maximum(m.fresh.sum(axis=1), 1)
    rel_recovery = day_recovery - np.nanmedian(day_recovery, axis=1)[:, None]
    prev_close = pd.DataFrame(m.close).shift(6).to_numpy()
    prev_close = np.where(prev_close > 0, prev_close, np.nan)
    stable_code = pd.DataFrame(m.fresh).shift().rolling(6).sum().to_numpy() == 1
    clear_floor = m.eligible & (m.close > m.down + .01)
    downlimit = clear_floor & (m.low <= m.down + .005) & (m.ret >= -.055) & (close_rank >= .75) & (volume_surge >= 1.5)
    prior_return = np.vstack([np.full_like(m.r5[:1], np.nan), m.r5[:-1]])
    flush = open_flush_mask(clear_floor, gap, rel_recovery, close_rank, prior_return, volume_surge, breadth)
    breakout = (m.eligible & (m.ret >= .058) & (m.close < m.up - .01) & (close_rank >= .85)
                & (m.close * m.scale > m.prior_high) & (m.compression <= .65)
                & (volume_surge >= 2.5) & (breadth[:, None] <= .65))
    reopen = (clear_floor & m.resumed & stable_code & np.isfinite(prev_close) & (m.ret >= .025) & (close_rank >= .75)
              & (m.close < m.up - .01) & (volume_surge >= 1.5))
    return {
        "limit_down_reclaim": grid_signals(downlimit, rel_recovery),
        "idiosyncratic_open_flush": grid_signals(flush, rel_recovery),
        "compressed_volume_breakout": grid_signals(breakout, m.ret * volume_surge),
        "suspension_reopen_absorption": grid_signals(reopen, m.ret * close_rank),
    }


def dividends(m: RawMarket, data: Path, sources: Path) -> pd.DataFrame:
    parts = []
    selected = ["stock_code", "ex_date", "cash_div_tax", "stk_div"]
    for path in sorted((data / "tushare/dividend").glob("*_*.parquet")):
        if path.stem.replace("_", ".") not in m.ids:
            continue
        rows = pd.read_parquet(path, columns=selected)
        parts.append(rows[rows.ex_date.between(m.days[0], m.days[-1]) & rows.cash_div_tax.gt(0)
                          & rows.stk_div.fillna(0).eq(0)])
    cutoff = WINDOWS["recent"][0]
    recent = pd.read_parquet(sources / "dividend_recent.parquet")
    recent["stock_code"] = codes(recent.ts_code)
    recent["ex_date"] = dates(recent.ex_date)
    recent["imp_ann_date"] = dates(recent.imp_ann_date)
    recent = recent[recent.div_proc.eq("实施") & recent.imp_ann_date.le(recent.ex_date)
                    & recent.cash_div_tax.gt(0) & recent.stk_div.fillna(0).eq(0)]
    archival = pd.concat(parts, ignore_index=True)
    rows = pd.concat([archival[archival.ex_date.lt(cutoff)], recent[selected]], ignore_index=True).drop_duplicates()
    rows = rows.groupby(["stock_code", "ex_date"], as_index=False).cash_div_tax.sum()
    rows = m.attach(rows, "ex_date")
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    previous_close = m.close[i - 1, j]
    exchange_drop = previous_close - m.ref[i, j]
    vendor_yield = rows.cash_div_tax.to_numpy() / previous_close
    consistent = np.abs(exchange_drop - rows.cash_div_tax.to_numpy()) <= .03
    chosen = (i > 0) & consistent & m.eligible[i, j] & (vendor_yield >= .025) & (m.ret[i, j] >= .012)
    return rows.assign(score=m.ret[i, j] + vendor_yield)[chosen]


def read_months(root: Path, endpoint: str, day_column: str) -> pd.DataFrame:
    pieces = []
    for month in pd.period_range(WARMUP, END, freq="M"):
        path = root / f"{endpoint}_{month.strftime('%Y%m')}.parquet"
        rows = pd.read_parquet(path)
        rows[day_column] = dates(rows[day_column])
        if not rows[day_column].dt.to_period("M").eq(month).all():
            raise ValueError(f"{path} contains dates outside its month")
        pieces.append(rows)
    result = pd.concat(pieces, ignore_index=True).drop_duplicates()
    result["stock_code"] = codes(result.ts_code)
    return result


def unlocks(m: RawMarket, sources: Path) -> pd.DataFrame:
    frames = []
    for month in pd.period_range(WARMUP, END, freq="M"):
        frame = pd.read_parquet(sources / f"em_unlock_{month.strftime('%Y%m')}.parquet")
        frame["float_date"] = pd.to_datetime(frame.FREE_DATE).dt.normalize()
        if not frame.float_date.dt.to_period("M").eq(month).all():
            raise ValueError(f"unlock release contains dates outside {month}")
        frames.append(frame)
    rows = pd.concat(frames, ignore_index=True).drop_duplicates()
    rows["stock_code"] = codes(rows.SECUCODE)
    rows["update_date"] = pd.to_datetime(rows.EUTIME, errors="coerce").dt.normalize()
    rows = rows[rows.update_date.lt(rows.float_date) & rows.TOTAL_RATIO.gt(0) & rows.CURRENT_FREE_SHARES.gt(0)
                & rows.FREE_SHARES_TYPE.notna() & ~rows.FREE_SHARES_TYPE.str.contains("股权激励|员工持股", na=False)]
    rows = rows.sort_values("update_date").drop_duplicates(["stock_code", "float_date", "FREE_SHARES_TYPE"], keep="last")
    rows["float_ratio"] = rows.TOTAL_RATIO * 100
    rows = rows.groupby(["stock_code", "float_date"], as_index=False).agg(
        float_ratio=("float_ratio", "sum"), last_source_update=("update_date", "max"))
    rows = m.attach(rows, "float_date")
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    pre_drop = m.r5[i - 1, j] <= -.035
    ok = (i > 0) & m.eligible[i, j] & pre_drop & rows.float_ratio.between(1, 15) & (m.ret[i, j] >= .02)
    return rows.assign(score=m.ret[i, j] - m.r5[i - 1, j])[ok]


def blocks(m: RawMarket, sources: Path) -> dict[str, pd.DataFrame]:
    rows = read_months(sources, "block_trade", "trade_date")
    rows = rows[rows.vol.gt(0) & rows.price.gt(0) & rows.amount.gt(0)].copy()
    rows = m.attach(rows, "trade_date")
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    price_ratio = rows.amount / (rows.price * rows.vol)
    # Vendor amount uses CNY10k, confirmed by price × volume (10k shares).
    rows = rows[m.eligible[i, j] & price_ratio.between(.995, 1.005)].copy()
    rows["amount_cny"] = rows.amount * 10_000
    rows["discount_notional"] = (rows.price / m.close[rows.i, rows.j] - 1) * rows.amount_cny
    rows["inst_buy"] = rows.amount_cny.where(rows.buyer.eq("机构专用"), 0)
    rows["inst_sell"] = rows.amount_cny.where(rows.seller.eq("机构专用"), 0)
    rows = rows.groupby(["i", "j", "stock_code", "trade_date"], as_index=False).agg(
        amount_cny=("amount_cny", "sum"), discount_notional=("discount_notional", "sum"),
        inst_buy=("inst_buy", "sum"), inst_sell=("inst_sell", "sum"))
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    rows["discount"] = rows.discount_notional / rows.amount_cny
    rows["score"] = (rows.inst_buy - rows.inst_sell) / m.prior_adv[i, j]
    base = rows.amount_cny.ge(10_000_000) & rows.score.ge(.08) & (m.ret[i, j] >= -.025)
    return {
        "institutional_block_discount": rows[base & rows.discount.between(-.07, -.02)],
        "institutional_block_premium": rows[base & rows.discount.gt(.002) & rows.discount.le(.06)],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path("data"))
    ap.add_argument("--raw", type=Path, required=True)
    ap.add_argument("--sources", type=Path, required=True)
    ap.add_argument("--skip-unlocks", action="store_true", help="exclude the unlock hypothesis if the source is incomplete")
    ap.add_argument("--baseline", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    opts = ap.parse_args()
    opts.out.mkdir(parents=True, exist_ok=True)
    market = RawMarket(opts.raw, opts.data)
    baselines = pd.read_parquet(opts.baseline)
    baselines = baselines[baselines.strategy_id.isin(BASELINES)].pivot(index="trade_date", columns="strategy_id", values="net_return")
    prefix = pd.read_parquet(opts.data / "benchmark/benchmark_csi1000.parquet", columns=["trade_date", "open"])
    tail = pd.read_parquet(opts.raw / "index_daily/000852.SH_ref.parquet", columns=["trade_date", "open"])
    tail["trade_date"] = dates(tail.trade_date)
    benchmark = pd.concat([prefix, tail], ignore_index=True).drop_duplicates("trade_date", keep="last").set_index("trade_date").open
    if benchmark.reindex(market.days[market.days >= START]).isna().any():
        raise ValueError("Missing benchmark sessions")
    signals = price_events(market)
    signals["cash_ex_date_reclaim"] = dividends(market, opts.data, opts.sources)
    if not opts.skip_unlocks:
        signals["unlock_supply_absorption"] = unlocks(market, opts.sources)
    signals.update(blocks(market, opts.sources))
    factors = []
    for name, signal in signals.items():
        print(name, len(signal), flush=True)
        signal = signal.assign(signal_date=market.days[signal.i], stock_code=np.array(market.codes)[signal.j])
        signal.to_csv(opts.out / f"{name}_signals.csv", index=False)
        for period, (start, end) in WINDOWS.items():
            for slip in (10, 25):
                daily, trades = replay(market, signal, HOLDS[name], start, end, slip, entry_allowed=market.entry_allowed)
                stem = f"{name}_{period}_{slip}"
                daily.to_csv(opts.out / f"{stem}_nav.csv", index=False)
                trades.to_csv(opts.out / f"{stem}_trades.csv", index=False)
                factors.append({"strategy": name, "period": period, "slip_bps": slip,
                                "hold_days": HOLDS[name], **stats(daily, trades, baselines, benchmark)})
    pd.DataFrame(factors).to_csv(opts.out / "comparison.csv", index=False)
    timing_sensitivity(market, signals["idiosyncratic_open_flush"], baselines, benchmark).to_csv(
        opts.out / "open_flush_timing.csv", index=False
    )


def timing_sensitivity(market: RawMarket, signals: pd.DataFrame, baseline: pd.DataFrame,
                       benchmark: pd.Series) -> pd.DataFrame:
    rows = []
    for label, delay, hold in (("next_open_4d", 0, 4), ("second_open_4d", 1, 4), ("next_open_7d", 0, 7)):
        adjusted = signals.assign(i=signals.i + delay)
        for period, (start, end) in WINDOWS.items():
            for slip in (10, 25):
                nav, trades = replay(market, adjusted, hold, start, end, slip, entry_allowed=market.entry_allowed)
                rows.append({"timing": label, "period": period, "slip_bps": slip,
                             **stats(nav, trades, baseline, benchmark)})
    return pd.DataFrame(rows)


if __name__ == "__main__":
    main()
