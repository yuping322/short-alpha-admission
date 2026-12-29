"""Turn paired paths into development-only choices; never splice precomputed NAVs."""

import numpy as np
import pandas as pd


def rolling_selection(returns, folds, *, threshold):
    """Consume purged_folds indices, emit choices for continuous re-execution."""
    if (
        not np.isfinite(returns.values).all()
        or not returns.columns.is_unique
        or not returns.index.is_unique
        or not returns.index.is_monotonic_increasing
        or not np.isfinite(threshold)
    ):
        raise ValueError("incomplete variant returns")
    rows = []
    for train, val, test in folds:
        if test.empty:
            continue
        choice = None
        if len(train) and len(val):
            if train.max() >= val.min() or val.max() >= test.min():
                raise ValueError("overlapping fold")
            eligible = returns.loc[train].mean().gt(threshold)
            ranking = (
                returns.loc[val, eligible]
                .mean()
                .sort_values(ascending=False, kind="stable")
            )
            if len(ranking) and ranking.iloc[0] > threshold:
                choice = ranking.index[0]
        rows.append(
            dict(
                first=test[0],
                last=test[-1],
                variant=choice,
                training=len(train),
                validation=len(val),
            )
        )
    return rows


def paired_daily(results):
    """Materialize the complete daily family for paper_review.selection_review."""
    panel = {}
    for arm, rows in results.items():
        daily = pd.DataFrame(rows).set_index("trade_date", verify_integrity=True)
        if not daily.index.is_monotonic_increasing or not daily.index.equals(
            pd.DatetimeIndex(daily.index)
        ):
            raise ValueError("unordered arm")
        panel[arm] = daily.net_return
    returns = pd.DataFrame(panel)
    if returns.empty or not np.isfinite(returns.values).all():
        raise ValueError("missing paired day")
    out = {}
    for arm in returns:
        if arm == "original":
            continue
        ref = reference(arm)
        out[f"{arm}_vs_{ref}"] = returns[arm] - returns[ref]
    return pd.DataFrame(out)


def reference(arm):
    if arm == "replace_equal_pv":
        return "replace_equal_brar"
    if arm.startswith("eps_"):
        return "quarterly_eps"
    return "original"
