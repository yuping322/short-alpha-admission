"""Research-only sizing signals and a causal version of the entry overlay."""
from __future__ import annotations

import numpy as np
import pandas as pd


def market_overlays(index: pd.DataFrame, pmi: pd.DataFrame | None = None) -> pd.DataFrame:
    """Score three independent overlays on the index calendar, available after its close."""
    daily = index.copy()
    daily["trade_date"] = pd.to_datetime(daily.trade_date, errors="raise").dt.normalize()
    if daily.empty or daily.trade_date.isna().any() or daily.trade_date.duplicated().any():
        raise ValueError("index input needs unique dates and at least one row")
    daily = daily.sort_values("trade_date")
    high = pd.to_numeric(daily.get("high", pd.Series(np.nan, index=daily.index)), errors="raise")
    low = pd.to_numeric(daily.get("low", pd.Series(np.nan, index=daily.index)), errors="raise")
    pe = pd.to_numeric(daily.get("pe_ratio", pd.Series(np.nan, index=daily.index)), errors="raise")
    if (high.notna().ne(low.notna()) | (low.notna() & ~(
        np.isfinite(high) & np.isfinite(low) & low.gt(0) & high.ge(low)
    ))).any():
        raise ValueError("index has invalid high/low prices")
    if (pe.notna() & ~(np.isfinite(pe) & pe.gt(0))).any():
        raise ValueError("index PE must be a positive point-in-time valuation")

    # N=18 OLS fits, using only previous slopes to standardise against M=600.
    x, y = low.rolling(18), high.rolling(18)
    slope = x.cov(high).div(x.var().where(lambda v: v.gt(0)))
    r_squared = y.corr(low).pow(2).clip(0, 1)
    history = slope.shift(1).rolling(600)
    daily["rsrs_score"] = (slope - history.mean()).div(history.std(ddof=0).replace(0, np.nan)) * r_squared
    daily["rsrs_pass"] = daily.rsrs_score.ge(0).astype("boolean").where(daily.rsrs_score.notna())

    past_pe = pe.shift(1).rolling(250)
    daily["pe_zscore"] = (pe - past_pe.mean()).div(past_pe.std(ddof=0).replace(0, np.nan))
    z = daily.pe_zscore
    daily["pe_equity_weight"] = np.select(
        [z.lt(-1.5), z.lt(-0.5), z.lt(0.5), z.lt(1.5), z.ge(1.5)],
        [.95, .75, .50, .25, .05], default=np.nan,
    )

    if pmi is None:
        return daily.assign(pub_date=pd.NaT, pmi=np.nan, pmi_pass=pd.array([pd.NA] * len(daily), dtype="boolean"))
    return daily.merge(pmi_filter(daily.trade_date, pmi), on="trade_date", validate="one_to_one")


def pmi_filter(dates: pd.Series, pmi: pd.DataFrame) -> pd.DataFrame:
    daily = pd.DataFrame({"trade_date": pd.to_datetime(dates).astype("datetime64[ns]")}).sort_values("trade_date")
    releases = pmi[["pub_date", "pmi"]].copy()
    releases["pub_date"] = pd.to_datetime(releases.pub_date, errors="raise").dt.normalize().astype("datetime64[ns]")
    if releases.empty or releases.pub_date.isna().any() or releases.pub_date.duplicated().any():
        raise ValueError("PMI input needs unique publication dates and at least one row")
    releases["pmi"] = pd.to_numeric(releases.pmi, errors="raise")
    if not releases.pmi.between(0, 100).all():
        raise ValueError("PMI must be on the 0–100 scale")
    out = pd.merge_asof(daily, releases.sort_values("pub_date"), left_on="trade_date",
                        right_on="pub_date", allow_exact_matches=False)
    # Treat missing or stale observations as unknown instead of closing the gate.
    fresh = out.trade_date.sub(out.pub_date).dt.days.le(62)
    out["pmi_pass"] = out.pmi.ge(50).astype("boolean").where(fresh)
    return out


_ENTRY_WEIGHTS = {
    "rsi": .08, "macd_hist": .08, "stoch_kd": .07, "cci": .06, "willr": .06,
    "adx": .05, "plus_di_minus_di": .05, "mfi": .07, "obv_slope": .06, "adosc": .06,
    "bb_pos": .07, "atr_pct": .06, "mom": .07, "trix": .08, "ultosc": .08,
}
ENTRY_PROFILES = {
    "general": {},
    "trend": {"macd_hist": .10, "adx": .08, "plus_di_minus_di": .08, "trix": .10, "mom": .09},
    "reversal": {"rsi": .10, "stoch_kd": .10, "willr": .09, "cci": .10, "bb_pos": .10},
}


def entry_scores(bars: pd.DataFrame, profile: str = "general") -> pd.Series:
    """Port the source pandas indicators, rating each closed bar against past bars."""
    close, high, low, volume = (bars[col] for col in ("close", "high", "low", "volume_shares"))
    band = high - low + 1e-9
    distance = (close - low.rolling(14).min()) / (high.rolling(14).max() - low.rolling(14).min() + 1e-9)
    moving_14 = close.rolling(14)
    moving_20 = close.rolling(20)
    feature = pd.DataFrame({
        "rsi": close.pct_change(6, fill_method=None).rolling(14).mean(),
        "macd_hist": close.ewm(span=12).mean() - close.ewm(span=26).mean(),
        "stoch_kd": (close - low.rolling(9).min()) / (high.rolling(9).max() - low.rolling(9).min() + 1e-9),
        "cci": (close - moving_14.mean()) / (moving_14.std() + 1e-9),
        "willr": distance,
        "adx": 0.5,
        "plus_di_minus_di": close.pct_change(3, fill_method=None),
        "mfi": (close.diff().fillna(0) * volume).rolling(14).mean(),
        "obv_slope": (np.sign(close.diff().fillna(0)) * volume).cumsum().diff(5),
        "adosc": ((close - low) - (high - close)) / band * volume,
        "bb_pos": (close - moving_20.mean()) / (moving_20.std() + 1e-9),
        "atr_pct": -(high - low).rolling(14).mean() / (close + 1e-9),
        "mom": close.pct_change(10, fill_method=None),
        "trix": close.ewm(span=15).mean().pct_change(fill_method=None),
        "ultosc": (close - low.rolling(7).min()) / (high.rolling(7).max() - low.rolling(7).min() + 1e-9),
    }).replace([np.inf, -np.inf], np.nan)
    history = feature.shift(1).rolling(240, min_periods=20)
    lo = history.quantile(.03)
    hi = history.quantile(.97)
    scaled = feature.sub(lo).div((hi - lo).replace(0, np.nan)).clip(0, 1).fillna(.5)
    weights = pd.Series(_ENTRY_WEIGHTS | ENTRY_PROFILES[profile])
    scores = scaled.mul(weights).sum(axis=1) / weights.sum()
    return scores.where(feature.mom.shift(1).rolling(20, min_periods=20).count().eq(20))
