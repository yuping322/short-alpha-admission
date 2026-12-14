"""Market-level (scalar-per-date) regime/timing signal helpers for batch3.

Used by regime_timing_sleeve_v1 as the gate, and available as reusable
research inputs. All signals are market-level scalars (one value per
trade date), not cross-sectional. Every output on date t uses only data
through t (rolling stats), and the consuming strategy applies the gate
on a T-1-known basis.

=== Feasibility notes (see batch3 plan) ===

- 牛熊指标 (bull-bear): realized-vol / turnover ratio with an MA20/MA60
  crossover, from webcli's Huatai replication. This project has no
  index-level free-float turnover, so ``bull_bear_regime`` aggregates a
  universe-level turnover proxy from ``daily_basic.turnover_rate_f_pct``.
  Documented as a proxy.
- 拥挤率 (crowding): top-5% amount concentration -- fully computable from
  per-stock ``amount_cny``.
- market breadth: % of stocks above MA20 -- fully computable.
- PCR panic percentile: a lightweight option-sentiment proxy from
  ``option_pcr.pcr_volume``. NOTE this is NOT C-VIX (which needs the full
  50ETF option chain and is out of scope); it is only a PCR percentile.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


VOL_WINDOW = 120
TURNOVER_WINDOW = 120
MA_FAST = 20
MA_SLOW = 60
BREADTH_WINDOW = 20
CROWDING_TOP_PCT = 0.05


def bull_bear_regime(benchmark: pd.DataFrame, turnover_by_date: pd.DataFrame | None = None,
                     vol_window: int = VOL_WINDOW, turnover_window: int = TURNOVER_WINDOW,
                     ma_fast: int = MA_FAST, ma_slow: int = MA_SLOW) -> pd.DataFrame:
    """Bull-bear regime from realized-vol / turnover ratio + MA crossover.

    Parameters
    ----------
    benchmark : DataFrame with trade_date, daily_return (and/or close).
    turnover_by_date : optional DataFrame [trade_date, turnover] giving a
        market-level turnover proxy (universe mean of turnover_rate_f_pct).
        If None, turnover is treated as constant 1.0 and the ratio reduces
        to realized volatility alone.

    Returns
    -------
    DataFrame [trade_date, bb_ratio, bb_ratio_ma_fast, bb_ratio_ma_slow, is_bull]
    where ``is_bull`` is True when the fast MA of the ratio is at or below
    the slow MA (low vol-per-turnover = calm/rising market), matching the
    Huatai convention that a rising vol/turnover ratio flags risk-off.
    """
    bm = benchmark.sort_values("trade_date").reset_index(drop=True).copy()
    bm["trade_date"] = pd.to_datetime(bm["trade_date"])
    ret = pd.to_numeric(bm.get("daily_return"), errors="coerce")
    if ret.isna().all() and "close" in bm.columns:
        ret = pd.to_numeric(bm["close"], errors="coerce").pct_change()
    sigma = ret.rolling(vol_window, min_periods=max(20, vol_window // 4)).std()

    if turnover_by_date is not None and not turnover_by_date.empty:
        tv = turnover_by_date.copy()
        tv["trade_date"] = pd.to_datetime(tv["trade_date"])
        bm = bm.merge(tv, on="trade_date", how="left")
        turn = pd.to_numeric(bm["turnover"], errors="coerce")
        turn_ma = turn.rolling(turnover_window, min_periods=max(20, turnover_window // 4)).mean()
    else:
        turn_ma = pd.Series(1.0, index=bm.index)

    ratio = sigma / turn_ma.replace(0.0, np.nan)
    out = pd.DataFrame({"trade_date": bm["trade_date"], "bb_ratio": ratio})
    out["bb_ratio_ma_fast"] = ratio.rolling(ma_fast, min_periods=max(2, ma_fast // 2)).mean()
    out["bb_ratio_ma_slow"] = ratio.rolling(ma_slow, min_periods=max(2, ma_slow // 2)).mean()
    out["is_bull"] = out["bb_ratio_ma_fast"] <= out["bb_ratio_ma_slow"]
    return out


def universe_turnover_by_date(panel: pd.DataFrame) -> pd.DataFrame:
    """Market-level turnover proxy: mean of turnover_rate_f_pct across the
    universe per trade date. Returns [trade_date, turnover]."""
    if "turnover_rate_f_pct" not in panel.columns:
        return pd.DataFrame(columns=["trade_date", "turnover"])
    grp = panel.groupby("trade_date", as_index=False)["turnover_rate_f_pct"].mean()
    return grp.rename(columns={"turnover_rate_f_pct": "turnover"})


def crowding_timing(panel: pd.DataFrame, top_pct: float = CROWDING_TOP_PCT) -> pd.DataFrame:
    """Market crowding: share of total daily amount concentrated in the
    top ``top_pct`` highest-amount stocks. Returns [trade_date, crowding]."""
    work = panel.copy()
    work["_amt"] = pd.to_numeric(work["amount_cny"], errors="coerce").fillna(0.0)

    def _conc(g: pd.Series) -> float:
        total = g.sum()
        if total <= 0:
            return np.nan
        k = max(1, int(round(len(g) * top_pct)))
        return float(g.nlargest(k).sum() / total)

    grp = work.groupby("trade_date")["_amt"].apply(_conc).reset_index()
    return grp.rename(columns={"_amt": "crowding"})


def market_breadth(panel: pd.DataFrame, window: int = BREADTH_WINDOW) -> pd.DataFrame:
    """Whole-market breadth: fraction of stocks above their own MA(window),
    as of yesterday. Returns [trade_date, breadth]."""
    work = panel.sort_values(["stock_code", "trade_date"]).copy()
    price_col = "adj_close" if "adj_close" in work.columns else "close"
    ma = work.groupby("stock_code", group_keys=False)[price_col].transform(
        lambda x: x.rolling(window, min_periods=max(2, window // 2)).mean(),
    )
    above = (work[price_col] > ma).astype(float)
    work["_above"] = above.groupby(work["stock_code"], group_keys=False).shift(1)
    grp = work.dropna(subset=["_above"]).groupby("trade_date", as_index=False)["_above"].mean()
    return grp.rename(columns={"_above": "breadth"})


def pcr_panic_percentile(option_pcr: pd.DataFrame, window: int = 60) -> pd.DataFrame:
    """Lightweight option-sentiment proxy: rolling percentile of pcr_volume.

    This is NOT C-VIX (which requires the full 50ETF option chain and is
    out of scope). It only ranks today's put/call volume ratio against its
    own trailing window. Returns [trade_date, pcr_pctile].
    """
    if option_pcr is None or option_pcr.empty or "pcr_volume" not in option_pcr.columns:
        return pd.DataFrame(columns=["trade_date", "pcr_pctile"])
    op = option_pcr.sort_values("trade_date").reset_index(drop=True).copy()
    op["trade_date"] = pd.to_datetime(op["trade_date"])
    pcr = pd.to_numeric(op["pcr_volume"], errors="coerce")
    op["pcr_pctile"] = pcr.rolling(window, min_periods=max(5, window // 4)).rank(pct=True)
    return op[["trade_date", "pcr_pctile"]]
