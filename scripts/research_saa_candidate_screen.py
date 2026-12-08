"""Screen price signals and compare them with a frozen SAA portfolio replay."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from replay_event_snipers import CAPITAL, replay
from research_large_mid_alpha import (
    DAY,
    POOLS,
    add_industry,
    constituent_history,
    daily_panel,
    load_sessions,
    residual_correlations,
)

START = "20240301"
END = "20261207"
HOLD = 10
CADENCE = 11
WINDOWS = {
    "full": (START, END),
    "2024-25": (START, "20251231"),
    "2026": ("20260101", END),
    "2026_may_dec": ("20260501", END),
    "csi1000_peak_trough": ("20260514", "20261126"),
}
CONTROL = "liquidity_control"
FEATURES = ("overnight_intraday", "residual_pressure", "leader_catchup", CONTROL)


def open_market(
    frame: pd.DataFrame, sessions: list[str], codes: list[str], membership: pd.DataFrame,
) -> SimpleNamespace:
    def wide(column: str) -> pd.DataFrame:
        return frame[column].unstack().reindex(index=sessions, columns=codes)

    close = wide("close")
    close = close.where(close.gt(0))
    ref = wide("pre_close")
    ref = ref.where(ref.gt(0))
    opening = wide("open")
    opening = opening.where(opening.gt(0) & wide("suspended_today").eq(False))
    scale = (close.ffill().shift() / ref).where(close.notna()).fillna(1).cumprod()
    ordinary_member = wide("st").eq(False) & membership
    return SimpleNamespace(
        codes=[f"{code[-2:].lower()}.{code[:6]}" for code in codes],
        days=pd.to_datetime(sessions, format="%Y%m%d"),
        open=opening.to_numpy(),
        up=wide("up_limit").where(ordinary_member).to_numpy(),
        down=wide("down_limit").to_numpy(),
        scale=scale.to_numpy(),
        cash_ref=(close * scale).ffill().to_numpy(),
        adv=wide("amount").rolling(20).median().mul(1000).to_numpy(),
    )


def price_signals(
    root: Path, frame: pd.DataFrame, membership: pd.DataFrame, sessions: list[str],
) -> pd.DataFrame:
    columns = ["open", "close", "amount", "pre_close", "total_mv", "eligible"]
    grid = pd.MultiIndex.from_product(
        [sessions, sorted(membership.ts_code.unique())], names=DAY,
    )
    panel = frame[columns].reindex(grid).reset_index()
    opening = panel.open.where(panel.open.gt(0))
    panel["overnight"] = np.log(opening / panel.pre_close.where(panel.pre_close.gt(0)))
    panel["intraday"] = np.log(panel.close.where(panel.close.gt(0)) / opening)
    panel["return"] = panel.overnight + panel.intraday
    grouped = panel.groupby("ts_code", sort=False)
    for column in ("overnight", "intraday", "return"):
        panel[f"{column}_5"] = grouped[column].transform(lambda x: x.rolling(5).sum())
    panel["prior_return_3"] = grouped["return"].transform(lambda x: x.shift().rolling(3).sum())
    panel["prior_amount_3"] = grouped.amount.transform(lambda x: x.shift().rolling(3).mean()) * 1000
    panel["amount_20"] = grouped.amount.transform(lambda x: x.rolling(20).median()) * 1000

    members = membership.merge(panel, on=DAY, validate="one_to_one")
    x = add_industry(root, members.set_index(DAY))
    available = x.eligible.eq(True) & x.amount_20.ge(50_000_000) & x.close.ge(3) & x.total_mv.gt(0)
    x = x.loc[available & x.l1_code.notna()].copy()
    keys = ["trade_date", "index_code", "l1_code"]
    x = x.loc[x.groupby(keys).ts_code.transform("size").ge(6)].copy()
    peers = x.groupby(keys, sort=False)
    overnight = x.overnight_5 - peers.overnight_5.transform("median")
    intraday = x.intraday_5 - peers.intraday_5.transform("median")
    x["overnight_intraday"] = (intraday - overnight).where(overnight.lt(0) & intraday.gt(0))
    pressure = x.prior_return_3 - peers.prior_return_3.transform("median")
    rebound = x["return"] - peers["return"].transform("median")
    x["residual_pressure"] = (-pressure).where(
        pressure.lt(0) & rebound.gt(0) & x.prior_amount_3.ge(1.25 * x.amount_20)
    )
    leader = peers.total_mv.rank(pct=True).gt(2 / 3)
    lead_return = x.return_5.where(leader).groupby([x[c] for c in keys]).transform("mean")
    x["leader_catchup"] = (lead_return - x.return_5).where(
        ~leader & lead_return.gt(peers.return_5.transform("median"))
        & x.return_5.gt(0) & x.return_5.lt(lead_return) & rebound.gt(0)
    )
    x[CONTROL] = x.amount_20
    return x


def window_stats(daily: pd.DataFrame) -> dict:
    r = daily.net_return
    nav = (1 + r).cumprod()
    return {
        "days": len(daily),
        "total": nav.iloc[-1] - 1,
        "sharpe": r.mean() / r.std() * np.sqrt(252) if r.std() else np.nan,
        "mdd": (nav / nav.cummax().clip(lower=1) - 1).min(),
        "entry_days": int(daily.fills.gt(0).sum()),
        "fills": int(daily.fills.sum()),
        "exposure": daily.gross_weight.mean(),
        "annual_turnover": ((daily.bought + daily.sold) / daily.nav.shift(fill_value=CAPITAL)).mean() * 126,
    }


def research_screen(data: Path, events: Path, output: Path, incumbent: Path | None) -> pd.DataFrame:
    sessions, factors = load_sessions(data, END)
    membership = constituent_history(data, events, sessions)
    codes = sorted(membership.ts_code.unique())
    frame = daily_panel(data, set(codes), sessions)
    scored = price_signals(data, frame, membership, sessions)
    dates = {day: idx for idx, day in enumerate(sessions)}
    ids = {code: idx for idx, code in enumerate(codes)}
    pnl, signals, ledgers, metrics = [], [], [], []
    for pool in POOLS:
        members = membership.loc[membership.index_code.eq(pool)].assign(member=True)
        members = members.pivot(index="trade_date", columns="ts_code", values="member")
        market = open_market(frame, sessions, codes, members.reindex(index=sessions, columns=codes).eq(True))
        pool_scores = scored.loc[scored.index_code.eq(pool)]
        # Non-overlapping signal cohorts with every starting phase reported.
        for phase in range(CADENCE):
            cohort = pool_scores.loc[pool_scores.trade_date.isin(factors.index[phase::CADENCE])]
            for feature in FEATURES:
                sample = cohort.dropna(subset=[feature]).sort_values(
                    ["trade_date", feature, "ts_code"], ascending=[True, False, True],
                )
                sample = sample.groupby(["trade_date", "l1_code"], sort=False).head(2)
                sample = sample.groupby("trade_date", sort=False).head(10)
                orders = pd.DataFrame({
                    "i": sample.trade_date.map(dates), "j": sample.ts_code.map(ids), "score": sample[feature],
                })
                if phase == 0:
                    signals.append(sample[["trade_date", "ts_code", "l1_code", feature]]
                                   .rename(columns={feature: "score"}).assign(pool=pool, strategy=feature))
                for slip in (10, 25):
                    daily, trades = replay(market, orders, HOLD, pd.Timestamp(START), pd.Timestamp(END), slip)
                    daily["trade_date"] = daily.trade_date.dt.strftime("%Y%m%d")
                    identity = {"pool": pool, "strategy": feature, "slip_bp": slip}
                    if phase == 0:
                        pnl.append(daily.assign(**identity))
                        ledgers.append(trades.assign(**identity))
                    for window, (lo, hi) in (WINDOWS if phase == 0 else {"full": WINDOWS["full"]}).items():
                        subset = daily.loc[daily.trade_date.between(lo, hi)]
                        metrics.append(dict(**identity, phase=phase, window=window, **window_stats(subset)))
    daily = pd.concat(pnl, ignore_index=True)
    daily.to_csv(output / "daily.csv", index=False)
    pd.concat(signals, ignore_index=True).to_csv(output / "signals.csv", index=False)
    pd.concat(ledgers, ignore_index=True).to_csv(output / "trades.csv", index=False)
    results = pd.DataFrame(metrics)
    keys = ["pool", "slip_bp", "phase", "window"]
    control = results.loc[results.strategy.eq(CONTROL), keys + ["total", "exposure"]]
    results = results.merge(control.rename(columns={"total": "control_total", "exposure": "control_exposure"}),
                            on=keys, validate="many_to_one")
    results["excess_pp"] = 100 * (results.total - results.control_total)
    results.to_csv(output / "metrics.csv", index=False)

    net = daily.loc[daily.slip_bp.eq(10)].pivot(index="trade_date", columns=["pool", "strategy"], values="net_return")
    net.columns = [f"{pool[:6]}_{feature}" for pool, feature in net.columns]
    comparison = net
    if incumbent:
        baseline = pd.read_csv(incumbent, dtype={"trade_date": str}).set_index("trade_date", verify_integrity=True)
        comparison = net.join(baseline, how="inner")
    residual_correlations(comparison, factors).to_csv(output / "correlations.csv", index=False)
    return net


def compare_portfolio(
    output: Path, net: pd.DataFrame, portfolio: Path, etf: Path, event_nav: Path | None,
) -> None:
    base = pd.read_parquet(portfolio, columns=["trade_date", "net_return"])
    base = base.set_index(pd.to_datetime(base.trade_date).dt.strftime("%Y%m%d"), verify_integrity=True)
    base = base.net_return.rename("saa")
    funds = pd.read_parquet(etf, columns=["trade_date", "strategy_id", "scenario_id", "net_return"])
    funds = funds.loc[funds.scenario_id.eq("next_open_monthly_10bp") & funds.strategy_id.str.endswith("no_equity")].copy()
    funds["trade_date"] = pd.to_datetime(funds.trade_date).dt.strftime("%Y%m%d")
    funds = funds.pivot(index="trade_date", columns="strategy_id", values="net_return")
    candidates = net[[f"000905_{feature}" for feature in FEATURES if feature != CONTROL]]
    if event_nav:
        event = pd.read_csv(event_nav, usecols=["trade_date", "net_return"])
        event.index = pd.to_datetime(event.trade_date).dt.strftime("%Y%m%d")
        if event.index.has_duplicates:
            raise ValueError("Duplicate event portfolio dates")
        candidates = candidates.join(event.net_return.rename("idiosyncratic_open_flush"))
    daily = base.to_frame().join(funds).join(candidates).sort_index()
    daily.to_csv(output / "portfolio_inputs.csv")
    rows = []
    for window, (lo, hi) in WINDOWS.items():
        for name in daily.columns.drop("saa"):
            pair = daily.loc[lo:hi, ["saa", name]].dropna()
            if len(pair) < 3:
                continue
            idx = pd.to_datetime(pair.index, format="%Y%m%d")
            weekly = (1 + pair).groupby(idx.to_period("W-FRI")).prod().iloc[1:-1] - 1
            nav = (1 + pair.assign(blend=.9 * pair.saa + .1 * pair[name])).cumprod()
            max_drawdowns = (nav / nav.cummax().clip(lower=1) - 1).min()
            rows.append(dict(
                window=window, candidate=name, days=len(pair), weeks=len(weekly),
                daily_corr=pair.saa.corr(pair[name]), weekly_corr=weekly.saa.corr(weekly[name]),
                base_total=nav.saa.iloc[-1]-1, candidate_total=nav[name].iloc[-1]-1,
                blend_total=nav.blend.iloc[-1]-1, base_mdd=max_drawdowns.saa,
                candidate_mdd=max_drawdowns[name], blend_mdd=max_drawdowns.blend,
            ))
    pd.DataFrame(rows).to_csv(output / "portfolio_comparisons.csv", index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--events", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--incumbent", type=Path)
    parser.add_argument("--portfolio", type=Path)
    parser.add_argument("--etf", type=Path)
    parser.add_argument("--event-nav", type=Path)
    args = parser.parse_args()
    if bool(args.portfolio) != bool(args.etf) or args.event_nav and not args.portfolio:
        parser.error("--portfolio and --etf must be supplied together to compare portfolios")
    args.output.mkdir(parents=True, exist_ok=False)
    net = research_screen(args.data, args.events, args.output, args.incumbent)
    if args.portfolio:
        compare_portfolio(args.output, net, args.portfolio, args.etf, args.event_nav)


if __name__ == "__main__":
    main()
