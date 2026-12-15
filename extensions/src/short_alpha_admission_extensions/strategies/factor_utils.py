"""Shared factor transforms used by registered extension strategies."""
from __future__ import annotations

from typing import Literal

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore


def percentage_to_decimal(values: pd.Series) -> pd.Series:
    return values / 100.0


def attach_adjusted_close(panel: pd.DataFrame) -> pd.DataFrame:
    """Attach strictly causal ex-rights ``adj_close`` (and ``adj_ret1``) onto ``panel``.

    Uses exchange-reported ``pct_change`` (percentage points) when present so
    splits and cash dividends do not create artificial price drops in momentum,
    reversal, volatility, CGO reference-price, or OLS trend features.  Falls
    back transparently to raw ``close`` when ``pct_change`` is absent (such as
    in synthetic unit tests).  Preserves ``panel``'s row order and index.
    """
    if panel.empty or "close" not in panel.columns:
        return panel
    out = panel.copy()
    close = pd.to_numeric(out["close"], errors="coerce")
    if "pct_change" not in out.columns:
        out["adj_close"] = close
        out["adj_ret1"] = out.groupby("stock_code", sort=False)["adj_close"].pct_change(fill_method=None)
        return out
    orig_index = out.index
    order = out.sort_values(["stock_code", "trade_date"], kind="mergesort")
    c_ord = pd.to_numeric(order["close"], errors="coerce")
    pct_ret = pd.to_numeric(order["pct_change"], errors="coerce") / 100.0
    raw_ret = c_ord.groupby(order["stock_code"], sort=False).pct_change(fill_method=None)
    ret = pct_ret if pct_ret.notna().any() else raw_ret
    is_first = order.groupby("stock_code", sort=False).cumcount().eq(0)
    step = (1.0 + ret.where(~is_first, 0.0).fillna(0.0)).clip(lower=1e-6)
    cum = step.groupby(order["stock_code"], sort=False).cumprod()
    first_close = c_ord.groupby(order["stock_code"], sort=False).transform("first").fillna(1.0)
    adj_close = (first_close * cum).reindex(orig_index)
    adj_ret1 = ret.where(~is_first, np.nan).reindex(orig_index)
    out["adj_close"] = adj_close
    out["adj_ret1"] = adj_ret1
    return out


def filter_tradable_pit(
    panel: pd.DataFrame,
    data_provider: object,
    start: str,
    end: str | None,
) -> pd.DataFrame:
    """Exclude suspended bars and PIT ST stocks before top-K selection.

    Falls back gracefully if a synthetic test provider does not expose
    ``st_flags_pit``.
    """
    if panel.empty:
        return panel
    out = panel.copy()
    for col in ("volume_shares", "volume", "amount_cny"):
        if col in out.columns:
            vals = pd.to_numeric(out[col], errors="coerce")
            # Keep rows where the column is NaN (not provided) or strictly positive
            out = out[vals.isna() | vals.gt(0.0)]
    if out.empty:
        return out
    from short_alpha_admission.market_data import DataContractError, DataRequest

    try:
        codes = sorted(out["stock_code"].dropna().astype(str).unique().tolist())
        st_df = data_provider.read("st_flags_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
    except (DataContractError, KeyError, NotImplementedError):
        st_df = None
    if st_df is not None and not st_df.empty and "is_st_pit" in st_df.columns:
        st = st_df[["stock_code", "trade_date", "is_st_pit"]].copy()
        st["trade_date"] = pd.to_datetime(st["trade_date"], errors="coerce").dt.normalize()
        st = st.drop_duplicates(["stock_code", "trade_date"], keep="last")
        out["_st_dt"] = pd.to_datetime(out["trade_date"], errors="coerce").dt.normalize()
        out = out.merge(
            st.rename(columns={"trade_date": "_st_dt"}),
            on=["stock_code", "_st_dt"],
            how="left",
        )
        default_st = not st["is_st_pit"].fillna(False).astype(bool).all()
        out = out[~out["is_st_pit"].fillna(default_st).astype(bool)]
        out = out.drop(columns=["_st_dt", "is_st_pit"], errors="ignore")
    return out.reset_index(drop=True)


def rolling_amount_factor(panel: pd.DataFrame) -> pd.Series:
    amount = panel.groupby("stock_code", group_keys=False)["amount_cny"].transform(
        lambda values: values.rolling(5, min_periods=2).mean(),
    )
    return (-amount).fillna(0.0)


def rolling_reversal_factor(panel: pd.DataFrame) -> pd.Series:
    returns = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(
        percentage_to_decimal,
    )
    cumulative = returns.groupby(panel["stock_code"], group_keys=False).transform(
        lambda values: values.rolling(20, min_periods=5).apply(
            lambda window: np.prod(1 + window) - 1, raw=True,
        ),
    )
    return (-cumulative).fillna(0.0)


def rolling_low_volatility_factor(panel: pd.DataFrame) -> pd.Series:
    returns = panel.groupby("stock_code", group_keys=False)["pct_change"].transform(
        percentage_to_decimal,
    )
    volatility = returns.groupby(panel["stock_code"], group_keys=False).transform(
        lambda values: values.rolling(20, min_periods=5).std(),
    )
    return (-volatility).fillna(0.0)


def cross_sectional_standardize(values: pd.Series, groups: pd.Series) -> pd.Series:
    return values.groupby(groups, group_keys=False).transform(
        lambda group: (group - group.mean()) / (group.std() + 1e-10),
    )


def daily_rank_ic(
    frame: pd.DataFrame,
    factor_columns: list[str],
    forward_return_column: str = "fwd_ret",
    min_stocks: int = 30,
) -> pd.DataFrame:
    from scipy.stats import spearmanr

    records: list[dict[str, object]] = []
    for trade_date in sorted(frame["trade_date"].unique()):
        cross_section = frame.loc[frame["trade_date"].eq(trade_date)].dropna(
            subset=[*factor_columns, forward_return_column],
        )
        if len(cross_section) < min_stocks:
            continue
        row: dict[str, object] = {"trade_date": trade_date}
        for column in factor_columns:
            factor = cross_section[column].to_numpy()
            forward = cross_section[forward_return_column].to_numpy()
            valid = np.isfinite(factor) & np.isfinite(forward)
            if valid.sum() < min_stocks:
                row[column] = 0.0
                continue
            factor = factor[valid]
            forward = forward[valid]
            if np.ptp(factor) == 0 or np.ptp(forward) == 0:
                row[column] = 0.0
                continue
            value, _ = spearmanr(factor, forward)
            row[column] = float(value) if np.isfinite(value) else 0.0
        records.append(row)
    return (
        pd.DataFrame(records).set_index("trade_date")
        if records else pd.DataFrame()
    )


def mature_daily_ic(
    daily_ic: pd.DataFrame,
    trade_dates: pd.DatetimeIndex,
    horizon: int,
) -> pd.DataFrame:
    """Move every forward-return label to its first observable trade date."""
    if daily_ic.empty or horizon < 1:
        return daily_ic.copy()
    dates = pd.DatetimeIndex(pd.to_datetime(trade_dates)).sort_values().unique()
    label_dates = pd.DatetimeIndex(pd.to_datetime(daily_ic.index))
    positions = dates.get_indexer(label_dates)
    valid = (positions >= 0) & ((positions + horizon) < len(dates))
    if not valid.any():
        return pd.DataFrame(
            columns=daily_ic.columns,
            index=pd.DatetimeIndex([], name="available_date"),
        )
    matured = daily_ic.iloc[np.flatnonzero(valid)].copy()
    matured.index = dates.take(positions[valid] + horizon)
    matured.index.name = "available_date"
    return matured.sort_index()


def rolling_ic(
    daily_ic_frame: pd.DataFrame, *, halflife: int = 7, min_periods: int = 20,
) -> pd.DataFrame:
    return daily_ic_frame.ewm(
        halflife=halflife, min_periods=min_periods, ignore_na=True,
    ).mean()


def ic_weights(
    values: np.ndarray,
    *,
    method: str = "positive",
    min_weight: float = 0.05,
    max_weight: float = 0.70,
) -> np.ndarray:
    clean = np.nan_to_num(values.copy(), nan=0.0)
    weights = np.maximum(clean, 0) if method == "positive" else clean
    total = weights.sum()
    weights = weights / total if total > 0 else np.ones(len(clean)) / len(clean)
    weights = np.clip(weights, min_weight, max_weight)
    return weights / weights.sum()


def zscore_components(
    panel: pd.DataFrame, components: dict[str, pd.Series], *, require_complete: bool = False,
) -> pd.DataFrame:
    for name, values in components.items():
        panel[name] = values.groupby(panel["trade_date"], group_keys=False).transform(zscore)
    panel["score"] = panel[list(components)].mean(axis=1, skipna=not require_complete)
    return panel


def select_top(panel: pd.DataFrame, top_n: int) -> pd.DataFrame:
    selected = (
        panel.dropna(subset=["score"])
        .sort_values(["trade_date", "score"], ascending=[True, False])
        .groupby("trade_date", group_keys=False)
        .head(top_n)
        .copy()
    )
    selected["rank_pct"] = selected.groupby("trade_date")["score"].rank(pct=True)
    selected["target_weight"] = 1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    return selected


def rolling_price_volume_correlation(
    panel: pd.DataFrame, *, window: int = 20, min_periods: int = 10,
) -> pd.Series:
    pieces = [
        group["close"].rolling(window, min_periods=min_periods).corr(group["volume_shares"])
        for _, group in panel.groupby("stock_code", sort=False)
    ]
    return (
        pd.concat(pieces).reindex(panel.index)
        if pieces else pd.Series(index=panel.index, dtype=float)
    )


def lagged_momentum_20d(
    panel: pd.DataFrame, *, fill_value: float | None = None,
) -> pd.Series:
    momentum = panel.groupby("stock_code", group_keys=False)["close"].transform(
        lambda values: values.shift(1) / values.shift(21).replace(0, np.nan) - 1.0,
    )
    return momentum.fillna(fill_value) if fill_value is not None else momentum


def flow_technical_factor(panel: pd.DataFrame) -> pd.Series:
    flow = pd.to_numeric(panel.get("flow_intensity"), errors="coerce")
    correlation = panel.get("pv_corr20")
    has_flow = flow.notna()
    has_correlation = correlation.notna()
    result = pd.Series(0.0, index=panel.index)
    both = has_flow & has_correlation
    result[both] = (flow[both] - correlation[both]) / 2.0
    result[has_flow & ~has_correlation] = flow[has_flow & ~has_correlation]
    result[~has_flow & has_correlation] = -correlation[~has_flow & has_correlation]
    return result


def industry_neutralize(
    frame: pd.DataFrame, value_col: str, industry_col: str = "industry_l2",
) -> pd.DataFrame:
    neutral_col = f"{value_col}_neutral"
    frame[neutral_col] = np.nan
    has_industry = frame[industry_col].notna()
    for trade_date in sorted(frame["trade_date"].unique()):
        mask = frame["trade_date"].eq(trade_date) & has_industry
        if mask.sum() < 5:
            frame.loc[mask, neutral_col] = frame.loc[mask, value_col]
            continue
        cross_section = frame.loc[mask]
        values = cross_section[value_col].to_numpy()
        industries = cross_section[industry_col].to_numpy()
        result = np.zeros(len(cross_section), dtype=float)
        for industry in np.unique(industries):
            industry_mask = industries == industry
            result[industry_mask] = (
                values[industry_mask]
                if industry_mask.sum() < 3
                else values[industry_mask] - np.mean(values[industry_mask])
            )
        frame.loc[mask, neutral_col] = result
    return frame


def attach_complete_industry(
    panel: pd.DataFrame,
    industry: pd.DataFrame,
    *,
    min_coverage: float = 0.95,
) -> pd.DataFrame:
    """Attach point-in-time SW2021 industry membership without lookahead.

    Supports BOTH daily-expanded industry tables (exact ``(stock_code, trade_date)``
    rows) AND compact change-event tables (where each row marks an effective
    reclassification date) via backward ``merge_asof`` on ``trade_date`` by
    ``stock_code``.

    Fails closed when ``industry_pit`` is empty, missing required columns,
    contains duplicate ``(stock_code, trade_date)`` keys, or covers less than
    ``min_coverage`` (default 95%) of panel rows. Isolated unclassified symbols
    (e.g. stocks whose first vendor record appears later) are tagged ``UNKNOWN``
    so downstream industry buckets never leak future classifications.
    """
    if industry is None or industry.empty:
        raise ValueError("industry_pit is required")
    ind = industry.copy()
    if "industry_l2" not in ind.columns:
        fallback = pd.Series(pd.NA, index=ind.index, dtype="object")
        if "l2_name" in ind.columns:
            fallback = fallback.fillna(ind["l2_name"])
        if "industry" in ind.columns:
            fallback = fallback.fillna(ind["industry"])
        if fallback.notna().any():
            ind["industry_l2"] = fallback
    keys = ["stock_code", "trade_date"]
    required = {*keys, "industry_l2"}
    missing_columns = sorted(required.difference(ind.columns))
    if missing_columns:
        raise ValueError(f"industry_pit is required; missing columns={missing_columns}")

    ind = ind[["stock_code", "trade_date", "industry_l2"]].copy()
    ind["trade_date"] = pd.to_datetime(ind["trade_date"], errors="coerce").astype("datetime64[ns]")
    ind = ind.dropna(subset=["stock_code", "trade_date"])
    duplicates = ind.duplicated(keys, keep=False)
    if duplicates.any():
        raise ValueError(f"industry_pit contains duplicate stock/date rows: {int(duplicates.sum())}")
    # Treat blank strings as missing so they cannot pass coverage checks.
    ind_str = ind["industry_l2"].astype("string").str.strip()
    ind.loc[ind_str.isna() | ind_str.eq(""), "industry_l2"] = pd.NA

    if panel.empty:
        out = panel.copy()
        out["industry_l2"] = pd.Series(dtype="object")
        return out

    left = panel.copy()
    orig_order_col = "__attach_industry_orig_order__"
    left[orig_order_col] = np.arange(len(left), dtype=np.int64)
    left_trade_date_orig = left["trade_date"]
    left["_asof_trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce").astype("datetime64[ns]")
    if "industry_l2" in left.columns:
        left = left.drop(columns=["industry_l2"])

    valid_left_mask = left["stock_code"].notna() & left["_asof_trade_date"].notna()
    left_valid = left.loc[valid_left_mask].sort_values(["_asof_trade_date", "stock_code"])
    ind_sorted = ind.rename(columns={"trade_date": "_asof_trade_date"}).sort_values(
        ["_asof_trade_date", "stock_code"]
    )
    merged_valid = pd.merge_asof(
        left_valid,
        ind_sorted,
        on="_asof_trade_date",
        by="stock_code",
        direction="backward",
    )
    if (~valid_left_mask).any():
        left_invalid = left.loc[~valid_left_mask].copy()
        left_invalid["industry_l2"] = pd.NA
        merged = pd.concat([merged_valid, left_invalid], ignore_index=True)
    else:
        merged = merged_valid

    merged = merged.sort_values(orig_order_col).drop(columns=[orig_order_col, "_asof_trade_date"])
    merged.index = panel.index
    merged["trade_date"] = left_trade_date_orig

    missing = merged["industry_l2"].isna() | merged["industry_l2"].astype(str).str.strip().eq("")
    if missing.any():
        coverage = float((~missing).mean())
        if coverage < min_coverage:
            sample = merged.loc[missing, ["stock_code", "trade_date"]].head(5).to_dict("records")
            raise ValueError(
                "industry_pit coverage is incomplete for the factor panel: "
                f"coverage={coverage:.1%}, missing={int(missing.sum())}, sample={sample}"
            )
        merged.loc[missing, "industry_l2"] = "UNKNOWN"
    return merged


def merge_required_features(
    panel: pd.DataFrame,
    features: pd.DataFrame,
    columns: list[str],
    *,
    dataset_id: str,
    coverage: Literal["complete", "complete_keys", "available"] = "complete",
) -> pd.DataFrame:
    """Join required point-in-time features under an explicit coverage policy.

    ``complete`` is for safety-critical contracts where every candidate row
    and every requested value must be evidenced. ``complete_keys`` requires a
    source row for every candidate key while permitting source-defined nullable
    values (for example PE is legitimately null for loss-making companies).
    ``available`` is for naturally sparse feeds: rows without complete evidence
    are removed and therefore cannot become eligible. Empty datasets, missing
    schema, and duplicate keys always fail closed.
    """
    if coverage not in {"complete", "complete_keys", "available"}:
        raise ValueError(f"unsupported coverage policy: {coverage}")
    keys = ["stock_code", "trade_date"]
    required = {*keys, *columns}
    missing_columns = sorted(required.difference(features.columns))
    if features.empty or missing_columns:
        detail = f"; missing columns={missing_columns}" if missing_columns else ""
        raise ValueError(f"{dataset_id} is required{detail}")
    duplicates = features.duplicated(keys, keep=False)
    if duplicates.any():
        raise ValueError(f"{dataset_id} contains duplicate stock/date rows: {int(duplicates.sum())}")
    evidence_column = "__required_source_row_present__"
    if evidence_column in panel.columns or evidence_column in features.columns:
        raise ValueError(f"reserved merge column is present: {evidence_column}")
    evidenced = features[[*keys, *columns]].copy()
    evidenced[evidence_column] = True
    merged = panel.merge(
        evidenced, on=keys, how="left", validate="many_to_one",
    )
    missing_rows = merged[evidence_column].isna()
    missing_values = merged[columns].isna().any(axis=1)
    missing = missing_rows if coverage == "complete_keys" else missing_values
    if missing.any() and coverage in {"complete", "complete_keys"}:
        sample = merged.loc[missing, keys].head(5).to_dict("records")
        raise ValueError(
            f"{dataset_id} coverage is incomplete: missing={int(missing.sum())}, sample={sample}"
        )
    merged = merged.drop(columns=[evidence_column])
    return merged.loc[~missing].copy() if coverage == "available" else merged


def merge_complete_features(
    panel: pd.DataFrame,
    features: pd.DataFrame,
    columns: list[str],
    *,
    dataset_id: str,
) -> pd.DataFrame:
    """Backward-compatible name for the strict feature join.

    Older tests and extension consumers used ``merge_complete_features`` before
    the helper gained the explicit ``coverage`` policy.  Keep that import
    stable while making the safe default unambiguous: complete coverage is
    required and partial rows fail closed.
    """
    return merge_required_features(
        panel, features, columns, dataset_id=dataset_id, coverage="complete",
    )




def merge_pit_roe(
    panel: pd.DataFrame,
    data_provider: object,
    lookback_start: str,
    end: str | None,
    *,
    strategy_id: str = "strategy",
) -> pd.DataFrame:
    """Attach strictly point-in-time ROE (``pub_date <= trade_date`` and ``pub_date >= stat_date``)."""
    from short_alpha_admission.market_data import DataRequest

    fina_start = (pd.Timestamp(lookback_start) - pd.Timedelta(days=400)).strftime("%Y-%m-%d")
    fina = data_provider.read("fina_indicator", DataRequest.build(start=fina_start, end=end))
    if fina is None or fina.empty:
        raise ValueError(f"fina_indicator is required for {strategy_id}")
    df = fina.copy()
    pub_col = next((c for c in ("pub_date", "ann_date", "f_ann_date") if c in df.columns), None)
    roe_col = next((c for c in ("roe", "roe_waa", "roe_dt") if c in df.columns), None)
    if pub_col is None or roe_col is None or "stock_code" not in df.columns:
        raise ValueError(f"fina_indicator missing pub/ann_date or roe column for {strategy_id}")

    df["pub_date"] = pd.to_datetime(df[pub_col], errors="coerce").astype("datetime64[ns]")
    df["roe_pit"] = pd.to_numeric(df[roe_col], errors="coerce")
    if "stat_date" in df.columns:
        df["stat_date"] = pd.to_datetime(df["stat_date"], errors="coerce").astype("datetime64[ns]")
        df = df.dropna(subset=["stock_code", "pub_date", "stat_date"])
        df = df.loc[df["pub_date"] >= df["stat_date"]].copy()
        df = df.sort_values(["pub_date", "stat_date"])
    else:
        df = df.dropna(subset=["stock_code", "pub_date"]).sort_values(["pub_date"])

    df = df.drop_duplicates(["stock_code", "pub_date"], keep="last")
    if "stat_date" in df.columns and not df.empty:
        df = df.sort_values(["stock_code", "pub_date", "stat_date"])
        stat_ns = df["stat_date"].astype("int64")
        cummax_stat = stat_ns.groupby(df["stock_code"], sort=False).cummax()
        df = df.loc[stat_ns.ge(cummax_stat)].copy()
    left = panel.copy()
    left["trade_date"] = pd.to_datetime(left["trade_date"], errors="coerce").astype("datetime64[ns]")
    merged = pd.merge_asof(
        left.sort_values(["trade_date", "stock_code"]),
        df[["stock_code", "pub_date", "roe_pit"]].sort_values(["pub_date", "stock_code"]),
        left_on="trade_date",
        right_on="pub_date",
        by="stock_code",
        direction="backward",
    )
    return merged.drop(columns=["pub_date"], errors="ignore")


__all__ = [
    "merge_pit_roe",
    "attach_complete_industry",
    "cross_sectional_standardize",
    "daily_rank_ic",
    "flow_technical_factor",
    "industry_neutralize",
    "ic_weights",
    "mature_daily_ic",
    "merge_complete_features",
    "merge_required_features",
    "percentage_to_decimal",
    "lagged_momentum_20d",
    "rolling_amount_factor",
    "rolling_low_volatility_factor",
    "rolling_ic",
    "rolling_price_volume_correlation",
    "rolling_reversal_factor",
    "select_top",
    "zscore_components",
]
