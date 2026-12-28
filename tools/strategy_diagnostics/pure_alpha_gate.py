"""Offline pure-alpha diagnostics. These results cannot authorize deployment.

The four gates are fail-closed. A missing engine panel, an incomplete factor
set, or an accounting mode below the asset-class standard cannot pass.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

REQUIRED_FACTORS = ("MKT", "SMB", "HML", "MOM", "LOWVOL")
ACCOUNTING_OK = {
    "etf": {"next_open_brentq"},
    "stock": {"replay_event_snipers", "apply_execution"},
    "cb": {"cb_next_open"},
}
MIN_COST_BPS = {"etf": (10, 20), "stock": (20, 25), "cb": (15, 25)}


@dataclass(frozen=True)
class GateSeries:
    """Daily accounting already net of the named cost model."""

    strategy_id: str
    asset_class: str
    style: str
    accounting: str
    cost_bps: int
    stress_cost_bps: int
    net_return: pd.Series
    stress_return: pd.Series
    gross_turnover: pd.Series
    trade_pnl: pd.Series | None = None
    engines: pd.DataFrame | None = None
    benchmarks: pd.DataFrame | None = None
    factors: pd.DataFrame | None = None


def _series(values: pd.Series) -> pd.Series:
    out = pd.to_numeric(values, errors="coerce").astype(float)
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index)).tz_localize(None).normalize()
    return out.sort_index()


def newey_west_ols(y: np.ndarray, x: np.ndarray, lags: int = 5) -> dict[str, float]:
    """OLS with a constant column already inside ``x`` and Bartlett HAC lags."""
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    resid = y - x @ beta
    score = x * resid[:, None]
    meat = score.T @ score
    for lag in range(1, lags + 1):
        weight = 1.0 - lag / (lags + 1.0)
        block = score[lag:].T @ score[:-lag]
        meat += weight * (block + block.T)
    bread = np.linalg.inv(x.T @ x)
    variance = bread @ meat @ bread
    se = np.sqrt(np.clip(np.diag(variance), 0.0, None))
    ss_res = float(resid @ resid)
    centered = y - y.mean()
    ss_tot = float(centered @ centered)
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else np.nan
    t_stat = beta / np.where(se > 0, se, np.nan)
    return {
        "alpha_daily": float(beta[0]),
        "alpha_annual": float(beta[0] * 252),
        "alpha_t": float(t_stat[0]),
        "r2": float(r2),
    }


def weekly_turnover(gross_turnover: pd.Series) -> float:
    turnover = _series(gross_turnover).fillna(0.0)
    weekly = turnover.groupby(turnover.index.to_period("W-FRI")).sum()
    return float(weekly.mean()) if len(weekly) else np.nan


def _compound(returns: pd.Series) -> float:
    if returns.empty:
        return np.nan
    return float((1.0 + returns).prod() - 1.0)


def yearly_positive_share(returns: pd.Series) -> tuple[float, dict[int, float]]:
    series = _series(returns).dropna()
    if series.empty:
        return np.nan, {}
    grouped = {int(year): _compound(block) for year, block in series.groupby(series.index.year)}
    share = float(np.mean([value > 0 for value in grouped.values()]))
    return share, grouped


def profit_concentration(returns: pd.Series, trade_pnl: pd.Series | None = None) -> float:
    """Share of positive arithmetic profit sitting in the single best month or trade."""
    shares = []
    series = _series(returns).dropna()
    if not series.empty:
        monthly = series.groupby(series.index.to_period("M")).sum()
        positive = monthly.clip(lower=0.0).sum()
        if positive > 0:
            shares.append(float(monthly.max() / positive))
    if trade_pnl is not None and len(trade_pnl):
        pnl = pd.to_numeric(trade_pnl, errors="coerce").dropna()
        positive = pnl.clip(lower=0.0).sum()
        if positive > 0:
            top = pnl.nlargest(min(2, len(pnl))).clip(lower=0.0).sum()
            shares.append(float(top / positive))
    return float(max(shares)) if shares else np.nan


def factor_alpha(returns: pd.Series, factors: pd.DataFrame | None, lags: int = 5) -> dict[str, float | str | bool]:
    if factors is None or any(name not in factors.columns for name in REQUIRED_FACTORS):
        return {"pass": False, "reason": "five PIT factors are not in the snapshot"}
    y = _series(returns).rename("y")
    x = factors.copy()
    x.index = pd.DatetimeIndex(pd.to_datetime(x.index)).tz_localize(None).normalize()
    joined = pd.concat([y, x[list(REQUIRED_FACTORS)]], axis=1, join="inner").dropna()
    if len(joined) < 252:
        return {"pass": False, "reason": f"only {len(joined)} overlapping factor days"}
    design = np.column_stack([np.ones(len(joined)), joined[list(REQUIRED_FACTORS)].to_numpy(dtype=float)])
    fit = newey_west_ols(joined["y"].to_numpy(dtype=float), design, lags)
    sample_gain = float((1.0 + joined["y"]).prod() - 1.0) > 0
    # A near-zero R² is not enough: losing noise has to miss this line too.
    passed = bool(
        sample_gain
        and fit["alpha_annual"] > 0
        and fit["r2"] < 0.35
        and fit["alpha_t"] > 1.8
    )
    reason = "ok" if passed else "net return, alpha, R², or alpha t missed the line"
    return {"pass": passed, "reason": reason, "sample_gain": sample_gain, **fit}


def _benchmark_residual(series: pd.Series, benchmarks: pd.DataFrame) -> pd.Series:
    """Residual of ``series`` after OLS on a constant and ``benchmarks`` only."""
    aligned = pd.concat([series.rename("_y"), benchmarks], axis=1, join="inner").dropna()
    if len(aligned) < 2:
        return pd.Series(dtype=float)
    y = aligned["_y"].to_numpy(dtype=float)
    x = np.column_stack([np.ones(len(aligned)), aligned[list(benchmarks.columns)].to_numpy(dtype=float)])
    beta = np.linalg.lstsq(x, y, rcond=None)[0]
    return pd.Series(y - x @ beta, index=aligned.index)


def strip_accounting_columns(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    """Drop bookkeeping columns only when a real series remains beside them."""
    if frame is None:
        return None
    kept = frame.drop(columns=["gross_turnover"], errors="ignore")
    others = [column for column in kept.columns if column != "net_return"]
    if others and "net_return" in kept.columns:
        return kept.drop(columns=["net_return"])
    return kept


def residual_dispersion(
    returns: pd.Series,
    engines: pd.DataFrame | None,
    benchmarks: pd.DataFrame | None,
) -> dict[str, float | str | bool | dict[str, float]]:
    if engines is None or engines.empty or benchmarks is None or benchmarks.empty:
        return {"pass": False, "reason": "live engine or benchmark panel is missing", "mean": np.nan, "max": np.nan}
    candidate = _series(returns).rename("candidate")
    engine = engines.copy()
    bench = benchmarks.copy()
    for frame in (engine, bench):
        frame.index = pd.DatetimeIndex(pd.to_datetime(frame.index)).tz_localize(None).normalize()
    joined = pd.concat([candidate, engine, bench], axis=1, join="inner").dropna()
    if len(joined) < 60:
        return {"pass": False, "reason": f"only {len(joined)} common engine days", "mean": np.nan, "max": np.nan}
    bench_cols = list(benchmarks.columns)
    corrs: dict[str, float] = {}
    bench_frame = joined[bench_cols]
    for name in engines.columns:
        if name not in joined.columns:
            continue
        cand_resid = _benchmark_residual(joined["candidate"], bench_frame)
        engine_resid = _benchmark_residual(joined[name], bench_frame)
        pair = pd.concat([cand_resid.rename("c"), engine_resid.rename("e")], axis=1, join="inner").dropna()
        if len(pair) < 60:
            continue
        corrs[str(name)] = float(pair["c"].corr(pair["e"]))
    if not corrs:
        return {"pass": False, "reason": "no engine cleared the common-day minimum", "mean": np.nan, "max": np.nan}
    abs_corrs = [abs(v) for v in corrs.values()]
    mean = float(np.mean(abs_corrs))
    maximum = float(np.max(abs_corrs))
    passed = bool(mean < 0.25 and maximum < 0.45)
    return {
        "pass": passed,
        "reason": "ok" if passed else "residual correlation is too high",
        "mean": mean,
        "max": maximum,
        "by_engine": corrs,
    }


def evaluate_gate(sample: GateSeries) -> dict:
    asset = sample.asset_class
    if asset not in ACCOUNTING_OK:
        raise ValueError(f"unsupported asset class {asset}")
    base_cost, stress_floor = MIN_COST_BPS[asset]
    accounting_ok = sample.accounting in ACCOUNTING_OK[asset]
    cost_ok = sample.cost_bps >= base_cost and sample.stress_cost_bps >= stress_floor
    gate1 = {
        "pass": bool(accounting_ok and cost_ok),
        "reason": "ok" if accounting_ok and cost_ok else "accounting mode or cost floor is below the asset-class standard",
        "accounting": sample.accounting,
        "cost_bps": sample.cost_bps,
        "stress_cost_bps": sample.stress_cost_bps,
    }
    stress = _series(sample.stress_return).dropna()
    turnover = weekly_turnover(sample.gross_turnover)
    year_share, years = yearly_positive_share(stress)
    concentration = profit_concentration(stress, sample.trade_pnl)
    full_positive = bool(_compound(stress) > 0)
    if sample.style == "resident":
        gate2_pass = bool(pd.notna(turnover) and turnover < 2.0 and full_positive)
        if gate2_pass:
            gate2_reason = "ok"
        elif not full_positive:
            gate2_reason = "stress-cost sample is not profitable"
        else:
            gate2_reason = "average weekly two-sided turnover is at least 2x"
    elif sample.style == "sniper":
        concentrated = pd.notna(concentration) and concentration > 0.50
        gate2_pass = bool(full_positive and pd.notna(year_share) and year_share >= 2 / 3 and not concentrated)
        gate2_reason = "ok" if gate2_pass else "stress-cost yearly stability or profit concentration missed"
    else:
        raise ValueError("style must be resident or sniper")
    gate2 = {
        "pass": gate2_pass,
        "reason": gate2_reason,
        "weekly_turnover": turnover,
        "stress_total": _compound(stress),
        "positive_year_share": year_share,
        "years": {str(year): value for year, value in years.items()},
        "profit_concentration": concentration,
    }
    gate3 = residual_dispersion(sample.stress_return, sample.engines, sample.benchmarks)
    gate4 = factor_alpha(sample.stress_return, sample.factors)
    verdict = "PASS" if all(gate["pass"] for gate in (gate1, gate2, gate3, gate4)) else "FAIL"
    return {
        "strategy_id": sample.strategy_id,
        "research_only": True,
        "verdict": verdict,
        "gates": {"pit_cost": gate1, "turnover_or_frequency": gate2, "dispersion": gate3, "pure_alpha": gate4},
    }
