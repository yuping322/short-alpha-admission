"""Point-in-time RFScore7/PB10 and its STR ranking comparison."""
from __future__ import annotations
from typing import Any

from pathlib import Path

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from scipy.stats import rankdata

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .rfscore7_overlays import OVERLAY_IDS, market_adjustment
from .small_cap_universe import apply_universe_history

BASE_ID = "rfscore7_pb10_v1"
STR_ID = "rfscore7_pb10_str_v1"
VERSION = "v1"
HOLD_DAYS = 20
SEATS = 15
INDUSTRY_SEATS = int(SEATS * 0.30)
FAMILY = "rfscore7_pb10"
FINANCIALS = "rfscore7_financials"
KEY = ["stock_code", "trade_date"]
QUALITY_COLUMNS = ["rfscore", "roa_pct", "ocfoa", "margin_change", "turnover_change"]


def financial_score_history(financials: pd.DataFrame) -> pd.DataFrame:
    """Rescore the latest fiscal quarter as each publication or revision arrives."""
    data = financials.sort_values(["stock_code", "pub_date", "stat_date"]).copy()
    if (data.pub_date.le(data.stat_date).any() or not data.stat_date.dt.is_quarter_end.all()
            or data.duplicated(["stock_code", "pub_date", "stat_date"]).any()):
        raise ValueError("RFScore needs unique quarters and publication dates after fiscal period end")
    data["quarter"] = data.stat_date.dt.to_period("Q")
    result = []
    for code, statements in data.groupby("stock_code", sort=False):
        reports: dict[Any, Any] = {}
        for pub, update in statements.groupby("pub_date", sort=False):
            reports.update((row.quarter, row) for row in update.itertuples(index=False))
            latest = max(reports)
            quarters = [reports.get(latest - offset) for offset in range(6)]
            values = [np.nan] * len(QUALITY_COLUMNS)
            if all(q is not None for q in quarters):
                now, last, _, _, year, year_prior = quarters
                assert now is not None and last is not None and year is not None and year_prior is not None
                q_list: list[Any] = list(quarters)
                with np.errstate(divide="ignore", invalid="ignore"):
                    metrics = np.asarray([
                        now.roa_pct, year.roa_pct, now.gross_margin_pct, year.gross_margin_pct,
                        now.non_current_liabilities_cny, last.non_current_liabilities_cny,
                        now.revenue_cny, year.revenue_cny,
                        *[q.total_assets_cny for q in q_list],
                        *[q.operating_cashflow_cny for q in q_list[:4]],
                    ], dtype=np.float64)
                    if np.isfinite(metrics).all() and all(q.total_assets_cny > 0 for q in q_list):
                        ocfoa = float(sum(q.operating_cashflow_cny for q in q_list[:4]) / np.mean(
                            [q.total_assets_cny for q in q_list[:4]],
                        ))
                        current_turn = float(now.revenue_cny / np.mean([now.total_assets_cny, last.total_assets_cny]))
                        prior_turn = float(year.revenue_cny / np.mean([year.total_assets_cny, year_prior.total_assets_cny]))
                        roa_delta = float(now.roa_pct - year.roa_pct)
                        margin_delta = float(now.gross_margin_pct - year.gross_margin_pct)
                        turnover_delta = float(current_turn - prior_turn)
                        leverage_delta = float(
                            now.non_current_liabilities_cny / now.total_assets_cny
                            - last.non_current_liabilities_cny / last.total_assets_cny
                        )
                        flags = (
                            now.roa_pct > 0, roa_delta > 0, ocfoa > 0,
                            ocfoa > now.roa_pct / 100, leverage_delta < 0,
                            margin_delta > 0, turnover_delta > 0,
                        )
                        score = sum(1 for flag in flags if flag)
                        values = [float(score), float(now.roa_pct), ocfoa, margin_delta, turnover_delta]
            result.append((code, pub, latest.end_time.normalize(), *values))
    return pd.DataFrame(result, columns=["stock_code", "pub_date", "stat_date", *QUALITY_COLUMNS])


def salience_str(returns: pd.DataFrame, window: int = 20) -> pd.DataFrame:
    """Return salience-weighted minus unweighted return, ranking time states per stock."""
    market = returns.mean(axis=1)
    salience = returns.sub(market, axis=0).abs().div(
        returns.abs().add(market.abs(), axis=0) + 0.1,
    )
    scores = pd.DataFrame(np.nan, index=returns.index, columns=returns.columns)
    if len(returns) < window:
        return scores
    for code in returns:
        windows = sliding_window_view(returns[code].to_numpy(), window)
        states = sliding_window_view(salience[code].to_numpy(), window)
        ranks = rankdata(-states, axis=1, method="average")
        weights = np.power(0.7, ranks - 1)
        scores.loc[scores.index[window - 1:], code] = (
            (weights * windows).sum(axis=1) / weights.sum(axis=1) - windows.mean(axis=1)
        )
    return scores


def build_rfscore7_pb10(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    use_str: bool = False,
    overlay: str | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    del root
    strategy_id = OVERLAY_IDS[overlay] if overlay else STR_ID if use_str else BASE_ID
    warmup = str((pd.Timestamp(start) - pd.Timedelta(days=90)).date())
    histories = [
        data_provider.universe_history(pool, warmup, end).copy() for pool in ("csi300", "csi500")
    ]
    for history in histories:
        if history.empty or not pd.to_datetime(history.snapshot_date).lt(pd.Timestamp(start)).any():
            raise ValueError("RFScore requires pre-start PIT snapshots for both CSI300 and CSI500")
        # Snapshot dates have no release clocks. Use only strictly earlier snapshots.
        history["snapshot_date"] = pd.to_datetime(history.snapshot_date) + pd.Timedelta(days=1)
    codes = sorted(set(pd.concat(histories).stock_code))
    daily_req = DataRequest.build(warmup, end, codes)
    run_req = DataRequest.build(start, end, codes)
    quotes = data_provider.read("stock_daily", daily_req)
    if quotes.empty:
        raise ValueError("RFScore needs daily market data")
    quotes = quotes.loc[quotes.volume_shares.gt(0)].copy()
    panel = pd.concat([apply_universe_history(quotes, h) for h in histories]).drop_duplicates(KEY)
    if use_str:
        calendar = data_provider.read("trade_calendar", DataRequest.build(warmup, end))
        sessions = pd.Index(calendar.loc[calendar.is_open.astype(int).eq(1), "trade_date"]).unique().sort_values()
        closes = panel.pivot(index="trade_date", columns="stock_code", values="close").reindex(sessions)
        daily_returns = closes.where(closes.gt(0)).pct_change(fill_method=None)
        str_frame = salience_str(daily_returns).rename_axis(
            index="trade_date", columns="stock_code",
        ).stack().rename("str_value").reset_index()
        panel = panel.merge(str_frame, on=KEY, how="left", validate="one_to_one")
    panel = panel.loc[panel.trade_date.ge(pd.Timestamp(start)) & ~panel.stock_code.str.startswith("sh.688")]

    basic = data_provider.read("daily_basic", run_req)
    industry = data_provider.read("industry_pit", run_req)
    st = data_provider.read("st_flags_pit", run_req)
    listings = data_provider.read("stock_basic", DataRequest.build(stock_codes=codes))
    if "list_date" not in listings or "pe" not in basic:
        raise ValueError("RFScore requires listing dates and daily PE")
    listings = listings[["stock_code", "list_date"]].copy()
    listings["list_date"] = pd.to_datetime(listings.list_date.astype(str), errors="coerce")
    panel = (
        panel.merge(basic[KEY + ["pb", "pe"]], on=KEY, validate="one_to_one")
        .merge(st[KEY + ["is_st_pit"]], on=KEY, validate="one_to_one")
        .merge(listings, on="stock_code", validate="many_to_one")
    )
    panel = panel.loc[panel.is_st_pit.eq(False) & panel.trade_date.sub(panel.list_date).dt.days.ge(180)]

    financials = data_provider.read(FINANCIALS, DataRequest.build(end=end, stock_codes=codes))
    if financials.empty:
        raise ValueError("RFScore needs PIT financial history at research/rfscore7_financials.parquet")
    scores = financial_score_history(financials)
    panel["trade_date"] = panel.trade_date.astype("datetime64[ns]")
    scores["pub_date"] = scores.pub_date.astype("datetime64[ns]")
    panel = pd.merge_asof(
        panel.sort_values("trade_date"), scores.sort_values("pub_date"),
        by="stock_code", left_on="trade_date", right_on="pub_date", allow_exact_matches=False,
    )
    eligible = panel.loc[
        np.isfinite(panel.pb) & panel.pb.gt(0) & panel.pe.gt(0) & panel.pe.lt(100)
        & panel.roa_pct.gt(0.5) & panel.rfscore.notna()
    ].sort_values(["trade_date", "pb", "stock_code"]).copy()
    # Compute PB cutoffs on the full eligible pool before requiring a perfect score.
    grouped = eligible.groupby("trade_date", sort=False)
    rank = grouped.cumcount() + 1
    size = grouped.stock_code.transform("size")
    eligible["pb_bucket"] = np.select([rank.le(np.ceil(size * .10)), rank.le(np.ceil(size * .20))], [1, 2], 3)
    candidates = eligible.loc[eligible.rfscore.eq(7) & eligible.pb_bucket.le(2)].merge(
        industry[KEY + ["industry_l2"]], on=KEY, validate="one_to_one",
    )
    candidates = candidates.loc[candidates.industry_l2.notna() & candidates.industry_l2.ne("UNCLASSIFIED")].copy()
    if use_str:
        rank_columns = ["str_value", "roa_pct", "ocfoa", "margin_change", "turnover_change", "pb", "stock_code"]
        ascending = [True, False, False, False, False, True, True]
    else:
        rank_columns = ["roa_pct", "ocfoa", "margin_change", "turnover_change", "pb", "stock_code"]
        ascending = [False, False, False, False, True, True]
    candidates = candidates.sort_values(["trade_date", "pb_bucket", *rank_columns],
                                         ascending=[True, True, *ascending])
    sector_rank = candidates.groupby(["trade_date", "industry_l2"]).cumcount()
    selected = candidates.loc[sector_rank.lt(INDUSTRY_SEATS)].groupby("trade_date").head(SEATS).copy()
    selected["target_weight"] = 1 / SEATS
    selected["score_raw"] = selected.rfscore
    selected["score"] = 1 - selected.groupby("trade_date").cumcount() / SEATS
    selected["rank_pct"] = selected.groupby("trade_date").score.rank(pct=True)
    selected["known_at"] = data_provider.known_at(["stock_daily", "daily_basic"], selected.trade_date)
    selected["alpha_tag"] = strategy_id
    selected["industry_tag"] = selected.industry_l2
    selected["beta_tag"] = "csi300_csi500_equity"
    observations = candidates.assign(strategy_id=strategy_id, strategy_version=VERSION)
    if overlay in {"pmi", "pe", "rsrs"}:
        sizing = market_adjustment(data_provider, start, end, overlay)
        observations = observations.merge(sizing, on="trade_date", how="left", validate="many_to_one")
        selected = selected.merge(sizing, on="trade_date", how="left", validate="many_to_one")
        selected = selected.loc[selected.overlay_multiplier.gt(0)].copy()
        selected["target_weight"] *= selected.overlay_multiplier
    return normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        strategy_id, VERSION, HOLD_DAYS, "quality_value", "local_contract_v1", FINANCIALS,
        entry_model="next_vwap",
    ), observations
