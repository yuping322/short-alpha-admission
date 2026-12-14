"""SUE / post-earnings-announcement-drift (PEAD) strategy -- proxy version.

Standardized Unexpected Earnings (SUE) captures the post-earnings drift:
stocks that beat earnings expectations tend to keep drifting up. This is
a genuinely different alpha from every batch1/2 sleeve (all price-volume /
size / event), orthogonal to them by construction.

=== Proxy limitation (documented) ===

True SUE = (EPS_t - E[EPS_t]) / sigma, where E[EPS_t] is a seasonal
random walk (EPS from 4 quarters ago) and sigma is the rolling std of
past surprises -- which needs a quarterly **EPS level history**. This
project's ``fina_indicator`` only exposes ``netprofit_yoy`` (net-profit
YoY growth), not raw quarterly EPS. ``netprofit_yoy`` is itself an
earnings-surprise-adjacent quantity (actual growth vs a year ago), so
this strategy uses it as a SUE proxy: cross-sectional z-score of the
most-recent PIT ``netprofit_yoy``, long the top names. This is
explicitly a proxy (``defect_tags: sue_proxy_netprofit_yoy_not_true_sue``);
a true SUE build waits on quarterly EPS-level data.

Selection: CSI1000, Top-N by SUE-proxy z-score, equal weight, hold 20d.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .quality_factors import merge_quality_into_panel


STRATEGY_VERSION = "v1"

DEFAULT_TOP_N = 50
DEFAULT_HOLD_DAYS = 20


def build_sue_pead(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the SUE-proxy (PEAD) signal."""
    codes, universe_history = load_universe(data_provider, pool, start, end)
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = merge_quality_into_panel(
        panel, data_provider, request, required_columns=("netprofit_yoy",),
    )

    yoy = pd.to_numeric(panel.get("netprofit_yoy"), errors="coerce")
    panel["score"] = yoy.groupby(panel["trade_date"], group_keys=False).transform(zscore)

    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()
    panel = panel.dropna(subset=["score"])
    # A stock with no PIT fundamental data at all has score NaN -> excluded
    # (fail-closed, consistent with micro_cap_core_v2).
    panel = panel[panel["score"].abs() > 0.0]
    from .factor_utils import filter_tradable_pit

    panel = filter_tradable_pit(panel, data_provider, start, end)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected = (
        panel.sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")

    selected["known_at"] = data_provider.known_at(
        ["stock_daily", "fina_indicator"], selected["trade_date"]
    )
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "sue_pead_v1", STRATEGY_VERSION, DEFAULT_HOLD_DAYS, "window",
        "research_derived", "local_tushare:sue_pead",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "earnings_surprise_drift"
    signals["alpha_tag"] = "sue_pead_proxy"
    signals["capacity_tag"] = "large"
    signals["defect_tags"] = "sue_proxy_netprofit_yoy_not_true_sue;quarterly_eps_level_history_unavailable;no_in_project_recompute"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = "sue_pead_v1"
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
