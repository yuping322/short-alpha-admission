"""Live & paper monitoring primitives for SAA (P2 framework upgrade).

Native zero-dependency ports of SlippageMonitor, DecayAlert (EWMA IC),
PoisonGuard (3-axis collapse detection), and Brinson PnL attribution.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SlippageSummary:
    n_fills: int
    mean_bps: float
    median_bps: float
    p95_bps: float
    budget_bps: float
    budget_breached: bool


class SlippageMonitor:
    """Track realized paper/live fill slippage (in bps) against model reference prices."""

    def __init__(self, *, budget_bps: float = 15.0) -> None:
        self.budget_bps = float(budget_bps)

    @staticmethod
    def compute_fill_slippage_bps(
        fills: pd.DataFrame,
        *,
        ref_price_col: str = "ref_price",
        fill_price_col: str = "paper_fill_price",
        side_col: str = "side",
    ) -> pd.Series:
        """Signed adverse slippage in bps (>0 means worse than reference price)."""
        if fills is None or fills.empty or not {ref_price_col, fill_price_col}.issubset(fills.columns):
            return pd.Series(dtype=float)
        ref = pd.to_numeric(fills[ref_price_col], errors="coerce")
        fill = pd.to_numeric(fills[fill_price_col], errors="coerce")
        valid = np.isfinite(ref) & np.isfinite(fill) & (ref > 0) & (fill > 0)
        bps = pd.Series(np.nan, index=fills.index, dtype=float)
        raw = (fill.loc[valid] / ref.loc[valid] - 1.0) * 10000.0
        if side_col in fills.columns:
            side = fills.loc[valid, side_col].astype(str).str.lower()
            sign = np.where(side.isin({"sell", "short", "exit"}), -1.0, 1.0)
            bps.loc[valid] = raw * sign
        else:
            bps.loc[valid] = raw
        return bps

    def evaluate(
        self,
        fills: pd.DataFrame,
        *,
        ref_price_col: str = "ref_price",
        fill_price_col: str = "paper_fill_price",
        side_col: str = "side",
        strategy_col: str = "strategy_id",
    ) -> pd.DataFrame:
        """Return per-strategy slippage stats plus an ``__ALL__`` aggregate row."""
        cols = ["strategy_id", "n_fills", "mean_bps", "median_bps", "p95_bps", "budget_bps", "budget_breached"]
        if fills is None or fills.empty or not {ref_price_col, fill_price_col}.issubset(fills.columns):
            return pd.DataFrame(columns=cols)
        df = fills.copy()
        df["_slippage_bps"] = self.compute_fill_slippage_bps(
            df, ref_price_col=ref_price_col, fill_price_col=fill_price_col, side_col=side_col,
        )
        rows: list[dict[str, Any]] = []

        def _summarize(sid: str, series: pd.Series) -> dict[str, Any]:
            clean = series.dropna()
            if clean.empty:
                return {
                    "strategy_id": sid,
                    "n_fills": 0,
                    "mean_bps": float("nan"),
                    "median_bps": float("nan"),
                    "p95_bps": float("nan"),
                    "budget_bps": self.budget_bps,
                    "budget_breached": False,
                }
            mean_v = float(clean.mean())
            return {
                "strategy_id": sid,
                "n_fills": int(len(clean)),
                "mean_bps": mean_v,
                "median_bps": float(clean.median()),
                "p95_bps": float(clean.quantile(0.95)),
                "budget_bps": self.budget_bps,
                "budget_breached": bool(mean_v > self.budget_bps),
            }

        if strategy_col in df.columns:
            for sid, grp in df.groupby(strategy_col, dropna=False):
                rows.append(_summarize(str(sid), grp["_slippage_bps"]))
        rows.append(_summarize("__ALL__", df["_slippage_bps"]))
        return pd.DataFrame(rows, columns=cols)


class DecayAlert:
    """EWMA-smoothed rolling IC decay detector for live/paper sleeves."""

    def __init__(
        self,
        *,
        ewma_span: int = 20,
        warn_ic: float = 0.01,
        critical_ic: float = 0.0,
        min_obs: int = 20,
    ) -> None:
        self.ewma_span = int(ewma_span)
        self.warn_ic = float(warn_ic)
        self.critical_ic = float(critical_ic)
        self.min_obs = int(min_obs)

    def evaluate(self, ic_series: pd.Series, *, baseline_ic: float | None = None) -> dict[str, Any]:
        clean = pd.to_numeric(ic_series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
        n_obs = int(len(clean))
        if n_obs < self.min_obs:
            return {
                "status": "INSUFFICIENT_DATA",
                "n_obs": n_obs,
                "ewma_ic": float("nan"),
                "raw_mean_ic": float(clean.mean()) if n_obs else float("nan"),
                "decay_ratio": float("nan"),
            }
        ewma_ic = float(clean.ewm(span=self.ewma_span, adjust=False).mean().iloc[-1])
        raw_mean = float(clean.mean())
        ref_ic = float(baseline_ic) if baseline_ic is not None else raw_mean
        decay_ratio = (1.0 - ewma_ic / ref_ic) if (np.isfinite(ref_ic) and abs(ref_ic) > 1e-9) else float("nan")
        if ewma_ic <= self.critical_ic:
            status = "CRITICAL"
        elif ewma_ic <= self.warn_ic:
            status = "WARN"
        else:
            status = "OK"
        return {
            "status": status,
            "n_obs": n_obs,
            "ewma_ic": ewma_ic,
            "raw_mean_ic": raw_mean,
            "decay_ratio": decay_ratio,
        }


class PoisonGuard:
    """3-axis collapse detector: IC collapse + cross-sleeve correlation spike + turnover spike."""

    def __init__(
        self,
        *,
        ic_floor: float = -0.005,
        corr_ceiling: float = 0.80,
        turnover_ceiling: float = 2.0,
        window: int = 20,
        min_axes_to_trip: int = 2,
    ) -> None:
        self.ic_floor = float(ic_floor)
        self.corr_ceiling = float(corr_ceiling)
        self.turnover_ceiling = float(turnover_ceiling)
        self.window = int(window)
        self.min_axes_to_trip = int(min_axes_to_trip)

    def evaluate(
        self,
        *,
        ic_series: pd.Series | None = None,
        corr_series: pd.Series | None = None,
        turnover_series: pd.Series | None = None,
    ) -> dict[str, Any]:
        triggered: list[str] = []
        metrics: dict[str, float] = {}

        if ic_series is not None:
            clean = pd.to_numeric(ic_series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna().tail(self.window)
            if not clean.empty:
                val = float(clean.mean())
                metrics["recent_ic"] = val
                if val <= self.ic_floor:
                    triggered.append("ic_collapse")

        if corr_series is not None:
            clean = pd.to_numeric(corr_series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna().tail(self.window)
            if not clean.empty:
                val = float(clean.mean())
                metrics["recent_corr"] = val
                if val >= self.corr_ceiling:
                    triggered.append("correlation_spike")

        if turnover_series is not None:
            clean = pd.to_numeric(turnover_series, errors="coerce").replace([np.inf, -np.inf], np.nan).dropna().tail(self.window)
            if not clean.empty:
                val = float(clean.mean())
                metrics["recent_turnover"] = val
                if val >= self.turnover_ceiling:
                    triggered.append("turnover_spike")

        poisoned = len(triggered) >= self.min_axes_to_trip
        severity = "CRITICAL" if poisoned else ("WARN" if len(triggered) == 1 else "OK")
        return {
            "poisoned": poisoned,
            "severity": severity,
            "triggered_axes": triggered,
            "metrics": metrics,
        }


class BrinsonAttribution:
    """Brinson-Fachler sector attribution: allocation + selection + interaction == active return."""

    @staticmethod
    def decompose(
        sector_frame: pd.DataFrame,
        *,
        sector_col: str = "industry",
        wp_col: str = "portfolio_weight",
        wb_col: str = "benchmark_weight",
        rp_col: str = "portfolio_return",
        rb_col: str = "benchmark_return",
    ) -> tuple[pd.DataFrame, dict[str, float]]:
        """Decompose active return by sector.

        Returns ``(per_sector_df, totals_dict)`` where
        ``allocation + selection + interaction == total_active_return``.
        """
        cols = [
            sector_col,
            "portfolio_weight",
            "benchmark_weight",
            "portfolio_return",
            "benchmark_return",
            "allocation_effect",
            "selection_effect",
            "interaction_effect",
            "total_effect",
        ]
        req_cols = {sector_col, wp_col, wb_col, rp_col, rb_col}
        if sector_frame is None or sector_frame.empty or not req_cols.issubset(sector_frame.columns):
            return pd.DataFrame(columns=cols), {
                "portfolio_return": 0.0,
                "benchmark_return": 0.0,
                "allocation_effect": 0.0,
                "selection_effect": 0.0,
                "interaction_effect": 0.0,
                "total_active_return": 0.0,
            }

        df = sector_frame.copy()
        wp = pd.to_numeric(df[wp_col], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0)
        wb = pd.to_numeric(df[wb_col], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0)
        rp = pd.to_numeric(df[rp_col], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0)
        rb = pd.to_numeric(df[rb_col], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0.0)

        total_rb = float((wb * rb).sum())
        total_rp = float((wp * rp).sum())

        # Brinson-Fachler identity:
        # Allocation  = (wp_i - wb_i) * (rb_i - R_b)
        # Selection   = wb_i * (rp_i - rb_i)
        # Interaction = (wp_i - wb_i) * (rp_i - rb_i)
        # Sum across sectors equals R_p - R_b when sum(wp) == sum(wb) == 1
        # (if weights do not sum to 1, include cash residual via benchmark baseline R_b).
        alloc = (wp - wb) * (rb - total_rb)
        select = wb * (rp - rb)
        interact = (wp - wb) * (rp - rb)
        total_eff = alloc + select + interact

        out = pd.DataFrame({
            sector_col: df[sector_col].astype(str),
            "portfolio_weight": wp,
            "benchmark_weight": wb,
            "portfolio_return": rp,
            "benchmark_return": rb,
            "allocation_effect": alloc,
            "selection_effect": select,
            "interaction_effect": interact,
            "total_effect": total_eff,
        })
        totals = {
            "portfolio_return": total_rp,
            "benchmark_return": total_rb,
            "allocation_effect": float(alloc.sum()),
            "selection_effect": float(select.sum()),
            "interaction_effect": float(interact.sum()),
            "total_active_return": float(total_rp - total_rb),
        }
        return out.reset_index(drop=True), totals


__all__ = [
    "BrinsonAttribution",
    "DecayAlert",
    "PoisonGuard",
    "SlippageMonitor",
    "SlippageSummary",
]
