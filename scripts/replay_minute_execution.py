"""Research replay for A-share intraday execution and inventory overlays."""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def equity_fee(notional: float, side: str, date: pd.Timestamp, commission_bps: float = 2.5,
               minimum: float = 5.0) -> float:
    if notional <= 0:
        return 0.0
    stamp = (0.0005 if date >= pd.Timestamp("2023-08-28") else 0.001) if side == "sell" else 0.0
    transfer = 0.00001 if date >= pd.Timestamp("2022-04-29") else 0.00002
    return max(minimum, commission_bps / 10_000 * notional) + notional * (stamp + transfer)


SLOTS = pd.Index([
    *pd.date_range("2000-01-01 09:35", "2000-01-01 11:30", freq="5min").strftime("%H:%M"),
    *pd.date_range("2000-01-01 13:05", "2000-01-01 15:00", freq="5min").strftime("%H:%M"),
])
CASES = ("urgent", "twap_5m", "curve_30m", "curve_60m")


def lot_floor(shares: float, lot: int) -> int:
    return int(max(0, shares) // lot) * lot


def execution_price(vwap: float, shares: int, volume: float, side: str,
                    slippage_bps: float, liquidity_impact: float) -> float:
    direction = 1 if side == "buy" else -1
    return vwap * (1 + direction * (slippage_bps + liquidity_impact * np.sqrt(shares / volume)) / 10_000)


def fill_bar(vwap: float, volume: float, wanted: int, lot: int, band: tuple[float, float],
             side: str, slip: float, impact: float, participation: float) -> tuple[int, float]:
    shares = lot_floor(min(wanted, volume * participation), lot)
    if not shares or not band[0] < vwap < band[1]:
        return 0, 0.0
    price = execution_price(vwap, shares, volume, side, slip, impact)
    if not band[0] < price < band[1]:
        return 0, 0.0
    return shares, price


def execution(vwap: np.ndarray, volume: np.ndarray, arrival: float, close: float, date: pd.Timestamp,
              shares: int, side: str, lot: int, band: tuple[float, float], fractions: np.ndarray,
              case: str, slip: float, impact: float, *, start_slot: int = 0) -> dict:
    if case == "urgent":
        cumulative = np.ones(48)
    elif case == "twap_5m":
        cumulative = np.minimum(1, np.arange(1, 49) / 42)
    else:
        # Schedule toward 10:30 or 14:30 using the previous sessions' 30-minute volume curve.
        blocks = 2 if case == "curve_60m" else 7
        block_shares = fractions[:blocks] / fractions[:blocks].sum()
        cumulative = np.r_[np.cumsum(np.repeat(block_shares / 6, 6)), np.ones(48 - blocks * 6)]
    filled, notional, fees, children = 0, 0.0, 0.0, 0
    direction = 1 if side == "buy" else -1
    for k in range(start_slot, 48):
        wanted = min(shares, lot_floor(shares * min(1, cumulative[k] + 1e-10), lot)) - filled
        quantity, price = fill_bar(vwap[k], volume[k], wanted, lot, band, side, slip, impact, .02)
        if not quantity:
            continue
        filled += quantity
        notional += quantity * price
        fees += equity_fee(quantity * price, side, date)
        children += 1
        if filled == shares:
            break
    residual = shares - filled
    daily_vwap = np.dot(vwap, volume) / volume.sum()
    return {
        "fill_rate": filled / shares, "children": children,
        "fee_bps": fees / (arrival * shares) * 10_000,
        "is_bps": 10_000 * (direction * (notional + residual * close - shares * arrival) + fees) / (arrival * shares),
        "vs_vwap_bps": 10_000 * (direction * (notional + residual * close - shares * daily_vwap) + fees) / (daily_vwap * shares),
    }


def t0(vwap: np.ndarray, volume: np.ndarray, closes: np.ndarray, date: pd.Timestamp, code: str,
       lot: int, band: tuple[float, float], market_30m: np.ndarray, slip: float, impact: float,
       sellable_shares: int) -> dict | None:
    """Sell yesterday's inventory on an extreme positive deviation, then buy it back."""
    running_vwap = np.cumsum(vwap * volume) / np.cumsum(volume)
    budget = lot_floor(sellable_shares * .10, lot)
    if not budget:
        return None
    sell_slot, shares, sell_price = 0, 0, 0.0
    for k in range(11, 31):
        local_return = closes[k] / closes[k - 6] - 1
        if not (
            abs(market_30m[k]) <= .01
            and local_return - market_30m[k] >= .018
            and closes[k] / running_vwap[k] - 1 >= .02
            and closes[k] < band[1] * .985
        ):
            continue
        shares, sell_price = fill_bar(vwap[k + 1], volume[k + 1], budget, lot, band, "sell", slip, impact, .01)
        if shares:
            sell_slot = k + 1
            break
    if not shares:
        return None
    sold = shares * sell_price
    remaining, spent = shares, 0.0
    fees = equity_fee(sold, "sell", date)
    for k in range(sell_slot + 1, 48):
        # Force inventory restoration during the last hour; keep the participation cap.
        if k < 36 and closes[k - 1] > sell_price * .993:
            continue
        bought, price = fill_bar(vwap[k], volume[k], remaining, lot, band, "buy", slip, impact, .01)
        remaining -= bought
        spent += bought * price
        fees += equity_fee(bought * price, "buy", date)
        if not remaining:
            break
    return {"trade_date": date, "stock_code": code, "sell_slot": sell_slot, "shares": shares,
            "same_day_restored_shares": shares - remaining, "sold_cny": sold, "fees": fees,
            "spent_cny": spent, "remaining": remaining, "last_mark": closes[-1]}


def read_sessions(directory: Path, codes: list[str], limits: Path) -> tuple[dict, pd.DataFrame]:
    limit_frames = [pd.read_parquet(path, columns=["stock_code", "trade_date", "up_limit", "down_limit"])
                    for path in sorted(limits.glob("trade_date=*.parquet"))]
    bands = pd.concat(limit_frames).drop_duplicates(["stock_code", "trade_date"]).set_index(["stock_code", "trade_date"])
    sessions, audit = {}, []
    for code in codes:
        path = directory / (code + ".parquet")
        if not path.is_file():
            audit.append((code, 0, 0, 0))
            continue
        bars = pd.read_parquet(path).sort_values("bar_end")
        good = 0
        total = 0
        complete = 0
        for day, group in bars.groupby(bars.bar_end.dt.normalize()):
            total += 1
            if not group.bar_end.dt.strftime("%H:%M").reset_index(drop=True).equals(pd.Series(SLOTS)):
                continue
            complete += 1
            if (code, day) not in bands.index or not group.volume_shares.gt(0).all():
                continue
            row = bands.loc[(code, day)]
            vwap = (group.amount_cny / group.volume_shares).to_numpy()
            if not (np.isfinite(vwap).all() and (vwap >= group.low.to_numpy() - .011).all()
                    and (vwap <= group.high.to_numpy() + .011).all()
                    and row.down_limit > 0 and row.up_limit > row.down_limit):
                continue
            sessions[(code, day)] = (
                vwap, group.volume_shares.to_numpy(), group.close.to_numpy(),
                float(group.open.iloc[0]), (float(row.down_limit), float(row.up_limit)),
            )
            good += 1
        audit.append((code, total, complete, good))
    return sessions, pd.DataFrame(audit, columns=["stock_code", "raw_sessions", "complete_sessions", "eligible_sessions"])


def settle_overlays(candidates: list[dict], sessions: dict, slip: float, impact: float) -> pd.DataFrame:
    """Prioritize unresolved buybacks on later sessions and block new overlays in those names."""
    by_day = {}
    for trade in candidates:
        by_day.setdefault(trade["trade_date"], []).append(trade)
    pending, ledger = {}, []
    for day in sorted({day for _, day in sessions}):
        blocked = set(pending)
        for code, trade in list(pending.items()):
            if (code, day) not in sessions:
                continue
            vwap, volume, closes, _, band = sessions[(code, day)]
            lot = 200 if code.startswith("sh.688") else 100
            trade["last_mark"] = closes[-1]
            for k in range(48):
                qty, price = fill_bar(vwap[k], volume[k], trade["remaining"], lot, band, "buy", slip, impact, .01)
                trade["remaining"] -= qty
                trade["spent_cny"] += qty * price
                trade["fees"] += equity_fee(qty * price, "buy", day)
                if not trade["remaining"]:
                    trade["last_recovery_date"] = day
                    del pending[code]
                    break
        available = [trade for trade in by_day.get(day, []) if trade["stock_code"] not in blocked]
        selected = sorted(available, key=lambda row: (row["sell_slot"], row["stock_code"]))[:10]
        for trade in selected:
            trade["last_recovery_date"] = day if not trade["remaining"] else pd.NaT
            if trade["remaining"]:
                pending[trade["stock_code"]] = trade
        ledger.extend(selected)
    for trade in ledger:
        trade["net_cny_marked"] = (
            trade["sold_cny"] - trade["spent_cny"] - trade["fees"] - trade["remaining"] * trade["last_mark"]
        )
    return pd.DataFrame(ledger, columns=["trade_date", "stock_code", "sell_slot", "shares", "same_day_restored_shares",
                                         "sold_cny", "fees", "spent_cny", "remaining", "last_mark",
                                         "last_recovery_date", "net_cny_marked"])


def collect(sessions: dict, codes: list[str], evaluation: pd.Timestamp, slip: float, impact: float,
            inventory: dict | None = None) -> tuple:
    market = {}
    for (_, day), (_, _, closes, _, _) in sessions.items():
        market.setdefault(day, []).append(np.r_[np.full(6, np.nan), closes[6:] / closes[:-6] - 1])
    market = {day: np.r_[np.full(6, np.nan), np.median(np.array(rows)[:, 6:], axis=0)]
              for day, rows in market.items() if len(rows) >= len(codes) * .80}
    orders, overlays = [], []
    for code in codes:
        history = []
        lot = 200 if code.startswith("sh.688") else 100
        for (symbol, day), (vwap, volume, closes, arrival, band) in sorted(sessions.items()):
            if symbol != code:
                continue
            if len(history) >= 5 and day >= evaluation and day in market:
                curve = np.mean(history[-10:], axis=0)
                for notional in (100_000, 500_000):
                    size = lot_floor(notional / arrival, lot)
                    if not size:
                        continue
                    for side in ("buy", "sell"):
                        for case in CASES:
                            result = execution(vwap, volume, arrival, closes[-1], day, size, side, lot,
                                               band, curve, case, slip, impact)
                            orders.append({"trade_date": day, "stock_code": code, "side": side, "notional": notional,
                                           "execution": case, **result})
                sellable = lot_floor(500_000 / vwap[0], lot) if inventory is None else inventory.get((code, day), 0)
                overlay = t0(vwap, volume, closes, day, code, lot, band, market[day], slip, impact, sellable)
                if overlay:
                    overlays.append(overlay)
            blocks = volume.reshape(8, 6).sum(axis=1)
            history.append(blocks / blocks.sum())
    return pd.DataFrame(orders), settle_overlays(overlays, sessions, slip, impact)


def balanced_basket(orders: pd.DataFrame, scenario: str) -> list[dict]:
    """Assign one side to each name on a day, with roughly equal buy and sell counts."""
    results = []
    for notional, group in orders.groupby("notional"):
        sample = group[["trade_date", "stock_code"]].drop_duplicates().sort_values(["trade_date", "stock_code"]).copy()
        rng = np.random.default_rng(1207)
        sample["assignment"] = rng.random(len(sample))
        half = sample.groupby("trade_date").stock_code.transform("size") / 2
        sample["side"] = np.where(sample.groupby("trade_date").assignment.rank() <= half, "buy", "sell")
        chosen = group.merge(sample[["trade_date", "stock_code", "side"]])
        paired = chosen.pivot(index=["trade_date", "stock_code"], columns="execution", values="is_bps")
        delta = (paired.urgent - paired.curve_60m).groupby(level="trade_date").mean().to_numpy()
        boot = delta[rng.integers(len(delta), size=(3000, len(delta)))].mean(axis=1)
        low, high = np.quantile(boot, [.025, .975])
        results.append({"scenario": scenario, "notional": notional, "days": len(delta),
                        "curve_60m_advantage_bps": delta.mean(), "ci_low": low, "ci_high": high})
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", type=Path, required=True)
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--limits", type=Path, default=Path("data/daily_refresh/stk_limit"))
    parser.add_argument("--inventory", type=Path, help="CSV: stock_code,trade_date,sellable_shares")
    parser.add_argument("--from-date", type=pd.Timestamp, required=True)
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    opts.out.mkdir(parents=True, exist_ok=True)
    codes = sorted(pd.read_csv(opts.pool).stock_code.unique())
    inventory = None
    if opts.inventory:
        holdings = pd.read_csv(opts.inventory, parse_dates=["trade_date"])
        if not (holdings.sellable_shares.ge(0) & holdings.sellable_shares.mod(1).eq(0)).all():
            raise ValueError("sellable_shares must be a nonnegative integer")
        inventory = holdings.set_index(["stock_code", "trade_date"], verify_integrity=True).sellable_shares.to_dict()
    sessions, audit = read_sessions(opts.bars, codes, opts.limits)
    audit.to_csv(opts.out / "minute_coverage.csv", index=False)
    summaries, overlay_summaries, baskets = [], [], []
    for name, slip, impact in (("base", 3, 35), ("stress", 8, 70)):
        orders, overlays = collect(sessions, codes, opts.from_date, slip, impact, inventory)
        if orders.empty:
            raise ValueError("no evaluable sessions after market coverage, band, and warm-up checks")
        baskets.extend(balanced_basket(orders, name))
        orders.to_csv(opts.out / f"minute_orders_{name}.csv", index=False)
        overlays.to_csv(opts.out / f"minute_t0_{name}.csv", index=False)
        overlay_summaries.append({
            "scenario": name, "trades": len(overlays), "days": overlays.trade_date.nunique(),
            "win_rate": overlays.net_cny_marked.gt(0).mean(),
            "pnl_cny": overlays.net_cny_marked.sum(),
            "pnl_bps_sold": 10_000 * overlays.net_cny_marked.sum() / overlays.sold_cny.sum() if len(overlays) else np.nan,
            "same_day_shortfall_trades": overlays.shares.ne(overlays.same_day_restored_shares).sum(),
            "terminal_shortfall_trades": overlays.remaining.gt(0).sum(),
        })
        paired = orders.pivot(index=["trade_date", "stock_code", "side", "notional"],
                              columns="execution", values="is_bps")
        for (notional, side, case), group in orders.groupby(["notional", "side", "execution"]):
            sample = paired.xs((side, notional), level=["side", "notional"])
            advantage = sample.urgent - sample[case]
            date_adv = advantage.groupby(level="trade_date").mean().to_numpy()
            rng = np.random.default_rng(1207)
            resampled = date_adv[rng.integers(len(date_adv), size=(3000, len(date_adv)))].mean(axis=1)
            low, high = np.quantile(resampled, [.025, .975])
            summaries.append({"scenario": name, "notional": notional, "side": side, "execution": case,
                              "orders": len(group), "days": group.trade_date.nunique(),
                              "is_bps": group.is_bps.mean(), "is_p90_bps": group.is_bps.quantile(.9),
                              "vs_vwap_bps": group.vs_vwap_bps.mean(), "fee_bps": group.fee_bps.mean(),
                              "children": group.children.mean(), "complete_rate": group.fill_rate.eq(1).mean(),
                              "advantage_vs_urgent_bps": advantage.mean(), "advantage_ci_low": low, "advantage_ci_high": high})
    pd.DataFrame(summaries).to_csv(opts.out / "minute_comparison.csv", index=False)
    pd.DataFrame(overlay_summaries).to_csv(opts.out / "minute_t0_comparison.csv", index=False)
    pd.DataFrame(baskets).to_csv(opts.out / "minute_basket_comparison.csv", index=False)


if __name__ == "__main__":
    main()
