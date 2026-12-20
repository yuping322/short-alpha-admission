from __future__ import annotations

import math

import numpy as np
import pandas as pd


def max_drawdown(values: pd.Series) -> float:
    nav = (1 + values.fillna(0)).cumprod()
    return float((nav / nav.cummax() - 1).min()) if not nav.empty else np.nan


def newey_west_effective_sample_size(values: pd.Series, max_lag: int = 5) -> float:
    """Bartlett-kernel HAC effective sample size adjusted for serial autocorrelation."""
    arr = pd.to_numeric(values, errors="coerce").dropna().to_numpy(dtype=float)
    n = int(arr.size)
    if n <= 2:
        return float(n)
    centered = arr - float(np.mean(arr))
    denom = float(np.dot(centered, centered))
    if denom <= 0.0:
        return float(n)
    lags = max(0, min(int(max_lag), n - 2))
    lrv_ratio = 1.0
    for lag in range(1, lags + 1):
        weight = 1.0 - lag / (lags + 1.0)
        rho = float(np.dot(centered[lag:], centered[:-lag]) / denom)
        lrv_ratio += 2.0 * weight * rho
    lrv_ratio = max(lrv_ratio, 0.25)
    return float(min(max(n / lrv_ratio, 2.0), float(n)))


def metrics(values: pd.Series, *, max_lag: int = 5) -> dict[str, float]:
    values = pd.to_numeric(values, errors="coerce").dropna()
    if values.empty:
        return {
            "n_days": 0, "n_eff": 0.0, "mean": np.nan, "ann_return": np.nan,
            "sharpe": np.nan, "max_drawdown": np.nan, "win_rate": np.nan,
            "total_return": np.nan, "skew": np.nan, "kurtosis": np.nan,
        }
    std = values.std(ddof=1) if values.size > 1 else np.nan
    skew_val = float(values.skew()) if values.size > 2 else 0.0
    # pandas .kurt() returns excess kurtosis; Bailey & Lopez de Prado (2014) uses Pearson kurtosis (Gaussian = 3.0)
    kurt_val = float(values.kurt()) + 3.0 if values.size > 3 else 3.0
    if not math.isfinite(skew_val):
        skew_val = 0.0
    if not math.isfinite(kurt_val):
        kurt_val = 3.0
    return {
        "n_days": int(values.size),
        "n_eff": newey_west_effective_sample_size(values, max_lag=max_lag),
        "mean": float(values.mean()),
        "ann_return": float(values.mean() * 252),
        "sharpe": float(values.mean() / std * math.sqrt(252)) if pd.notna(std) and std > 0 else np.nan,
        "max_drawdown": max_drawdown(values),
        "win_rate": float((values > 0).mean()),
        "total_return": float((1 + values).prod() - 1),
        "skew": skew_val,
        "kurtosis": kurt_val,
    }


def _best_year_contribution(returns: pd.Series) -> dict:
    """Return best_year, best_year_contribution, ex_best_year_return, ex_best_year_sharpe."""
    if returns.empty:
        return {"best_year": None, "best_year_contribution": np.nan,
                "ex_best_year_return": np.nan, "ex_best_year_sharpe": np.nan}
    yearly = returns.groupby(returns.index.year).apply(lambda x: float(x.mean() * 252))
    if yearly.empty:
        return {"best_year": None, "best_year_contribution": np.nan,
                "ex_best_year_return": np.nan, "ex_best_year_sharpe": np.nan}
    best_year = int(yearly.idxmax())
    best_year_ret = float(yearly.max())
    ex_best = returns[returns.index.year != best_year]
    ex_best_ret = float(ex_best.mean() * 252) if not ex_best.empty else np.nan
    ex_best_sharpe = (
        float(ex_best.mean() / ex_best.std() * math.sqrt(252))
        if not ex_best.empty and ex_best.std() > 0
        else np.nan
    )
    return {
        "best_year": best_year,
        "best_year_contribution": best_year_ret,
        "ex_best_year_return": ex_best_ret,
        "ex_best_year_sharpe": ex_best_sharpe,
    }


def _top_n_day_contribution(returns: pd.Series, n: int = 5) -> float:
    """Return fraction of total return contributed by top n days."""
    if returns.empty or len(returns) == 0:
        return np.nan
    total = float((1 + returns).prod() - 1)
    if total == 0 or not np.isfinite(total):
        return np.nan
    top_n = returns.nlargest(n)
    top_contrib = float((1 + top_n).prod() - 1)
    return top_contrib / abs(total) if total != 0 else np.nan


def _top_n_name_contribution(holdings: pd.DataFrame, returns: pd.Series, n: int = 10) -> float:
    """Return absolute PnL concentration in the top ``n`` names.

    Daily portfolio returns cannot be allocated back to names by multiplying
    each holding weight: that double-counts the portfolio result and ignores
    name-level moves.  Only canonical holding ``net_contribution`` is valid
    evidence for this metric.
    """
    if holdings.empty or returns.empty:
        return np.nan
    h = holdings.copy()
    if "net_contribution" not in h or "stock_code" not in h:
        return np.nan
    contribution = pd.to_numeric(h["net_contribution"], errors="coerce").dropna()
    if contribution.empty:
        return np.nan
    by_name = h.assign(net_contribution=pd.to_numeric(h["net_contribution"], errors="coerce")) \
        .groupby("stock_code")["net_contribution"].sum().abs()
    denominator = float(by_name.sum())
    if denominator <= 0:
        return np.nan
    return float(by_name.nlargest(n).sum() / denominator)


def _weak_period_regime_tags(
    returns: pd.Series,
    regime_snapshot: pd.DataFrame | None = None,
) -> str:
    """Identify regime tags for worst 20% PnL days."""
    if returns.empty or regime_snapshot is None or regime_snapshot.empty:
        return ""
    regime_snapshot = regime_snapshot.copy()
    regime_snapshot["trade_date"] = pd.to_datetime(regime_snapshot["trade_date"])
    threshold = returns.quantile(0.2)
    worst = returns[returns <= threshold]
    merged = worst.reset_index(name="ret").merge(
        regime_snapshot, left_on="trade_date", right_on="trade_date", how="inner"
    )
    if merged.empty:
        return ""
    tags = merged["status"].value_counts().head(3).index.tolist()
    return ";".join(str(t) for t in tags)


def strategy_board(daily: pd.DataFrame) -> pd.DataFrame:
    """Basic strategy board with core metrics."""
    rows = []
    for (sid, ver), group in daily.groupby(["strategy_id", "strategy_version"]):
        row = {"strategy_id": sid, "strategy_version": ver, **metrics(group.set_index("trade_date")["net_return"])}
        row["avg_active_positions"] = float(group.active_positions.mean())
        row["avg_capital_usage"] = float(group.capital_usage.mean())
        rows.append(row)
    return pd.DataFrame(rows)


def strategy_board_extended(
    daily: pd.DataFrame,
    holdings: pd.DataFrame | None = None,
    regime_history: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Extended strategy board with best-year, top-day, top-name contributions."""
    rows = []
    for (sid, ver), group in daily.groupby(["strategy_id", "strategy_version"]):
        returns = group.set_index("trade_date")["net_return"]
        row = {"strategy_id": sid, "strategy_version": ver, **metrics(returns)}
        row["avg_active_positions"] = float(group["active_positions"].mean())
        row["avg_capital_usage"] = float(group["capital_usage"].mean())
        row.update(_best_year_contribution(returns))
        row["top_5_day_contribution"] = _top_n_day_contribution(returns, n=5)
        row["weak_period_regime_tags"] = _weak_period_regime_tags(returns, regime_history)
        if holdings is not None:
            strat_holdings = holdings[holdings.strategy_id.eq(sid)]
            row["top_10_name_contribution"] = _top_n_name_contribution(strat_holdings, returns, n=10)
        else:
            row["top_10_name_contribution"] = np.nan
        rows.append(row)
    out = pd.DataFrame(rows)
    if not out.empty and "evidence_status" not in out.columns:
        out["evidence_status"] = _default_evidence_status(out)
    return out


def _default_evidence_status(board: pd.DataFrame) -> list[str]:
    """Assign default evidence_status based on available data."""
    statuses = []
    for _, row in board.iterrows():
        n_obs = row.get("n_days", 0) or row.get("n_observations", 0)
        if n_obs == 0:
            statuses.append("insufficient_sample")
        elif pd.isna(row.get("sharpe", np.nan)) and pd.isna(row.get("ann_return", np.nan)):
            statuses.append("insufficient_sample")
        else:
            statuses.append("ok")
    return statuses


def add_evidence_status(board: pd.DataFrame, data_status_col: str | None = None) -> pd.DataFrame:
    """Add evidence_status column to any review board."""
    if board.empty:
        return board
    if "evidence_status" in board.columns:
        return board
    statuses = []
    for _, row in board.iterrows():
        if data_status_col and row.get(data_status_col) == "BLOCK":
            statuses.append("blocked")
        elif row.get("admission_decision") == "DataBlocked":
            statuses.append("blocked")
        elif row.get("n_days", row.get("overlap_days", row.get("signal_count", 0))) == 0:
            statuses.append("insufficient_sample")
        else:
            statuses.append("ok")
    board = board.copy()
    board["evidence_status"] = statuses
    return board
