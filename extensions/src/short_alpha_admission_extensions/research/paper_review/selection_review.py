"""Paired diagnostics on an explicitly aligned calendar. Never grants admission."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

import numpy as np
from tempfile import TemporaryDirectory

import pandas as pd
from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
)


def holm(pvalues: pd.Series, *, registered: set[str]) -> pd.Series:
    """Require the entire registered family, including failures to reject."""
    if (
        not registered
        or not pvalues.index.is_unique
        or set(pvalues.index) != registered
        or not pvalues.between(0, 1).all()
    ):
        raise ValueError("incomplete family or invalid p-values")
    ordered = pvalues.sort_values(kind="stable")
    adjusted = (ordered * np.arange(len(ordered), 0, -1)).cummax().clip(upper=1)
    return adjusted.reindex(pvalues.index)


def paired_blocks(
    daily: pd.DataFrame,
    *,
    block: int,
    seed: int,
    draws: int = 10000,
    thresholds: pd.Series | None = None,
) -> pd.DataFrame:
    """Circular blocks of common dates, with one column per net daily difference.

    Caller supplies differences against pre-specified, same-capital controls.
    Leave thresholds unset for exploratory or incompletely registered evidence.
    """
    if (
        not isinstance(daily.index, pd.DatetimeIndex)
        or daily.index.hasnans
        or not daily.index.is_unique
        or not daily.index.is_monotonic_increasing
        or daily.empty
        or not daily.columns.is_unique
        or not np.isfinite(daily.to_numpy(dtype=float)).all()
    ):
        raise ValueError("need complete aligned finite daily differences")
    n = len(daily)
    if not 1 <= block <= n // 2 or draws < 100:
        raise ValueError("insufficient dates or draws")
    x = daily.to_numpy(dtype=float)
    rng = np.random.default_rng(seed)
    full, rem = divmod(n, block)
    cs = np.vstack([np.zeros(x.shape[1]), np.vstack([x, x[:block]]).cumsum(axis=0)])
    sums = cs[block : block + n] - cs[:n]
    samples = []
    for i in range(0, draws, 128):
        starts = rng.integers(n, size=(min(128, draws - i), full + bool(rem)))
        total = sums[starts[:, :full]].sum(axis=1)
        if rem:
            last = starts[:, -1]
            total += cs[last + rem] - cs[last]
        samples.append(total / n)
    means = np.vstack(samples)
    lo, hi = np.quantile(means, [0.025, 0.975], axis=0)
    mu = x.mean(axis=0)
    result = pd.DataFrame(
        dict(
            n=n,
            block=block,
            draws=draws,
            seed=seed,
            mean_difference=mu,
            marginal_low=lo,
            marginal_high=hi,
        ),
        index=daily.columns,
    )
    if thresholds is not None:
        if (
            not thresholds.index.is_unique
            or set(thresholds.index) != set(daily.columns)
            or not np.isfinite(thresholds).all()
            or (thresholds < 0).any()
        ):
            raise ValueError("incomplete registered thresholds")
        if (np.ptp(x, axis=0) == 0).any() or (np.ptp(means, axis=0) < 1e-15).any():
            raise ValueError("degenerate resampling distribution")
        delta = thresholds.reindex(daily.columns).to_numpy()
        result["threshold"] = delta
        result["p_one_sided"] = (1 + ((means - mu) >= (mu - delta)).sum(axis=0)) / (
            1 + draws
        )
        result["holm"] = holm(result.p_one_sided, registered=set(thresholds.index))
    return result


def purged_folds(calendar, labels, *, embargo_sessions, train=36, validation=6, test=6):
    """Yield indices of eligible signal labels, plus untouched outer calendar dates.

    Use full open sessions starting in the first training month, ending at an
    exclusive calendar boundary supplied as the last (sentinel) session.
    """
    days = pd.DatetimeIndex(calendar)
    if (
        days.empty
        or not days.is_monotonic_increasing
        or not days.is_unique
        or days.hasnans
        or min(train, validation, test) < 1
        or embargo_sessions < 0
        or not labels.index.is_unique
    ):
        raise ValueError("invalid fold contract")
    dates = labels[["signal_date", "label_known", "actual_exit"]].apply(pd.to_datetime)
    if (
        not dates.signal_date.isin(days).all()
        or dates[["label_known", "actual_exit"]]
        .lt(dates.signal_date, axis=0)
        .any()
        .any()
    ):
        raise ValueError("invalid label timing")
    known = dates[["label_known", "actual_exit"]].max(axis=1, skipna=False)

    def purge(a, b):
        stop = days.searchsorted(b) - embargo_sessions
        if stop <= 0:
            return dates.index[:0]
        return dates.index[
            (dates.signal_date >= a) & (dates.signal_date < b) & (known < days[stop])
        ]

    start = days[0]
    while True:
        middle = start + pd.DateOffset(months=train)
        outer = middle + pd.DateOffset(months=validation)
        end = outer + pd.DateOffset(months=test)
        if end > days[-1]:
            break
        yield (
            purge(start, middle),
            purge(middle, outer),
            days[(days >= outer) & (days < end)],
        )
        start = start + pd.DateOffset(months=test)


def historical(run: Path, output: Path, *, block: int, seed: int):
    """Reconcile a historical standalone board, always treating it as previously seen."""
    files = [
        run / name
        for name in (
            "standalone_strategy_daily_pnl.parquet",
            "decision_table.csv",
            "review_single_strategy_board.csv",
        )
    ]
    data = pd.read_parquet(files[0])
    keys = ["strategy_id", "strategy_version"]
    if (
        data.scenario_id.nunique(dropna=False) != 1
        or data[["scenario_id", *keys, "trade_date", "net_return"]].isna().any().any()
    ):
        raise ValueError("mixed or missing historical identity")
    data["trade_date"] = pd.to_datetime(data.trade_date)
    panel = data.pivot(
        index="trade_date", columns="strategy_id", values="capital_matched_excess"
    ).sort_index()
    decisions = pd.read_csv(files[1])
    board = pd.read_csv(files[2])
    result = []
    for (sid, v), frame in data.groupby(keys):
        net = frame.set_index("trade_date").net_return.sort_index()
        annual = (1 + net).groupby(net.index.year).prod() - 1
        best = annual.idxmax()
        other = net[net.index.year != best]
        result.append(
            dict(
                strategy_id=sid,
                strategy_version=v,
                days=len(net),
                best=best,
                cumulative=(1 + net).prod() - 1,
                ex_best_cumulative=(1 + other).prod() - 1,
                ex_best_arithmetic_annualized=other.mean() * 252,
            )
        )
    summary = pd.DataFrame(result)
    for source in (decisions, board):
        if len(summary) != len(source) or set(map(tuple, source[keys].values)) != set(
            map(tuple, summary[keys].values)
        ):
            raise ValueError("strategy universe mismatch")
    summary = summary.merge(decisions, on=keys, validate="one_to_one").merge(
        board[[*keys, "total_return", "best_year", "ex_best_year_return", "n_days"]],
        on=keys,
        validate="one_to_one",
    )
    for actual, expected in [
        ("days", "n_days"),
        ("cumulative", "total_return"),
        ("best", "best_year"),
        ("ex_best_arithmetic_annualized", "ex_best_year_return"),
    ]:
        if not np.allclose(summary[actual], summary[expected], rtol=1e-9, atol=1e-12):
            raise ValueError(f"board failed reconciliation: {actual}")
    intervals = pd.concat(
        [
            paired_blocks(panel, block=b, seed=seed)
            for b in sorted({max(1, block // 2), block, block * 2})
        ]
    )
    manifest = {
        "status": "previously_seen_diagnostic_only",
        "scenario": str(data.scenario_id.iloc[0]),
        "from": str(panel.index.min().date()),
        "through": str(panel.index.max().date()),
        "insufficient_for_36_6_6": bool(
            panel.index.min() + pd.DateOffset(months=48) > panel.index.max()
        ),
        "inputs": {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "report"
        atomic_write_csv(summary, stage / "reconciled.csv")
        atomic_write_csv(intervals.reset_index(), stage / "paired_intervals.csv")
        atomic_write_json(stage / "summary.json", manifest)
        stage.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--block", required=True, type=int)
    parser.add_argument("--seed", required=True, type=int)
    historical(**vars(parser.parse_args()))
