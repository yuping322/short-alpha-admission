"""Shared helpers for the JoinQuant complement sleeves.

These functions are new. Existing strategy modules keep their own helpers so
a change here cannot move a live signal.
"""

from __future__ import annotations
from typing import Any

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataContractError, DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .industry_signals import attach_industry
from .quality_factors import merge_quality_into_panel
from .small_cap_universe import apply_universe_history, load_universe
from .strategy_utils import calendar_lookback_date, weekly_rebalance_mask

SPOILER_KEYWORDS = (
    "银行",
    "有色",
    "工业金属",
    "贵金属",
    "普钢",
    "特钢",
    "钢铁",
    "煤炭",
)

# fina_indicator contract: roe_waa and netprofit_yoy are percentage points.
# roa is pinned to the same unit. ocf_to_profit stays a dimensionless ratio.
ROE_MIN_PCT = 15.0
ROA_MIN_PCT = 10.0


def month_start_mask(trade_dates: pd.Series) -> pd.Series:
    """True on the first session of each calendar month present in the dates."""
    dates = pd.to_datetime(trade_dates)
    month_key = dates.dt.to_period("M").astype(str)
    first = dates.groupby(month_key).transform("min")
    return dates.eq(first)


def lookback_start(start: str, calendar_days: int) -> str:
    return calendar_lookback_date(start, calendar_days)


def excluded_board(stock_code: pd.Series) -> pd.Series:
    """STAR and Beijing boards are outside the SME-style sleeves."""
    text = stock_code.astype(str).str.strip()
    upper = text.str.upper()
    digits = upper.str.replace(r"^(?:SH|SZ|BJ)\.", "", regex=True).str.replace(
        r"\.(?:SH|SZ|BJ)$", "", regex=True
    )
    return (
        upper.str.startswith("BJ.")
        | upper.str.endswith(".BJ")
        | digits.str.startswith(("688", "689", "920", "8", "4"))
    )


def is_spoiler_industry(name: object) -> bool:
    text = "" if name is None or (isinstance(name, float) and np.isnan(name)) else str(name)
    return any(word in text for word in SPOILER_KEYWORDS)


def percent_cutoff(series: pd.Series, cutoff_percent: float) -> float:
    """Return a percentage-point cutoff.

    The fina contract stores roe_waa, roa and netprofit_yoy as percentage
    points. A release whose positive median is below 1.5 is a ratio (0.15
    rather than 15). The cutoff then scales by 100 so the same economic
    rule survives either storage. A mixed-unit column is not detected.
    """
    values = pd.to_numeric(series, errors="coerce").abs().replace(0, np.nan)
    median = values.median()
    if pd.notna(median) and float(median) < 1.5:
        return cutoff_percent / 100.0
    return cutoff_percent


def trend_score(log_price: np.ndarray) -> float:
    """Annualised log-price slope times R-squared. A flat line scores 0."""
    y = np.asarray(log_price, dtype=float)
    n = int(y.size)
    if n < 3 or not np.isfinite(y).all():
        return float("nan")
    x = np.arange(n, dtype=float)
    x_centered = x - x.mean()
    y_centered = y - y.mean()
    var_x = float(np.dot(x_centered, x_centered))
    var_y = float(np.dot(y_centered, y_centered))
    if var_x == 0.0 or var_y == 0.0:
        return 0.0
    covariance = float(np.dot(x_centered, y_centered))
    slope = covariance / var_x
    r2 = (covariance * covariance) / (var_x * var_y)
    annualized = float(np.exp(slope * 250.0) - 1.0)
    return annualized * r2


def rolling_trend_score(level: pd.Series, window: int) -> pd.Series:
    values = pd.to_numeric(level, errors="coerce").to_numpy(dtype=float)
    scores = np.full(values.shape, np.nan)
    for end in range(window - 1, len(values)):
        sample = values[end - window + 1:end + 1]
        if not np.isfinite(sample).all() or np.any(sample <= 0):
            continue
        scores[end] = trend_score(np.log(sample))
    return pd.Series(scores, index=level.index)


def classify_temperature(close: pd.Series) -> pd.Series:
    """Trailing 220-session market temperature.

    Cold when the last five closes sit near the 220-session low, hot when
    they sit near the high, warm when the last 60 sessions span more than
    20 percent above that low. Anything else keeps the previous state.
    The default before the first classification is warm. Index ``i`` uses
    closes ``[i-219, i]`` only.
    """
    values = pd.to_numeric(close, errors="coerce").to_numpy(dtype=float)
    labels: list[object] = [pd.NA] * len(values)
    state = "warm"
    for i, current in enumerate(values):
        if i < 219 or not np.isfinite(current):
            continue
        window = values[i - 219:i + 1]
        if not np.isfinite(window).all():
            continue
        low = float(window.min())
        high = float(window.max())
        last5 = float(window[-5:].mean())
        height = 0.5 if high <= low else (last5 - low) / (high - low)
        if height < 0.20:
            state = "cold"
        elif height > 0.90:
            state = "hot"
        else:
            recent_high = float(window[-60:].max())
            if low > 0 and recent_high / low > 1.20:
                state = "warm"
        labels[i] = state
    return pd.Series(labels, index=close.index, dtype="object")


def attach_known_at(frame: pd.DataFrame, provider: Any, datasets: list[str]) -> pd.DataFrame:
    out = frame.copy()
    implementation = getattr(type(provider), "known_at", None)
    if implementation is None or implementation is MarketDataProvider.known_at:
        out["known_at"] = "T_close"
        return out
    stamped = provider.known_at(datasets, out["trade_date"])
    out["known_at"] = pd.Series(stamped, index=out.index).to_numpy()
    return out


def emit_signals(
    selected: pd.DataFrame,
    *,
    strategy_id: str,
    version: str,
    hold_days: int,
    signal_type: str,
    source_artifact: str,
    defect_tags: str,
    beta_tag: str,
    alpha_tag: str,
    provider: Any,
    datasets: list[str],
    daily_columns: dict[str, str] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()
    frame = attach_known_at(selected, provider, datasets)
    frame["target_weight"] = 1.0
    if "score" not in frame.columns:
        frame["score"] = 0.0
    frame["score_raw"] = frame["score"]
    frame["rank_pct"] = frame.groupby("trade_date")["score"].rank(pct=True, method="average")
    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}),
        strategy_id,
        version,
        hold_days,
        signal_type,
        "external_unverified",
        source_artifact,
        entry_model="next_vwap",
    )
    signals["beta_tag"] = beta_tag
    signals["alpha_tag"] = alpha_tag
    signals["capacity_tag"] = "small"
    signals["defect_tags"] = defect_tags
    aggregations: dict[str, tuple[str, str]] = {"n_names": ("stock_code", "nunique")}
    if daily_columns:
        aggregations.update({name: (column, "first") for name, column in daily_columns.items()})
    daily = frame.groupby("trade_date").agg(**aggregations).reset_index()
    daily["strategy_id"] = strategy_id
    daily["strategy_version"] = version
    daily["source_quality"] = "external_unverified"
    return signals, daily


def signal_window(panel: pd.DataFrame, start: str) -> pd.DataFrame:
    return panel.loc[pd.to_datetime(panel["trade_date"]).ge(pd.Timestamp(start))].copy()


def take_with_industry_cap(
    day: pd.DataFrame,
    *,
    score_column: str,
    top_n: int,
    per_industry: int,
) -> pd.DataFrame:
    chosen: list[int] = []
    counts: dict[str, int] = {}
    ordered = day.sort_values([score_column, "stock_code"], ascending=[False, True])
    for index, row in ordered.iterrows():
        industry = str(row["industry_l2"])
        if counts.get(industry, 0) >= per_industry:
            continue
        chosen.append(index)
        counts[industry] = counts.get(industry, 0) + 1
        if len(chosen) >= top_n:
            break
    if not chosen:
        return day.iloc[0:0].copy()
    return day.loc[chosen].copy()


def read_dataset(provider: Any, dataset: str, request: DataRequest) -> pd.DataFrame:
    try:
        frame = provider.read(dataset, request)
    except (DataContractError, KeyError, NotImplementedError, FileNotFoundError):
        return pd.DataFrame()
    if frame is None or not isinstance(frame, pd.DataFrame):
        return pd.DataFrame()
    return frame


def load_price_panel(
    provider: Any,
    start: str,
    end: str | None,
    *,
    stock_codes: list[str] | None,
    lookback_days: int,
    require_basics: bool,
) -> tuple[pd.DataFrame, DataRequest]:
    request = DataRequest.build(
        start=lookback_start(start, lookback_days),
        end=end,
        stock_codes=stock_codes or (),
    )
    prices = provider.read("stock_daily", request)
    if prices is None or prices.empty:
        return pd.DataFrame(), request
    prices = prices.copy()
    prices["trade_date"] = pd.to_datetime(prices["trade_date"])
    prices["stock_code"] = prices["stock_code"].astype(str)
    # The provider already converted vendor lots into shares. The legacy
    # orthogonal-factor panels call this share count "volume".
    if "volume" not in prices and "volume_shares" in prices:
        prices["volume"] = prices["volume_shares"]
    if require_basics:
        basics = provider.read("daily_basic", request)
        if basics is None or basics.empty or not {"stock_code", "trade_date"}.issubset(basics.columns):
            raise ValueError("daily_basic is required")
        basics = basics.copy()
        basics["trade_date"] = pd.to_datetime(basics["trade_date"])
        basics["stock_code"] = basics["stock_code"].astype(str)
        extra = [column for column in basics.columns if column not in set(prices.columns)]
        prices = prices.merge(
            basics[["stock_code", "trade_date", *extra]],
            on=["stock_code", "trade_date"],
            how="left",
        )
    prices = prices.sort_values(["stock_code", "trade_date"]).drop_duplicates(
        ["stock_code", "trade_date"], keep="last",
    )
    return prices.reset_index(drop=True), request


def attach_fina(panel: pd.DataFrame, provider: Any, end: str | None, columns: tuple[str, ...], codes: list[str] | None) -> pd.DataFrame:
    request = DataRequest.build(start="2010-01-01", end=end, stock_codes=codes or ())
    return merge_quality_into_panel(panel, provider, request, required_columns=columns)


def universe_codes(provider: Any, pool: str, start: str, end: str | None) -> tuple[list[str], pd.DataFrame]:
    codes, history = load_universe(provider, pool, start, end)
    return list(codes), history


def apply_pool(panel: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    return apply_universe_history(panel, history)


def with_industry(panel: pd.DataFrame, provider: Any, request: DataRequest) -> pd.DataFrame:
    """Attach SW L2 membership.

    Names Shenwan never classifies (most Beijing listings) are removed before
    the coverage check. They would otherwise fail the 95% gate and then be
    dropped as UNKNOWN anyway. A name whose first membership date is after
    some of its sessions stays in the panel and is UNKNOWN on those sessions.
    """
    if panel.empty:
        return attach_industry(panel, provider, request)
    events = read_dataset(provider, "industry_pit", DataRequest.build(end=request.end))
    scoped = panel
    if not events.empty and "stock_code" in events.columns:
        classified = set(events["stock_code"].astype(str))
        if classified:
            scoped = panel.loc[panel["stock_code"].astype(str).isin(classified)].copy()
    if scoped.empty:
        return attach_industry(scoped, provider, request)
    codes = tuple(sorted(scoped["stock_code"].astype(str).unique()))
    industry_request = DataRequest.build(
        start=request.start,
        end=request.end,
        stock_codes=codes,
        columns=request.columns,
    )
    return attach_industry(scoped, provider, industry_request)


def mark_tradable_flags(panel: pd.DataFrame, provider: Any) -> pd.DataFrame:
    """Flag STAR/Beijing boards and static ST names. Missing stock_basic is not a name."""
    out = panel.copy()
    out["excluded_board"] = excluded_board(out["stock_code"])
    codes = sorted(out["stock_code"].unique())
    used_pit_st = False
    if not out.empty and "trade_date" in out.columns:
        dates = pd.to_datetime(out["trade_date"], errors="coerce")
        start_s = dates.min().strftime("%Y-%m-%d") if dates.notna().any() else None
        end_s = dates.max().strftime("%Y-%m-%d") if dates.notna().any() else None
        try:
            st_pit = read_dataset(provider, "st_flags_pit", DataRequest.build(start=start_s, end=end_s, stock_codes=codes))
        except (DataContractError, KeyError, NotImplementedError):
            st_pit = pd.DataFrame()
        if not st_pit.empty and {"stock_code", "trade_date", "is_st_pit"}.issubset(st_pit.columns):
            st_map = st_pit[["stock_code", "trade_date", "is_st_pit"]].copy()
            st_map["_st_dt"] = pd.to_datetime(st_map["trade_date"], errors="coerce").dt.normalize()
            st_map = st_map.drop_duplicates(["stock_code", "_st_dt"], keep="last")
            out["_st_dt"] = dates.dt.normalize()
            out = out.merge(st_map[["stock_code", "_st_dt", "is_st_pit"]], on=["stock_code", "_st_dt"], how="left")
            default_st = not st_map["is_st_pit"].fillna(False).astype(bool).all()
            out["is_st"] = out["is_st_pit"].fillna(default_st).astype(bool)
            out = out.drop(columns=["_st_dt", "is_st_pit"], errors="ignore")
            used_pit_st = True
    if not used_pit_st:
        basic = read_dataset(provider, "stock_basic", DataRequest.build(stock_codes=codes))
        st_codes: set[str] = set()
        if not basic.empty and {"stock_code", "is_st_static"}.issubset(basic.columns):
            flagged = basic["is_st_static"].fillna(False).astype(bool)
            st_codes = set(basic.loc[flagged, "stock_code"].astype(str))
        out["is_st"] = out["stock_code"].isin(st_codes)
    out["listed_sessions"] = out.groupby("stock_code").cumcount() + 1
    if "amount_cny" in out.columns:
        out["_amount"] = pd.to_numeric(out["amount_cny"], errors="coerce")
    else:
        out["_amount"] = np.nan
    out["amount_ma20"] = out.groupby("stock_code")["_amount"].transform(
        lambda series: series.rolling(20, min_periods=20).mean(),
    )
    return out.drop(columns=["_amount"])


def rebalance_dates(dates: pd.Series, frequency: str) -> pd.Series:
    if frequency == "weekly":
        return weekly_rebalance_mask(dates)
    if frequency == "monthly":
        return month_start_mask(dates)
    raise ValueError(f"unsupported rebalance frequency: {frequency}")
