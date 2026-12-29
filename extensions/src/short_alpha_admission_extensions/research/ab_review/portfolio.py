"""Portfolio diagnostics on paired paths. No return imputation across books."""

from itertools import combinations
import numpy as np
import pandas as pd


def path_metrics(paths):
    daily = pd.DataFrame(paths).set_index("trade_date").sort_index()
    r = daily.net_return
    if (
        daily.empty
        or not daily.index.is_unique
        or not np.isfinite(r).all()
        or r.le(-1).any()
    ):
        raise ValueError("invalid return path")
    nav = (1 + r).cumprod()
    return dict(
        days=len(r),
        net=nav.iloc[-1] - 1,
        drawdown=(nav / nav.cummax().clip(lower=1) - 1).min(),
        tail=r.nsmallest(max(1, int(np.ceil(len(r) * 0.05)))).mean(),
        worst=r.min(),
        cash=(daily.cash_cny / daily.equity_cny).mean(),
        buy=daily.buy_notional_cny.sum(),
        sell=daily.sell_notional_cny.sum(),
        cost=daily.fees_cny.sum(),
        turnover=daily.one_way_turnover.sum(),
        rejected=daily.rejected.sum(),
        risk_days=daily.post_fill_risk_breaches.map(bool).sum(),
    )


def exposures(positions, styles=None, max_age_days=0):
    """Stock weights by account and by sleeve. Never substitute an undated style snapshot."""
    if positions.empty:
        return [], []
    p = positions.copy()
    if not np.isfinite(p.portfolio_weight).all() or p.portfolio_weight.lt(0).any():
        raise ValueError("invalid position weights")
    p["trade_date"] = pd.to_datetime(p.trade_date)
    if styles is not None:
        style = styles[["stock_code", "asof", "pb_q", "vol20_q", "circ_rank"]].copy()
        style["asof"] = pd.to_datetime(style["asof"])
        if (
            style.duplicated(["stock_code", "asof"]).any()
            or style.isna().any().any()
            or not style[["pb_q", "vol20_q"]]
            .apply(lambda x: x.between(0, 1))
            .all()
            .all()
            or not style.circ_rank.gt(0).all()
            or max_age_days < 0
        ):
            raise ValueError("invalid dated style cross-section")
        p = pd.merge_asof(
            p.sort_values("trade_date"),
            style.sort_values("asof"),
            by="stock_code",
            left_on="trade_date",
            right_on="asof",
            direction="backward",
            tolerance=pd.Timedelta(days=max_age_days),
        )
    out, overlap = [], []
    for day, frame in p.groupby("trade_date"):
        books = {}
        sleeves = {}
        for book, part in frame.groupby("book"):
            for sid, g in [("__book__", part), *part.groupby("strategy_id")]:
                weights = g.groupby("stock_code").portfolio_weight.sum()
                total = weights.sum()
                if total <= 0:
                    continue
                if sid == "__book__":
                    books[book] = weights
                else:
                    sleeves.setdefault(sid, {})[book] = weights
                row = dict(
                    book=book,
                    trade_date=day,
                    strategy_id=sid,
                    names=len(weights),
                    weight=total,
                    largest_name=weights.max() / total,
                    largest_industry=g.groupby("industry", dropna=False)
                    .portfolio_weight.sum()
                    .max()
                    / total,
                    top_three_strategies=g.groupby("strategy_id")
                    .portfolio_weight.sum()
                    .nlargest(3)
                    .sum()
                    / total,
                    style_coverage=0.0,
                    value_lowvol=np.nan,
                    large=np.nan,
                    small=np.nan,
                )
                if styles is not None:
                    observed = g["asof"].notna()
                    row["style_coverage"] = (
                        g.loc[observed, "portfolio_weight"].sum() / total
                    )
                    if observed.all():
                        row.update(
                            oldest_style=g["asof"].min(),
                            max_age_days=(day - g["asof"].min()).days,
                            value_lowvol=g.loc[
                                g.pb_q.le(1 / 3) & g.vol20_q.le(1 / 3),
                                "portfolio_weight",
                            ].sum()
                            / total,
                            large=g.loc[g.circ_rank.le(300), "portfolio_weight"].sum()
                            / total,
                            small=g.loc[g.circ_rank.gt(800), "portfolio_weight"].sum()
                            / total,
                        )
                out.append(row)
        for sid, portfolios in [("__book__", books), *sleeves.items()]:
            for left, right in combinations(sorted(portfolios), 2):
                a, b = portfolios[left], portfolios[right]
                common = a.index.intersection(b.index)
                overlap.append(
                    dict(
                        trade_date=day,
                        strategy_id=sid,
                        left=left,
                        right=right,
                        names=len(common),
                        equity_overlap=np.minimum(a[common], b[common]).sum(),
                        normalized_overlap=np.minimum(
                            a[common] / a.sum(), b[common] / b.sum()
                        ).sum(),
                    )
                )
    return out, overlap


def paired(a, b):
    """Positive delta means the candidate (a) outperformed b."""
    x, y = map(lambda p: pd.DataFrame(p).set_index("trade_date").sort_index(), (a, b))
    if not x.index.equals(y.index) or not x.index.is_unique or x.empty:
        raise ValueError("unpaired trading calendar")
    if not np.isclose(
        x.opening_equity_cny.iloc[0], y.opening_equity_cny.iloc[0], rtol=0, atol=1e-4
    ):
        raise ValueError("unmatched capital")
    result = path_metrics(a)
    control = path_metrics(b)
    result.update(
        {"delta_" + k: v - control[k] for k, v in result.items() if k != "days"}
    )
    d = x.net_return - y.net_return
    result.update(
        best_day=d.max(),
        worst_day=d.min(),
        mean_ex_best=d.drop(d.idxmax()).mean(),
        both_down=(x.net_return.lt(0) & y.net_return.lt(0)).sum(),
    )
    return result


def pressure(paths, benchmark):
    panel = pd.DataFrame(paths).pivot(
        index="trade_date", columns="book", values="net_return"
    )
    market = benchmark.reindex(panel.index)
    if market.isna().any() or not np.isfinite(market).all():
        raise ValueError("missing market session")
    rows = []
    for a, b in combinations(panel, 2):
        sample = panel[[a, b]].dropna()
        if sample.empty:
            continue
        m = market.loc[sample.index]
        worst = m.nsmallest(max(1, int(np.ceil(0.1 * len(m))))).index
        joint = sample.lt(0).all(axis=1)
        rows.append(
            dict(
                left=a,
                right=b,
                sessions=len(m),
                stress_sessions=len(worst),
                both_down=joint.mean(),
                stress_both_down=joint.loc[worst].mean(),
                correlation=sample[a].corr(sample[b])
                if len(m) > 1 and sample.std().min() > 0
                else None,
            )
        )
    return rows
