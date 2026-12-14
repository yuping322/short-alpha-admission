"""CGO Disposition Effect strategy.

Ported from the digested jk2bt `TC_CGO` strategy family (see analysis_v2
`factors/capital_gain_overhang.py` and
`docs/jk2bt_factors_design.md`). Disposition-effect theory: investors are
reluctant to realise losses, so stocks trading well below their volume-
weighted average holding cost (low capital-gain overhang) tend to face
less latent supply and outperform going forward.

=== Reference price (RP) ===

RP_t is a turnover-weighted average of historical closes, approximating
the average cost basis of shares still held:

    w_k = turnover_{t-k} * prod_{i=1}^{k-1} (1 - turnover_{t-i})
    RP_t = sum_k w_k * close_{t-k} / sum_k w_k          (k = 1..N_LOOKBACK)

=== CGO ===

    CGO_t = (close_t - RP_t) / RP_t

Disposition-effect direction (frozen, not searched further):

    factor = -CGO_t   (low CGO / underwater stocks score higher)

This is the corrected sign from the jk2bt design memo -- the naive
`weight=+1` reading of the raw factor is a momentum bet, not the
disposition-effect reversal the theory predicts.

Selection: CSI1000, Top 30 by factor, equal weight. Two hold-day variants
are registered from this one builder: D5 (`cgo_disposition_v1`) and D10
(`cgo_disposition_v1_d10`), both frozen at import time per
STRATEGY_IMPORT_GUIDE.md -- no further parameter search inside this
project.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from .small_cap_universe import apply_universe_history, load_universe
from short_alpha_admission.contracts.signals import normalise_signals
from .factor_utils import merge_required_features


STRATEGY_VERSION = "v1"

N_LOOKBACK = 100
DEFAULT_TOP_N = 30
DEFAULT_HOLD_DAYS = 5


def _reference_price(panel: pd.DataFrame, lookback: int = N_LOOKBACK) -> pd.Series:
    """Turnover-weighted average historical close per stock (Grinblatt-Han style RP).

    Computed independently per ``stock_code`` using only trailing data
    (close_{t-1}..close_{t-lookback}), so RP_t never uses close_t itself.
    """
    turnover = pd.to_numeric(panel["turnover_rate_f_pct"], errors="coerce").fillna(0.0) / 100.0
    turnover = turnover.clip(lower=0.0, upper=1.0)
    price_col = "adj_close" if "adj_close" in panel.columns else "close"
    close = pd.to_numeric(panel[price_col], errors="coerce")

    def _rp_for_stock(idx: np.ndarray, close_vals: np.ndarray, turn_vals: np.ndarray) -> np.ndarray:
        n = len(close_vals)
        out = np.full(n, np.nan)
        for t in range(1, n):
            lo = max(0, t - lookback)
            hist_close = close_vals[lo:t][::-1]  # closest lag first: t-1, t-2, ...
            hist_turn = turn_vals[lo:t][::-1]
            if len(hist_close) == 0:
                continue
            retention = np.cumprod(1.0 - np.concatenate(([0.0], hist_turn[:-1])))
            weights = hist_turn * retention
            total = weights.sum()
            if total <= 1e-12 or not np.isfinite(total):
                out[t] = hist_close[0]
                continue
            out[t] = float(np.dot(weights, hist_close) / total)
        return out

    result = pd.Series(np.nan, index=panel.index)
    for _, group_idx in panel.groupby("stock_code", sort=False).groups.items():
        order = panel.loc[group_idx].sort_values("trade_date").index
        rp = _rp_for_stock(
            order.to_numpy(),
            close.loc[order].to_numpy(),
            turnover.loc[order].to_numpy(),
        )
        result.loc[order] = rp
    return result


def _compute_cgo(panel: pd.DataFrame, lookback: int = N_LOOKBACK) -> pd.Series:
    work = panel
    if "adj_close" not in work.columns and "pct_change" in work.columns:
        from .factor_utils import attach_adjusted_close

        work = attach_adjusted_close(work)
    rp = _reference_price(work, lookback)
    price_col = "adj_close" if "adj_close" in work.columns else "close"
    close = pd.to_numeric(work[price_col], errors="coerce")
    cgo = (close - rp) / rp.replace(0.0, np.nan)
    return cgo


def build_cgo_disposition(
    root: Path,
    start: str,
    end: str | None,
    pool: str = "csi1000",
    top_n: int = DEFAULT_TOP_N,
    hold_days: int = DEFAULT_HOLD_DAYS,
    *,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build CGO disposition-effect signals.

    Parameters
    ----------
    pool : str
        Universe pool (default "csi1000").
    top_n : int
        Number of stocks to select per trade date (default 30).
    hold_days : int
        Holding period in trading days. The frozen import defines two
        variants: 5 (default, ``cgo_disposition_v1``) and 10
        (``cgo_disposition_v1_d10``). Not a free research parameter --
        both are separately registered and evaluated, not searched.
    """
    codes, universe_history = load_universe(data_provider, pool, start, end)
    # Extend the read window backwards so RP_t has lookback history from
    # the very first requested signal date.
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=int(N_LOOKBACK * 1.6))).strftime("%Y-%m-%d")
    request = DataRequest.build(start=lookback_start, end=end, stock_codes=codes)
    panel = data_provider.read("stock_daily", request)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    db = data_provider.read("daily_basic", request)
    panel = merge_required_features(
        panel, db, ["turnover_rate_f_pct"], dataset_id="daily_basic",
    )

    from .factor_utils import attach_adjusted_close

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel = attach_adjusted_close(panel)
    panel["cgo"] = _compute_cgo(panel)
    panel["score"] = -panel["cgo"]

    # Apply PIT universe filter AFTER per-stock rolling reference-price computation
    # so newly added constituents retain their pre-inclusion price history.
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Restrict to the requested signal window after computing RP with the
    # extended lookback.
    panel = panel[panel["trade_date"] >= pd.Timestamp(start)].copy()

    # Price-limit-locked names are unenterable; drop before ranking so a
    # locked-limit stock never displaces a tradable candidate.
    limits = data_provider.read("stk_limit", request)
    panel = merge_required_features(
        panel, limits, ["up_limit", "down_limit"], dataset_id="stk_limit",
    )
    locked = panel["close"].sub(panel["up_limit"]).abs().lt(1e-6) | panel["close"].sub(panel["down_limit"]).abs().lt(1e-6)
    panel = panel[~locked]

    panel = panel.dropna(subset=["score"])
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
        ["stock_daily", "daily_basic"], selected["trade_date"]
    )
    strategy_id = "cgo_disposition_v1" if hold_days == DEFAULT_HOLD_DAYS else f"cgo_disposition_v1_d{hold_days}"
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        strategy_id, STRATEGY_VERSION, hold_days, "window",
        "local_contract_v1", "local_tushare:cgo_disposition",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "disposition_reversal"
    signals["alpha_tag"] = "cgo_disposition"
    signals["capacity_tag"] = "medium"
    signals["defect_tags"] = "turnover_data_dependency;single_factor;no_trial_census_beyond_jk2bt_digest"

    daily = selected.groupby("trade_date").agg(n_names=("stock_code", "nunique")).reset_index()
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = STRATEGY_VERSION
    daily["source_quality"] = "research_derived"
    return signals, daily
