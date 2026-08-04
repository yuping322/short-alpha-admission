"""Small-cap momentum-enhanced fusion strategy.

Extends small_cap_enhanced by adding a 20-day price momentum factor
to the existing 5-factor composite, creating a 6-factor equal-weight strategy.

Factors (equal-weight composite):
1-5. Same as small_cap_enhanced
6. momentum_20d: 20-day cumulative return (excl. most recent day, PIT)

Expected improvement: momentum adds trend-following signal that is
orthogonal to GDHS (quarterly, corr ~0.05-0.10) and small (cross-sectional,
corr ~0.10-0.20).  Composite Rank IC expected ~0.12-0.17.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.schema import normalise_signals
from .gdhs_factors import gdhs_score


STRATEGY_VERSION = "v1"


def _zscore_components(panel: pd.DataFrame, components: dict[str, pd.Series]) -> pd.DataFrame:
    for name, values in components.items():
        panel[name] = values.groupby(panel.trade_date, group_keys=False).transform(zscore)
    panel["score"] = panel[list(components)].mean(axis=1)
    return panel


def _select_top(panel: pd.DataFrame, top_n: int) -> pd.DataFrame:
    panel = panel.dropna(subset=["score"])
    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    return selected


def _momentum_20d(panel: pd.DataFrame) -> pd.Series:
    """20-day PIT momentum: cumulative return from t-21 to t-1.

    Skips the most recent day (t) to avoid forward-looking bias
    when used with T_after_close decision time.
    """
    g = panel.groupby("stock_code", group_keys=False)
    return g["close"].transform(
        lambda s: s.shift(1) / s.shift(21).replace(0, np.nan) - 1.0
    )


def _rolling_price_volume_correlation(panel: pd.DataFrame) -> pd.Series:
    pieces = []
    for _, group in panel.groupby("stock_code", sort=False):
        pieces.append(group["close"].rolling(20, min_periods=10).corr(group["volume_shares"]))
    return pd.concat(pieces).reindex(panel.index) if pieces else pd.Series(index=panel.index, dtype=float)


def _flow_technical(panel: pd.DataFrame) -> pd.Series:
    flow = pd.to_numeric(panel.get("flow_intensity"), errors="coerce")
    pv = panel.get("pv_corr20")
    has_flow = flow.notna()
    has_pv = pv.notna()
    result = pd.Series(0.0, index=panel.index)
    both = has_flow & has_pv
    result[both] = (flow[both] + (-pv[both])) / 2.0
    result[has_flow & ~has_pv] = flow[has_flow & ~has_pv]
    result[~has_flow & has_pv] = -pv[~has_flow & has_pv]
    return result


def build_small_cap_momentum(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = 20,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build small-cap momentum-enhanced 6-factor fusion strategy.

    Parameters
    ----------
    root : Path
        Project root.
    start : str
        Start date (inclusive).
    end : str | None
        End date (inclusive).
    pool : str
        Universe pool.
    top_n : int
        Selection size (default 20).
    data_provider : MarketDataProvider
        Local Tushare data provider.

    Returns
    -------
    signals : pd.DataFrame
        Normalised signal rows.
    daily : pd.DataFrame
        Per-date summary.
    """
    codes = data_provider.universe(pool, as_of=end or start)
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Price-derived features
    g = panel.groupby("stock_code", group_keys=False)
    panel["range_pct"] = (panel["high"] - panel["low"]) / panel["close"].replace(0, np.nan) * 100.0
    panel["narrow_5d"] = g["range_pct"].transform(lambda s: s.rolling(5, min_periods=3).mean())
    panel["narrow_5d"] = -panel["narrow_5d"]
    panel["ret_1d"] = g["close"].pct_change()
    panel["pv_corr20"] = _rolling_price_volume_correlation(panel)

    # Momentum factor
    panel["momentum_20d"] = _momentum_20d(panel)

    # Load daily_basic
    db = data_provider.read("daily_basic", request)
    panel = panel.merge(
        db[["stock_code", "trade_date", "circ_mv_cny", "turnover_rate_f_pct"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    panel["turnover"] = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce")
    g2 = panel.groupby("stock_code", group_keys=False)
    panel["lowTO_5d"] = -g2["turnover"].transform(lambda s: s.rolling(5, min_periods=3).mean())

    # Load moneyflow
    mf = data_provider.read("moneyflow", request)
    if not mf.empty and "net_mf_amount_cny" in mf.columns:
        panel = panel.merge(
            mf[["stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
        amount = pd.to_numeric(panel["amount_cny"], errors="coerce").replace(0, np.nan)
        panel["flow_intensity"] = pd.to_numeric(panel["net_mf_amount_cny"], errors="coerce") / amount
    else:
        panel["flow_intensity"] = np.nan
        panel["net_mf_volume_shares"] = np.nan

    # Load GDHS
    gdhs = data_provider.read("gdhs.daily", request)
    if not gdhs.empty:
        panel = panel.merge(
            gdhs[["stock_code", "trade_date", "gdhs_count_current",
                  "top10_herfindahl", "gdhs_change_pct"]],
            on=["stock_code", "trade_date"], how="left", validate="one_to_one",
        )
    else:
        panel["gdhs_count_current"] = np.nan
        panel["top10_herfindahl"] = np.nan

    # 6-factor composite
    gdhs_composite = gdhs_score(panel)
    components = {
        "gdhs": gdhs_composite.reindex(panel.index) if gdhs_composite is not None else pd.Series(index=panel.index, dtype=float),
        "lowTO": panel["lowTO_5d"],
        "narrow": panel["narrow_5d"],
        "small": -pd.to_numeric(panel["circ_mv_cny"], errors="coerce"),
        "flow_tech": _flow_technical(panel),
        "momentum": panel["momentum_20d"],
    }
    panel = _zscore_components(panel, components)
    selected = _select_top(panel, top_n)

    # Known-at
    sources = ["stock_daily", "daily_basic", "moneyflow", "gdhs.daily"]
    selected["known_at"] = data_provider.known_at(sources, selected["trade_date"])

    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "small_cap_momentum", STRATEGY_VERSION, 5, "window",
        "local_contract_v1", "local_tushare:small_cap_momentum",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "small_cap_momentum"
    signals["alpha_tag"] = "gdhs_zhihu_small_mom_flow"
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = (
        "gdhs_stale_data;gdhs_quarterly_forward_filled;"
        "capacity_small;regime_sensitive;moneyflow_dependency;momentum_crash_risk"
    )

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "small_cap_momentum"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
