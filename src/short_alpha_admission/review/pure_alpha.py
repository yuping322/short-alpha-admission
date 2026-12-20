"""Core pure-alpha statistical primitives promoted into SAA review."""
from __future__ import annotations

import numpy as np
import pandas as pd

REQUIRED_FACTORS = ("MKT", "SMB", "HML", "MOM", "LOWVOL")


def _clean_series(values: pd.Series) -> pd.Series:
    out = pd.to_numeric(values, errors="coerce").astype(float)
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).tz_localize(None).normalize()
    return out.sort_index()


def newey_west_ols(y: np.ndarray, x: np.ndarray, lags: int = 5) -> dict[str, float]:
    """OLS with an intercept column already in ``x`` and Bartlett HAC standard errors."""
    if len(y) == 0 or x.shape[0] != len(y) or x.shape[0] <= x.shape[1]:
        return {"alpha_daily": np.nan, "alpha_annual": np.nan, "alpha_t": np.nan, "r2": np.nan}
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    resid = y - x @ beta
    score = x * resid[:, None]
    meat = score.T @ score
    eff_lags = max(0, min(int(lags), len(y) - 1))
    for lag in range(1, eff_lags + 1):
        weight = 1.0 - lag / (eff_lags + 1.0)
        block = score[lag:].T @ score[:-lag]
        meat += weight * (block + block.T)
    xtx = x.T @ x
    try:
        bread = np.linalg.inv(xtx)
    except np.linalg.LinAlgError:
        bread = np.linalg.pinv(xtx)
    variance = bread @ meat @ bread
    se = np.sqrt(np.clip(np.diag(variance), 0.0, None))
    ss_res = float(resid @ resid)
    centered = y - y.mean()
    ss_tot = float(centered @ centered)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan
    t_stat = beta / np.where(se > 0, se, np.nan)
    return {
        "alpha_daily": float(beta[0]),
        "alpha_annual": float(beta[0] * 252.0),
        "alpha_t": float(t_stat[0]),
        "r2": float(r2),
    }


def weekly_turnover(gross_turnover: pd.Series) -> float:
    """Mean weekly gross turnover grouped on Friday-ending weeks."""
    turnover = _clean_series(gross_turnover).fillna(0.0)
    if turnover.empty:
        return np.nan
    weekly = turnover.groupby(turnover.index.to_period("W-FRI")).sum()
    return float(weekly.mean()) if len(weekly) else np.nan


def yearly_positive_share(returns: pd.Series) -> tuple[float, dict[int, float]]:
    """Fraction of calendar years with strictly positive compounded return."""
    series = _clean_series(returns).dropna()
    if series.empty:
        return np.nan, {}
    grouped = {
        int(year): float((1.0 + block).prod() - 1.0)
        for year, block in series.groupby(series.index.year)
    }
    share = float(np.mean([val > 0.0 for val in grouped.values()]))
    return share, grouped


def profit_concentration(returns: pd.Series, trade_pnl: pd.Series | None = None) -> float:
    """Max profit share contributed by the single best month or top-2 trades."""
    series = _clean_series(returns).dropna()
    best_month_share = np.nan
    if not series.empty:
        total = float(series.sum())
        monthly = series.groupby(series.index.to_period("M")).sum()
        if total > 0.0 and not monthly.empty:
            best_month_share = float(monthly.max() / total)
    top2_trade_share = np.nan
    if trade_pnl is not None and not trade_pnl.empty:
        pnl = pd.to_numeric(trade_pnl, errors="coerce").dropna()
        total_pnl = float(pnl.sum())
        if total_pnl > 0.0 and len(pnl) >= 1:
            top2_trade_share = float(pnl.nlargest(2).sum() / total_pnl)
    candidates = [v for v in (best_month_share, top2_trade_share) if np.isfinite(v)]
    return float(max(candidates)) if candidates else np.nan


def factor_alpha(
    returns: pd.Series,
    factors: pd.DataFrame | None,
    *,
    min_days: int = 252,
    lags: int = 5,
) -> dict[str, float | int | bool | str]:
    """Run 5-factor (MKT, SMB, HML, MOM, LOWVOL) Newey-West regression."""
    if factors is None or factors.empty:
        return {
            "status": "UNAVAILABLE",
            "n_days": 0,
            "alpha_annual": np.nan,
            "alpha_t": np.nan,
            "r2": np.nan,
            "passed": False,
        }
    missing = [col for col in REQUIRED_FACTORS if col not in factors.columns]
    if missing:
        return {
            "status": f"MISSING_FACTORS:{','.join(missing)}",
            "n_days": 0,
            "alpha_annual": np.nan,
            "alpha_t": np.nan,
            "r2": np.nan,
            "passed": False,
        }
    y_ser = _clean_series(returns).dropna()
    f_df = factors[list(REQUIRED_FACTORS)].copy()
    f_df.index = pd.DatetimeIndex(pd.to_datetime(f_df.index)).tz_localize(None).normalize()
    joined = pd.concat([y_ser.rename("_y"), f_df], axis=1).dropna()
    n_days = int(len(joined))
    if n_days < min_days:
        return {
            "status": f"INSUFFICIENT_DAYS:{n_days}",
            "n_days": n_days,
            "alpha_annual": np.nan,
            "alpha_t": np.nan,
            "r2": np.nan,
            "passed": False,
        }
    y = joined["_y"].to_numpy(dtype=float)
    x = np.column_stack([np.ones(n_days, dtype=float), joined[list(REQUIRED_FACTORS)].to_numpy(dtype=float)])
    reg = newey_west_ols(y, x, lags=lags)
    passed = (
        np.isfinite(reg["alpha_annual"])
        and reg["alpha_annual"] > 0.0
        and np.isfinite(reg["alpha_t"])
        and reg["alpha_t"] > 1.8
        and np.isfinite(reg["r2"])
        and reg["r2"] < 0.35
    )
    return {
        "status": "READY",
        "n_days": n_days,
        "alpha_annual": reg["alpha_annual"],
        "alpha_t": reg["alpha_t"],
        "r2": reg["r2"],
        "passed": bool(passed),
    }


def pure_alpha_board(
    daily: pd.DataFrame,
    factors: pd.DataFrame | None = None,
    *,
    min_days: int = 252,
    lags: int = 5,
) -> pd.DataFrame:
    """Compute per-strategy pure-alpha diagnostics for admission review."""
    if daily is None or daily.empty:
        return pd.DataFrame()
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    rows: list[dict[str, object]] = []
    for sid, group in frame.groupby("strategy_id", dropna=False):
        group = group.sort_values("trade_date")
        ret = pd.Series(group["net_return"].to_numpy(dtype=float), index=group["trade_date"])
        to_ser = (
            pd.Series(group["turnover"].to_numpy(dtype=float), index=group["trade_date"])
            if "turnover" in group.columns
            else pd.Series(0.0, index=group["trade_date"])
        )
        yr_share, _ = yearly_positive_share(ret)
        conc = profit_concentration(ret)
        wk_to = weekly_turnover(to_ser)
        fa = factor_alpha(ret, factors, min_days=min_days, lags=lags)
        rows.append(
            {
                "strategy_id": sid,
                "yearly_positive_share": yr_share,
                "profit_concentration": conc,
                "weekly_turnover": wk_to,
                "factor_alpha_status": fa["status"],
                "factor_alpha_days": fa["n_days"],
                "alpha_annual": fa["alpha_annual"],
                "alpha_t": fa["alpha_t"],
                "factor_r2": fa["r2"],
                "factor_alpha_passed": fa["passed"],
            }
        )
    return pd.DataFrame(rows)


__all__ = [
    "REQUIRED_FACTORS",
    "factor_alpha",
    "newey_west_ols",
    "profit_concentration",
    "pure_alpha_board",
    "weekly_turnover",
    "yearly_positive_share",
]
