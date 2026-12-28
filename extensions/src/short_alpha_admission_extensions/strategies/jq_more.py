"""Ten additional complement sleeves.

Each one is a separate strategy id at weight zero. Formulas that lost money
on the same Tushare window are not included. None of these functions reads
or edits a live engine.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.market_data import DataRequest

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    excluded_board,
    load_price_panel,
    mark_tradable_flags,
    rebalance_dates,
    signal_window,
    universe_codes,
    with_industry,
)

HOLD_DAYS = 20
VERSION = "v1"

LOW_BETA_ID = "csi300_low_beta_v1"
LOW_IVOL_ID = "csi300_low_ivol_v1"
REL_REV_20_ID = "csi300_industry_relative_reversal_20d_v1"
REL_REV_60_ID = "csi300_industry_relative_reversal_60d_v1"
MEGA_ID = "csi300_mega10_v1"
CASH_CSI_ID = "csi300_cash_earnings_yield_v1"
CASH_BROAD_ID = "cash_earnings_yield_v1"
SKEW_ID = "csi300_low_skew_v1"
REL_PB_ID = "industry_relative_pb_v1"
FSCORE_ID = "piotroski_like_v1"


def _emit(selected, provider, strategy_id, datasets, defect_tags, alpha_tag, beta_tag):
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    return emit_signals(
        selected,
        strategy_id=strategy_id,
        version=VERSION,
        hold_days=HOLD_DAYS,
        signal_type="window",
        source_artifact=strategy_id,
        defect_tags=defect_tags,
        beta_tag=beta_tag,
        alpha_tag=alpha_tag,
        provider=provider,
        datasets=datasets,
    )


def _load(provider, start, end, *, pool: str | None, lookback: int, with_sw: bool):
    codes: list[str] = []
    history = pd.DataFrame()
    if pool:
        codes, history = universe_codes(provider, pool, start, end)
    panel, request = load_price_panel(
        provider, start, end,
        stock_codes=codes or None,
        lookback_days=lookback,
        require_basics=True,
    )
    if panel.empty:
        return panel, history, request
    if pool:
        panel = apply_pool(panel, history)
    if panel.empty:
        return panel, history, request
    panel = mark_tradable_flags(panel, provider)
    panel = panel.loc[~panel["is_st"].fillna(False)].copy()
    if with_sw:
        panel = with_industry(panel, provider, request)
    return panel, history, request


def _month_dates(panel: pd.DataFrame, start: str) -> list[pd.Timestamp]:
    window = signal_window(panel, start)
    if window.empty:
        return []
    flags = rebalance_dates(window["trade_date"], "monthly")
    return [pd.Timestamp(day) for day in sorted(window.loc[flags.to_numpy(), "trade_date"].unique())]


def _wide(panel: pd.DataFrame, column: str) -> pd.DataFrame:
    return panel.pivot(index="trade_date", columns="stock_code", values=column).sort_index()


def _slice(frame: pd.DataFrame, day: pd.Timestamp, sessions: int) -> pd.DataFrame:
    dates = frame.index[frame.index <= day]
    return frame.loc[dates[-sessions:]]


def _market(returns: pd.DataFrame, caps: pd.Series) -> pd.Series:
    use = caps.reindex(returns.columns)
    good = use.gt(0) & use.notna()
    if int(good.sum()) < 5:
        return returns.mean(axis=1)
    weights = use[good]
    return returns.loc[:, good].mul(weights, axis=1).sum(axis=1) / float(weights.sum())


def _betas(returns: pd.DataFrame, market: pd.Series) -> pd.Series:
    x = market.to_numpy(dtype=float)
    betas = {}
    for code in returns.columns:
        y = returns[code].to_numpy(dtype=float)
        mask = np.isfinite(y) & np.isfinite(x)
        if int(mask.sum()) < 40:
            continue
        xx = x[mask]
        yy = y[mask]
        variance = float(xx.var(ddof=1))
        if not np.isfinite(variance) or variance <= 0:
            continue
        betas[code] = float(np.cov(yy, xx, ddof=1)[0, 1] / variance)
    return pd.Series(betas, dtype=float)


def _take(scores: pd.Series, top_n: int, min_names: int, higher: bool) -> pd.Series:
    clean = scores.replace([np.inf, -np.inf], np.nan).dropna()
    ordered = clean.sort_values(ascending=not higher)
    picked = ordered.head(top_n)
    if len(picked) < min_names:
        return picked.iloc[0:0]
    return picked


def _rows(day: pd.Timestamp, picked: pd.Series) -> pd.DataFrame:
    if picked.empty:
        return pd.DataFrame()
    return pd.DataFrame({
        "trade_date": day,
        "stock_code": picked.index.astype(str),
        "score": picked.to_numpy(),
    })


def _members(panel: pd.DataFrame, day: pd.Timestamp) -> list[str]:
    return panel.loc[panel["trade_date"].eq(day), "stock_code"].astype(str).tolist()


def _risk_picks(panel, start, *, kind: str, top_n: int, min_names: int) -> pd.DataFrame:
    if panel.empty:
        return pd.DataFrame()
    if "circ_mv_cny" not in panel.columns:
        raise ValueError("circ_mv_cny is required")
    close = _wide(panel, "close")
    circ = _wide(panel, "circ_mv_cny")
    parts = []
    for day in _month_dates(panel, start):
        codes = [code for code in _members(panel, day) if code in close.columns]
        if len(codes) < min_names or day not in close.index:
            continue
        history = _slice(close[codes], day, 121)
        if len(history) < 80:
            continue
        returns = history.pct_change().iloc[1:]
        caps = circ.loc[day].reindex(codes) if day in circ.index else pd.Series(dtype=float)
        market = _market(returns, caps)
        if kind == "beta":
            scores = -_betas(returns, market)
        elif kind == "ivol":
            beta = _betas(returns, market).reindex(returns.columns)
            fitted = pd.DataFrame(
                np.outer(market.to_numpy(dtype=float), beta.to_numpy(dtype=float)),
                index=returns.index,
                columns=returns.columns,
            )
            scores = -(returns - fitted).iloc[-60:].std(ddof=1)
        elif kind == "skew":
            scores = -returns.iloc[-60:].skew()
        else:
            raise ValueError(kind)
        parts.append(_rows(day, _take(scores, top_n, min_names, True)))
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


def build_csi300_low_beta(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=280, with_sw=False)
    if panel.empty:
        return _emit(panel, data_provider, LOW_BETA_ID, ["stock_daily"], "external_unverified", "low_beta", "csi300")
    selected = _risk_picks(panel, start, kind="beta", top_n=top_n, min_names=min_names)
    return _emit(
        selected, data_provider, LOW_BETA_ID,
        ["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "low_beta", "csi300",
    )


def build_csi300_low_ivol(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=280, with_sw=False)
    selected = _risk_picks(panel, start, kind="ivol", top_n=top_n, min_names=min_names)
    return _emit(
        selected, data_provider, LOW_IVOL_ID,
        ["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
        "market_model_not_ff3,static_st,external_unverified", "low_ivol", "csi300",
    )


def build_csi300_low_skew(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=280, with_sw=False)
    selected = _risk_picks(panel, start, kind="skew", top_n=top_n, min_names=min_names)
    return _emit(
        selected, data_provider, SKEW_ID,
        ["stock_daily", "daily_basic", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "low_skew", "csi300",
    )


def _relative_reversal(panel, start, window, top_n, min_names) -> pd.DataFrame:
    if panel.empty or "industry_l2" not in panel.columns:
        return pd.DataFrame()
    close = _wide(panel, "close")
    parts = []
    for day in _month_dates(panel, start):
        codes = [code for code in _members(panel, day) if code in close.columns]
        history = _slice(close[codes], day, window + 1)
        if len(history) < window + 1:
            continue
        ret = history.iloc[-1] / history.iloc[0] - 1.0
        industry = panel.loc[panel["trade_date"].eq(day)].drop_duplicates("stock_code").set_index("stock_code")["industry_l2"]
        industry = industry.reindex(ret.index)
        gap = ret - ret.groupby(industry).transform("mean")
        gap = gap[industry.notna() & industry.ne("UNKNOWN")]
        parts.append(_rows(day, _take(-gap, top_n, min_names, True)))
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


def build_csi300_rel_reversal_20d(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=80, with_sw=True)
    if panel.empty:
        return _emit(panel, data_provider, REL_REV_20_ID, ["stock_daily"], "external_unverified", "industry_relative_reversal_20d", "csi300")
    selected = _relative_reversal(panel, start, 20, top_n, min_names)
    return _emit(
        selected, data_provider, REL_REV_20_ID,
        ["stock_daily", "industry_pit", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "industry_relative_reversal_20d", "csi300",
    )


def build_csi300_rel_reversal_60d(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=160, with_sw=True)
    if panel.empty:
        return _emit(panel, data_provider, REL_REV_60_ID, ["stock_daily"], "external_unverified", "industry_relative_reversal_60d", "csi300")
    selected = _relative_reversal(panel, start, 60, top_n, min_names)
    return _emit(
        selected, data_provider, REL_REV_60_ID,
        ["stock_daily", "industry_pit", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "industry_relative_reversal_60d", "csi300",
    )


def build_csi300_mega10(root, start, end=None, *, data_provider, top_n=10, min_names=5, **kwargs):
    del root, kwargs
    panel, history, _request = _load(data_provider, start, end, pool="csi300", lookback=40, with_sw=False)
    if panel.empty:
        return _emit(panel, data_provider, MEGA_ID, ["stock_daily"], "external_unverified", "index_weight_concentration", "csi300")
    if history.empty or "weight" not in history.columns:
        weights = data_provider.read("universe_csi300_pit", DataRequest.build(start=start, end=end))
    else:
        weights = history
    if weights is None or weights.empty or "weight" not in getattr(weights, "columns", []):
        raise ValueError("CSI300 index weights are required")
    weights = weights.copy()
    weights["snapshot_date"] = pd.to_datetime(weights["snapshot_date"])
    weights["stock_code"] = weights["stock_code"].astype(str)
    weights["weight"] = pd.to_numeric(weights["weight"], errors="coerce")
    parts = []
    for day in _month_dates(panel, start):
        known = weights.loc[weights["snapshot_date"].le(day)]
        if known.empty:
            continue
        snap = known.loc[known["snapshot_date"].eq(known["snapshot_date"].max())]
        members = set(_members(panel, day))
        ranked = snap.loc[snap["stock_code"].isin(members)].dropna(subset=["weight"])
        ranked = ranked.sort_values(["weight", "stock_code"], ascending=[False, True]).drop_duplicates("stock_code")
        picked = ranked.head(top_n)
        if len(picked) < min_names:
            continue
        parts.append(pd.DataFrame({
            "trade_date": day,
            "stock_code": picked["stock_code"].to_numpy(),
            "score": picked["weight"].to_numpy(),
        }))
    selected = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return _emit(
        selected, data_provider, MEGA_ID,
        ["stock_daily", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "index_weight_concentration", "csi300",
    )


def _fina(provider, end) -> pd.DataFrame:
    frame = provider.read("fina_indicator", DataRequest.build(start="2010-01-01", end=end))
    if frame is None or frame.empty:
        raise ValueError("fina_indicator is required")
    frame = frame.copy()
    frame["stock_code"] = frame["stock_code"].astype(str)
    frame["pub_date"] = pd.to_datetime(frame["pub_date"])
    frame["stat_date"] = pd.to_datetime(frame.get("stat_date"))
    for column in ("roe_waa", "netprofit_yoy", "ocf_to_profit"):
        if column not in frame.columns:
            raise ValueError(f"fina_indicator.{column} is required")
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    median = frame["ocf_to_profit"].abs().median()
    if pd.notna(median) and median > 5:
        frame["ocf_to_profit"] = frame["ocf_to_profit"] / 100.0
    frame = frame.dropna(subset=["pub_date"]).sort_values(["stock_code", "stat_date", "pub_date"])
    frame = frame.drop_duplicates(["stock_code", "stat_date"], keep="last")
    frame["roe_delta"] = frame.groupby("stock_code")["roe_waa"].shift(4)
    frame["roe_delta"] = frame["roe_waa"] - frame["roe_delta"]
    return frame


def _latest_fina(fina: pd.DataFrame, day: pd.Timestamp) -> pd.DataFrame:
    known = fina.loc[fina["pub_date"].le(day)]
    if known.empty:
        return known
    return known.sort_values(["stock_code", "pub_date"]).groupby("stock_code", sort=False).tail(1)


def _broad_names(day_rows: pd.DataFrame) -> pd.DataFrame:
    rows = day_rows.loc[~excluded_board(day_rows["stock_code"])].copy()
    cap = pd.to_numeric(rows.get("circ_mv_cny"), errors="coerce")
    rows = rows.loc[cap.gt(0)]
    if rows.empty:
        return rows
    floor = pd.to_numeric(rows["circ_mv_cny"], errors="coerce").quantile(0.20)
    return rows.loc[pd.to_numeric(rows["circ_mv_cny"], errors="coerce").ge(floor)]


def _industry_cap(day: pd.Timestamp, frame: pd.DataFrame, column: str, higher: bool, top_n: int, per: int, min_names: int) -> pd.DataFrame:
    work = frame.dropna(subset=["industry_l2", column]).copy()
    work = work.loc[~work["industry_l2"].astype(str).isin(["UNKNOWN", "nan"])]
    work = work.sort_values([column, "stock_code"], ascending=[not higher, True])
    chosen = []
    counts: dict[str, int] = {}
    for row in work.itertuples(index=False):
        industry = str(row.industry_l2)
        if counts.get(industry, 0) >= per:
            continue
        chosen.append(row)
        counts[industry] = counts.get(industry, 0) + 1
        if len(chosen) >= top_n:
            break
    if len(chosen) < min_names:
        return pd.DataFrame()
    return pd.DataFrame({
        "trade_date": day,
        "stock_code": [row.stock_code for row in chosen],
        "score": [getattr(row, column) for row in chosen],
    })


def _cash_picks(panel, fina, start, *, restrict_codes: set[str] | None, top_n, per_industry, min_names) -> pd.DataFrame:
    parts = []
    pe_column = "pe_ttm" if "pe_ttm" in panel.columns else "pe"
    for day in _month_dates(panel, start):
        day_rows = panel.loc[panel["trade_date"].eq(day)].drop_duplicates("stock_code")
        if restrict_codes is not None:
            day_rows = day_rows.loc[day_rows["stock_code"].isin(restrict_codes)]
        else:
            day_rows = _broad_names(day_rows)
        latest = _latest_fina(fina, day)
        merged = day_rows.merge(latest[["stock_code", "roe_waa", "ocf_to_profit"]], on="stock_code", how="inner")
        pe = pd.to_numeric(merged[pe_column], errors="coerce")
        merged = merged.loc[merged["roe_waa"].gt(0) & merged["ocf_to_profit"].gt(0) & pe.gt(0)].copy()
        merged["cash_yield"] = merged["ocf_to_profit"] / pe.loc[merged.index]
        if restrict_codes is not None:
            picked = _take(merged.set_index("stock_code")["cash_yield"], top_n, min_names, True)
            parts.append(_rows(day, picked))
        else:
            parts.append(_industry_cap(day, merged, "cash_yield", True, top_n, per_industry, min_names))
    parts = [part for part in parts if not part.empty]
    if not parts:
        return pd.DataFrame()
    return pd.concat(parts, ignore_index=True)


def build_csi300_cash_earnings_yield(root, start, end=None, *, data_provider, top_n=20, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool="csi300", lookback=40, with_sw=False)
    if panel.empty:
        return _emit(panel, data_provider, CASH_CSI_ID, ["stock_daily"], "external_unverified", "cash_earnings_yield", "csi300")
    selected = _cash_picks(
        panel, _fina(data_provider, end), start,
        restrict_codes=set(panel["stock_code"].astype(str)),
        top_n=top_n, per_industry=20, min_names=min_names,
    )
    return _emit(
        selected, data_provider, CASH_CSI_ID,
        ["stock_daily", "daily_basic", "fina_indicator", "universe_csi300_pit", "stock_basic"],
        "static_st,external_unverified", "cash_earnings_yield", "csi300",
    )


def build_cash_earnings_yield(root, start, end=None, *, data_provider, top_n=30, min_names=5, per_industry=6, **kwargs):
    del root, kwargs
    panel, _history, request = _load(data_provider, start, end, pool=None, lookback=40, with_sw=True)
    if panel.empty:
        return _emit(panel, data_provider, CASH_BROAD_ID, ["stock_daily"], "external_unverified", "cash_earnings_yield", "broad")
    selected = _cash_picks(
        panel, _fina(data_provider, end), start,
        restrict_codes=None, top_n=top_n, per_industry=per_industry, min_names=min_names,
    )
    del request
    return _emit(
        selected, data_provider, CASH_BROAD_ID,
        ["stock_daily", "daily_basic", "fina_indicator", "industry_pit", "stock_basic"],
        "static_st,external_unverified", "cash_earnings_yield", "broad",
    )


def build_industry_relative_pb(root, start, end=None, *, data_provider, top_n=30, min_names=5, per_industry=6, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool=None, lookback=40, with_sw=True)
    if panel.empty:
        return _emit(panel, data_provider, REL_PB_ID, ["stock_daily"], "external_unverified", "industry_relative_pb", "broad")
    if "pb" not in panel.columns:
        raise ValueError("daily_basic.pb is required")
    parts = []
    for day in _month_dates(panel, start):
        day_rows = _broad_names(panel.loc[panel["trade_date"].eq(day)].drop_duplicates("stock_code"))
        day_rows = day_rows.loc[pd.to_numeric(day_rows["pb"], errors="coerce").gt(0)].copy()
        day_rows["pb"] = pd.to_numeric(day_rows["pb"], errors="coerce")
        median = day_rows.groupby("industry_l2")["pb"].transform("median")
        day_rows["rel_pb"] = day_rows["pb"] / median.replace(0, np.nan)
        parts.append(_industry_cap(day, day_rows, "rel_pb", False, top_n, per_industry, min_names))
    parts = [part for part in parts if not part.empty]
    selected = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    if not selected.empty:
        selected["score"] = -selected["score"]
    return _emit(
        selected, data_provider, REL_PB_ID,
        ["stock_daily", "daily_basic", "industry_pit", "stock_basic"],
        "static_st,external_unverified", "industry_relative_pb", "broad",
    )


def build_piotroski_like(root, start, end=None, *, data_provider, top_n=30, min_names=5, **kwargs):
    del root, kwargs
    panel, _history, _request = _load(data_provider, start, end, pool=None, lookback=40, with_sw=False)
    if panel.empty:
        return _emit(panel, data_provider, FSCORE_ID, ["stock_daily"], "external_unverified", "piotroski_like", "broad")
    fina = _fina(data_provider, end)
    parts = []
    for day in _month_dates(panel, start):
        day_rows = _broad_names(panel.loc[panel["trade_date"].eq(day)].drop_duplicates("stock_code"))
        latest = _latest_fina(fina, day)
        merged = day_rows.merge(
            latest[["stock_code", "roe_waa", "netprofit_yoy", "ocf_to_profit", "roe_delta"]],
            on="stock_code", how="inner",
        )
        pb = pd.to_numeric(merged["pb"], errors="coerce") if "pb" in merged.columns else pd.Series(np.nan, index=merged.index)
        median = pb[pb.gt(0)].median()
        points = (
            merged["roe_waa"].gt(0).astype(int)
            + merged["netprofit_yoy"].gt(0).astype(int)
            + merged["ocf_to_profit"].gt(0).astype(int)
            + merged["roe_delta"].gt(0).astype(int)
            + (pb.gt(0) & pb.lt(median)).astype(int)
        )
        chosen = merged.loc[points.ge(4) & pb.gt(0)].copy()
        chosen["cheap"] = -pb.loc[chosen.index]
        picked = _take(chosen.set_index("stock_code")["cheap"], top_n, min_names, True)
        parts.append(_rows(day, picked))
    parts = [part for part in parts if not part.empty]
    selected = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    return _emit(
        selected, data_provider, FSCORE_ID,
        ["stock_daily", "daily_basic", "fina_indicator", "stock_basic"],
        "five_point_not_nine,static_st,external_unverified", "piotroski_like", "broad",
    )


SPECS = (
    (LOW_BETA_ID, build_csi300_low_beta, "csi300_low_beta"),
    (LOW_IVOL_ID, build_csi300_low_ivol, "csi300_low_ivol"),
    (REL_REV_20_ID, build_csi300_rel_reversal_20d, "csi300_rel_reversal_20d"),
    (REL_REV_60_ID, build_csi300_rel_reversal_60d, "csi300_rel_reversal_60d"),
    (MEGA_ID, build_csi300_mega10, "csi300_mega10"),
    (CASH_CSI_ID, build_csi300_cash_earnings_yield, "csi300_cash_yield"),
    (CASH_BROAD_ID, build_cash_earnings_yield, "broad_cash_yield"),
    (SKEW_ID, build_csi300_low_skew, "csi300_low_skew"),
    (REL_PB_ID, build_industry_relative_pb, "industry_relative_pb"),
    (FSCORE_ID, build_piotroski_like, "piotroski_like"),
)
