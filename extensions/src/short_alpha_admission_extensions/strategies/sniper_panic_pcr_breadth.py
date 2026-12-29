"""Low-frequency panic + Option PCR + market-breadth sniper strategy (v1).

The research card describes 50ETF PCR. The option_pcr provider contract
only supplies a daily ratio, possibly aggregated across underlyings.
Preserve that series and disclose the unverified identity. Earlier replay
results cannot establish performance after signal changes.

=== Trigger mechanism (OR-union, strictly causal at T after close) ===
  - ``pcr_ext``: provider PCR volume exceeds its strictly lagged
    [T-60..T-1] mean + 1.5*std OR >= its lagged [T-60..T-1] 90th percentile.
  - ``pcr_weak``: ``pcr_ext`` AND (``breadth20 < 0.35`` OR ``csi1000_ret5 <= -0.025``).
  - ``breadth_only``: ``breadth20 < 0.18`` AND ``csi1000_ret5 <= -0.04``.
  - ``trigger_t = pcr_weak | breadth_only``.
  - Graceful PCR fallback: when ``allow_pcr_fallback=True`` and ``option_pcr``
    is absent, empty, or stale by more than ``pcr_max_stale_days`` trading days,
    automatically falls back to ``breadth_only`` and tags ``pcr_fallback_breadth_only``.

=== Volatility scaling (optional, strictly causal at T) ===
  - When ``use_hs300_vol_scale=True``, scales daily target weights by
    ``clip(0.18 / Vol20, 0.20, 1.0)`` where ``Vol20`` is annualized 20-day
    realized volatility of ``benchmark_hs300`` (falling back to ``benchmark_zz500``
    or ``benchmark_csi1000`` if unavailable).

=== Stock selection on trigger days ===
  - PIT tradable A-share base: non-STAR, non-B, non-BJ, non-ST (PIT),
    ``hist_bars >= 60``, ``close >= 3.0``, ``amt20 >= 60M CNY``, not locked
    at down-limit.
  - Fundamental & oversold filter: ``ep > 0``, PIT ``roe > 0``
    (``ann_date <= trade_date`` & ``ann_date >= stat_date``), ``ret5 <= -0.05``.
  - Cross-sectional score: ``0.50 * z(-ret5) + 0.25 * winsor_z(ep) + 0.25 * z(-vol60)``.
  - Top ``top_n=40`` stocks, ``hold_days=5``, sparse-safe weighting
    ``vol_scale / max(n_selected, top_n)`` (never renormalizes sparse days to 100%).
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .factor_utils import merge_pit_roe


STRATEGY_ID = "sniper_panic_pcr_breadth_v1"
STRATEGY_VERSION = "v1"
DEFAULT_TOP_N = 40
DEFAULT_HOLD_DAYS = 5
DEFAULT_MIN_AMOUNT_20D = 60_000_000.0
DEFAULT_PCR_MAX_STALE_DAYS = 5
DEFAULT_VOL_TARGET = 0.18
DEFAULT_VOL_MIN_SCALE = 0.20
_WARMUP_CALENDAR_DAYS = 160


def _cs_zscore(series: pd.Series, dates: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    grouped = numeric.groupby(dates)
    mean = grouped.transform("mean")
    std = grouped.transform("std").replace(0.0, np.nan)
    return ((numeric - mean) / std).clip(-3.0, 3.0)


def _cs_winsor_zscore(
    series: pd.Series,
    dates: pd.Series,
    lo: float = 0.01,
    hi: float = 0.99,
) -> pd.Series:
    numeric = pd.to_numeric(series, errors="coerce")
    grouped = numeric.groupby(dates)
    ql = grouped.transform("quantile", lo)
    qh = grouped.transform("quantile", hi)
    return _cs_zscore(numeric.clip(lower=ql, upper=qh), dates)


def _merge_pit_roe(
    panel: pd.DataFrame,
    data_provider: MarketDataProvider,
    lookback_start: str,
    end: str | None,
) -> pd.DataFrame:
    """Backward-compatible wrapper around shared ``factor_utils.merge_pit_roe``."""
    return merge_pit_roe(panel, data_provider, lookback_start, end, strategy_id=STRATEGY_ID)


def _read_optional_dataset(
    data_provider: MarketDataProvider,
    dataset_id: str,
    request: DataRequest,
) -> pd.DataFrame | None:
    try:
        df = data_provider.read(dataset_id, request)
    except Exception:
        return None
    if df is None or df.empty:
        return None
    return df


def _compute_vol_scale(
    data_provider: MarketDataProvider,
    lookback_start: str,
    end: str | None,
    *,
    target_vol: float = DEFAULT_VOL_TARGET,
    min_scale: float = DEFAULT_VOL_MIN_SCALE,
    max_scale: float = 1.0,
) -> dict[pd.Timestamp, float]:
    """Compute strictly causal daily volatility scaler ``clip(target_vol / Vol20, min_scale, max_scale)``."""
    req = DataRequest.build(start=lookback_start, end=end)
    bench = None
    for dataset_id in ("benchmark_hs300", "benchmark_zz500", "benchmark_csi1000"):
        bench = _read_optional_dataset(data_provider, dataset_id, req)
        if bench is not None and "trade_date" in bench.columns and "close" in bench.columns:
            break
    if bench is None:
        return {}
    b = bench[["trade_date", "close"]].copy()
    b["trade_date"] = pd.to_datetime(b["trade_date"], errors="coerce").astype("datetime64[ns]")
    b["close"] = pd.to_numeric(b["close"], errors="coerce")
    b = b.dropna(subset=["trade_date", "close"]).drop_duplicates("trade_date", keep="last").sort_values("trade_date")
    b["ret1"] = b["close"].pct_change(1, fill_method=None)
    vol20 = b["ret1"].rolling(20, min_periods=10).std() * np.sqrt(252.0)
    scale = (float(target_vol) / vol20.replace(0.0, np.nan)).clip(lower=float(min_scale), upper=float(max_scale))
    scale = scale.fillna(float(max_scale))
    return dict(zip(b["trade_date"], scale.astype(float)))


def _compute_trigger_dates(
    panel: pd.DataFrame,
    tradable_mask: pd.Series,
    data_provider: MarketDataProvider,
    lookback_start: str,
    end: str | None,
    *,
    allow_pcr_fallback: bool = True,
    pcr_max_stale_days: int = DEFAULT_PCR_MAX_STALE_DAYS,
    diagnostics: list[pd.DataFrame] | None = None,
) -> tuple[set[pd.Timestamp], bool]:
    """Compute strictly causal OR-union trigger dates using lagged [T-60..T-1] PCR window.

    Returns ``(trigger_dates, used_pcr_fallback)``.
    """
    req = DataRequest.build(start=lookback_start, end=end)
    bench = data_provider.read("benchmark_csi1000", req)
    if bench is None or bench.empty:
        raise ValueError(f"benchmark_csi1000 is required for {STRATEGY_ID}")

    b = bench.copy()
    b["trade_date"] = pd.to_datetime(b["trade_date"], errors="coerce").astype("datetime64[ns]")
    b = b.dropna(subset=["trade_date"]).drop_duplicates("trade_date", keep="last").sort_values("trade_date")
    b["close"] = pd.to_numeric(b["close"], errors="coerce")
    b["ret5"] = b["close"].pct_change(5, fill_method=None)

    # ma20 is built on the causal adjusted series. Raw prices are reserved
    # for the tradability floor and price limits, never for this comparison.
    sub = panel.loc[tradable_mask, ["trade_date", "adj_close", "ma20"]].dropna()
    breadth = sub.adj_close.gt(sub.ma20).groupby(sub.trade_date).agg(["mean", "size"])
    reg = b[["trade_date", "ret5"]].join(
        breadth.rename(columns={"mean": "breadth20", "size": "breadth_count"}),
        on="trade_date",
    ).reset_index(drop=True)
    reg["breadth_count"] = reg.breadth_count.fillna(0).astype(int)
    reg["breadth_only"] = reg.breadth20.lt(0.18) & reg.ret5.le(-0.04)

    pcr = _read_optional_dataset(data_provider, "option_pcr", req)
    reg["pcr_source"] = "option_pcr_underlying_unverified"
    reg["pcr_volume"] = np.nan
    if pcr is not None and not pcr.empty and "pcr_volume" in pcr:
        days = pd.to_datetime(pcr.trade_date, errors="raise")
        if days.hasnans or days.duplicated().any():
            raise ValueError("invalid or duplicate option_pcr session")
        values = pd.to_numeric(pcr.pcr_volume, errors="coerce")
        reg["pcr_volume"] = reg.trade_date.map(values.where(np.isfinite(values) & values.ge(0)).set_axis(days))
    # Rolling window is in benchmark sessions, not the last 60 non-null prints.
    volume = reg.pcr_volume
    reg["pcr_history_n"] = volume.shift().rolling(60, min_periods=0).count().astype(int)
    lag = volume.shift().rolling(60, min_periods=20)
    reg["pcr_q90_lag60"] = lag.quantile(0.90)
    reg["pcr_z60_lag"] = (volume - lag.mean()) / lag.std().replace(0, np.nan)
    age = reg.index.to_series() - reg.index.to_series().where(volume.notna()).ffill()
    reg["pcr_reason"] = np.select(
        [age.isna(), age.gt(pcr_max_stale_days), volume.isna(), reg.pcr_q90_lag60.isna()],
        ["absent", "stale", "missing", "warmup"], default="available",
    )
    if not allow_pcr_fallback:
        if volume.isna().all():
            raise ValueError(f"option_pcr is required for {STRATEGY_ID}")
        if age.iloc[-1] > pcr_max_stale_days:
            raise ValueError(f"option_pcr is stale by {int(age.iloc[-1])} sessions for {STRATEGY_ID}")
    reg["pcr_fallback"] = reg.pcr_reason.ne("available")
    extreme = reg.pcr_z60_lag.gt(1.5) | volume.ge(reg.pcr_q90_lag60)
    reg["pcr_weak"] = extreme & (reg.breadth20.lt(0.35) | reg.ret5.le(-0.025))
    reg["trigger"] = (reg.pcr_weak | reg.breadth_only) & reg.breadth_count.gt(0)
    if diagnostics is not None:
        diagnostics.append(reg)
    return set(reg.loc[reg.trigger, "trade_date"]), bool(reg.pcr_fallback.any())


def build_sniper_panic_pcr_breadth(
    root: Path,
    start: str,
    end: str | None,
    *,
    top_n: int = DEFAULT_TOP_N,
    hold_days: int = DEFAULT_HOLD_DAYS,
    min_amount_20d: float = DEFAULT_MIN_AMOUNT_20D,
    allow_pcr_fallback: bool = True,
    pcr_max_stale_days: int = DEFAULT_PCR_MAX_STALE_DAYS,
    use_hs300_vol_scale: bool = True,
    data_provider: MarketDataProvider,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build strictly causal panic + PCR + breadth sniper signals (v1)."""
    del root, kwargs
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=_WARMUP_CALENDAR_DAYS)).strftime("%Y-%m-%d")
    req = DataRequest.build(start=lookback_start, end=end)
    prices = data_provider.read("stock_daily", req)
    if prices is None or prices.empty:
        return pd.DataFrame(), pd.DataFrame()
    basic = data_provider.read("daily_basic", req)
    if basic is None or basic.empty:
        raise ValueError(f"daily_basic is required for {STRATEGY_ID}")

    keep_p = [c for c in ("stock_code", "trade_date", "close", "amount_cny", "volume", "down_limit", "pct_change") if c in prices.columns]
    panel = prices[keep_p].copy()
    panel["trade_date"] = pd.to_datetime(panel["trade_date"], errors="coerce").astype("datetime64[ns]")
    basic = basic.copy()
    basic["trade_date"] = pd.to_datetime(basic["trade_date"], errors="coerce").astype("datetime64[ns]")
    keep_b = [c for c in ("stock_code", "trade_date", "pe_ttm", "circ_mv_cny") if c in basic.columns]
    basic = basic[keep_b].drop_duplicates(["stock_code", "trade_date"], keep="last")
    panel = panel.merge(basic, on=["stock_code", "trade_date"], how="left")

    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)
    panel["close"] = pd.to_numeric(panel["close"], errors="coerce")
    panel["amount_cny"] = pd.to_numeric(panel["amount_cny"], errors="coerce")
    from .factor_utils import attach_adjusted_close

    panel = attach_adjusted_close(panel)
    g = panel.groupby("stock_code", group_keys=False)
    panel["ret1"] = panel["adj_ret1"]
    panel["ret5"] = g["adj_close"].pct_change(5, fill_method=None)
    panel["ma20"] = panel.groupby("stock_code")["adj_close"].rolling(20, min_periods=12).mean().reset_index(level=0, drop=True)
    panel["vol60"] = panel.groupby("stock_code")["ret1"].rolling(60, min_periods=30).std().reset_index(level=0, drop=True)
    panel["amt20"] = panel.groupby("stock_code")["amount_cny"].rolling(20, min_periods=10).mean().reset_index(level=0, drop=True)
    panel["hist_bars"] = g.cumcount() + 1

    codes = panel["stock_code"].fillna("")
    is_star = codes.str.contains(r"\.68[89]\d{3}", na=False)
    is_b = codes.str.contains(r"\.(?:200|900)\d{3}", na=False)
    is_bj = codes.str.startswith("bj.", na=False)
    pe = pd.to_numeric(panel.get("pe_ttm"), errors="coerce")
    panel["ep"] = np.where((pe > 0) & (pe < 300), 1.0 / pe, np.nan)

    base_tradable = (
        (~is_star) & (~is_b) & (~is_bj)
        & (panel["hist_bars"] >= 60)
        & (panel["close"] >= 3.0)
        & (panel["amt20"] >= float(min_amount_20d))
    )

    # Apply PIT ST exclusion on base tradable symbols before computing breadth & triggers
    cand_codes = sorted(panel.loc[base_tradable, "stock_code"].dropna().unique())
    if cand_codes:
        from short_alpha_admission.market_data import DataContractError

        try:
            st_df = data_provider.read(
                "st_flags_pit",
                DataRequest.build(start=lookback_start, end=end, stock_codes=cand_codes),
            )
        except (DataContractError, KeyError, NotImplementedError):
            st_df = None
        if st_df is not None and not st_df.empty and "is_st_pit" in st_df.columns:
            st_df = st_df[["stock_code", "trade_date", "is_st_pit"]].copy()
            st_df["trade_date"] = pd.to_datetime(st_df["trade_date"], errors="coerce").astype("datetime64[ns]")
            st_df = st_df.drop_duplicates(["stock_code", "trade_date"], keep="last")
            panel = panel.merge(st_df, on=["stock_code", "trade_date"], how="left")
            # A partial daily table cannot infer an unknown flag from later sessions.
            base_tradable &= ~panel["is_st_pit"].astype("boolean").fillna(True)

    diagnostics = []
    trigger_dates, _ = _compute_trigger_dates(
        panel,
        base_tradable,
        data_provider,
        lookback_start,
        end,
        allow_pcr_fallback=allow_pcr_fallback,
        pcr_max_stale_days=pcr_max_stale_days,
        diagnostics=diagnostics,
    )
    eval_start = pd.Timestamp(start)
    detail = diagnostics[0].loc[lambda x: x.trade_date.ge(eval_start)].copy()
    if end is not None:
        detail = detail.loc[detail.trade_date.le(pd.Timestamp(end))].copy()
    trigger_dates = trigger_dates.intersection(detail.trade_date)
    detail = detail.reset_index(drop=True)
    detail["strategy_id"] = STRATEGY_ID
    detail["strategy_version"] = STRATEGY_VERSION
    detail["source_quality"] = "local_contract_v1"
    detail["n_names"] = 0
    if not trigger_dates:
        return pd.DataFrame(), detail

    vol_scale_map = (
        _compute_vol_scale(data_provider, lookback_start, end)
        if use_hs300_vol_scale else {}
    )

    # Restrict to trigger days before merging PIT ROE (fast & exact)
    trig_panel = panel.loc[base_tradable & panel["trade_date"].isin(trigger_dates)].copy()
    if trig_panel.empty:
        return pd.DataFrame(), detail

    trig_panel = merge_pit_roe(trig_panel, data_provider, lookback_start, end, strategy_id=STRATEGY_ID)
    if "down_limit" not in trig_panel.columns or trig_panel["down_limit"].isna().all():
        trig_codes = sorted(trig_panel["stock_code"].dropna().unique())
        lim = _read_optional_dataset(
            data_provider,
            "stk_limit",
            DataRequest.build(start=start, end=end, stock_codes=trig_codes),
        )
        if lim is not None and not lim.empty and "down_limit" in lim.columns:
            lim = lim[["stock_code", "trade_date", "down_limit"]].copy()
            lim["trade_date"] = pd.to_datetime(lim["trade_date"], errors="coerce").astype("datetime64[ns]")
            lim = lim.drop_duplicates(["stock_code", "trade_date"], keep="last")
            trig_panel = trig_panel.drop(columns=["down_limit"], errors="ignore").merge(
                lim, on=["stock_code", "trade_date"], how="left",
            )
    down_lim = (
        pd.to_numeric(trig_panel.get("down_limit"), errors="coerce")
        if "down_limit" in trig_panel.columns
        else pd.Series(np.nan, index=trig_panel.index)
    )
    not_locked_dn = ~(down_lim.notna() & (trig_panel["close"] <= down_lim * 1.005))

    stock_mask = (
        trig_panel["ep"].gt(0)
        & trig_panel["roe_pit"].gt(0)
        & trig_panel["ret5"].le(-0.05)
        & trig_panel["vol60"].gt(0)
        & not_locked_dn
    )
    elig = trig_panel.loc[stock_mask].copy()
    if elig.empty:
        return pd.DataFrame(), detail

    td = elig["trade_date"]
    elig["score"] = (
        0.50 * _cs_zscore(-elig["ret5"], td)
        + 0.25 * _cs_winsor_zscore(elig["ep"], td)
        + 0.25 * _cs_zscore(-elig["vol60"], td)
    )
    elig = elig.dropna(subset=["score"]).copy()
    if elig.empty:
        return pd.DataFrame(), detail

    parts: list[pd.DataFrame] = []
    for sig_date, grp in elig.groupby("trade_date", sort=True):
        chosen = grp.sort_values(["score", "stock_code"], ascending=[False, True]).head(int(top_n)).copy()
        if chosen.empty:
            continue
        # Sparse-safe weighting: never renormalize sparse trigger days above 1/top_n
        denom = float(max(len(chosen), int(top_n)))
        scale = float(vol_scale_map.get(pd.Timestamp(sig_date), 1.0)) if use_hs300_vol_scale else 1.0
        chosen["signal_date"] = sig_date
        chosen["target_weight"] = scale / denom
        chosen["hold_days"] = int(hold_days)
        chosen["vol_scale"] = scale
        parts.append(chosen)

    if not parts:
        return pd.DataFrame(), detail

    out = pd.concat(parts, ignore_index=True)
    out["rank_pct"] = out.groupby("signal_date")["score"].rank(pct=True)
    out["pcr_source"] = out.signal_date.map(detail.set_index("trade_date").pcr_source)
    known_fn = getattr(data_provider, "known_at", None)
    if callable(known_fn):
        deps = ["stock_daily", "daily_basic", "benchmark_csi1000", "fina_indicator"]
        fallback = out.signal_date.map(detail.set_index("trade_date").pcr_fallback)
        for missing, days in out.groupby(fallback):
            sources = deps if missing else [*deps, "option_pcr"]
            # Providers may return a fresh RangeIndex for each subset.
            out.loc[days.index, "known_at"] = known_fn(sources, days.signal_date.reset_index(drop=True)).array
    signals = normalise_signals(
        out,
        STRATEGY_ID,
        STRATEGY_VERSION,
        int(hold_days),
        "window",
        "local_contract_v1",
        f"local_tushare:{STRATEGY_ID}",
        entry_model="next_vwap",
    )
    signals["beta_tag"] = "sniper_panic_event"
    signals["alpha_tag"] = "pcr_breadth_oversold_rebound"
    signals["capacity_tag"] = "liquid_all_a_60m"
    signals["defect_tags"] = "sparse_panic_event_trigger"
    fallback = pd.to_datetime(signals.signal_date).map(detail.set_index("trade_date").pcr_fallback)
    signals.loc[fallback, "defect_tags"] += ";pcr_fallback_breadth_only"
    daily = out.groupby("signal_date", as_index=False).agg(
        n_names=("stock_code", "nunique"),
        mean_score=("score", "mean"),
        vol_scale=("vol_scale", "first"),
    ).rename(columns={"signal_date": "trade_date"})
    daily = detail.drop(columns="n_names").merge(daily, how="left", on="trade_date", validate="one_to_one")
    daily["n_names"] = daily.n_names.fillna(0).astype(int)
    return signals, daily
