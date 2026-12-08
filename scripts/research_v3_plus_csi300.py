"""Train and replay the frozen V3-Plus CSI 300 adaptation on SAA research inputs."""
from __future__ import annotations

import argparse
from dataclasses import replace
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
from unittest.mock import patch

import pandas as pd

import research_large_mid_alpha as engine
from research_csi500_index_core import WINDOWS
from research_large_mid_stock_only import POLICIES
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission_extensions.strategies.v3_plus_csi300 import (
    HORIZON, MODEL_WEIGHT, STRATEGY_ID, UPSTREAM_REVISION, VERSION, blend_score,
)

INDEX = "000300.SH"
BENCHMARK = "H00300.CSI"
ORIGINAL = engine.score_candidates
POLICY = POLICIES["rank_retention_60d"]
VARIANTS = ("baseline", "v3_5d", "v3_20d", "v3_20d_trad", "v3_20d_blend")
EVENTS = {
    "untouched_2021": "index_events_2021_april.csv",
    "undisturbed_history": "index_events_two_pools_early.csv",
    "development": "index_events.csv",
}


def load_research_panel(root: Path, events: Path):
    calendars = [
        pd.read_parquet(root / "trade_cal" / name, columns=["cal_date"])
        for name in ("historical_2021.parquet", "historical.parquet", "sse.parquet")
    ]
    dates = sorted(set(pd.concat(calendars).cal_date))
    dates = [d for d in dates if "20200901" <= d <= WINDOWS["development"][1]]
    windows = {}
    all_members = []
    for window, event in EVENTS.items():
        start, end, warmup, anchor, calendar = WINDOWS[window]
        sessions, bench = engine.load_sessions(
            root, end, start=start, warmup=warmup, scopes=(INDEX,), calendar_file=calendar,
        )
        members = engine.constituent_history(
            root, events / event, sessions, start=start, anchor=anchor, scopes=(INDEX,),
        )
        all_members.append(members)
        windows[window] = bench
    members = pd.concat(all_members, ignore_index=True)
    raw_market = engine.daily_panel(root, set(members.ts_code), dates)
    joined = members.merge(
        raw_market.reset_index(), on=engine.DAY, how="left", validate="one_to_one",
    )
    pool = engine.add_industry(root, joined).set_index("trade_date")
    return dates, raw_market, pool, windows


def make_features(dates, market, pool, cfg, upstream_features):
    raw = market.reset_index().sort_values(["ts_code", "trade_date"])
    adjusted_close = raw.price_factor.where(raw.price_factor.gt(0)).groupby(raw.ts_code).cumprod()
    adjustment = adjusted_close.div(raw.close.where(raw.close.gt(0)))
    # All price transformations are anchored to observations at or before the row.
    raw["volume"] = raw.vol * 100
    raw["amount"] *= 1000
    raw["turnover"] = raw.amount.div((raw.total_mv * 10_000).where(raw.total_mv.gt(0)))
    raw["raw_px"] = raw.close
    raw["true_mc"] = raw.total_mv
    raw["corrupt_quarantine"] = False
    raw[["open", "close", "high", "low"]] = raw[["open", "close", "high", "low"]].mul(adjustment, axis=0)
    raw["date"] = pd.to_datetime(raw.trade_date)
    raw["symbol"] = raw.ts_code
    dates_index = pd.to_datetime(dates)
    price = raw.pivot(index="date", columns="symbol", values="open").reindex(dates_index)

    # Reuse the upstream feature math, then replace its static industry and broad
    # market cap universe with SAA's point-in-time industry and CSI 300 membership.
    feats = upstream_features.build_feature_panel(
        raw, {}, {}, {}, cfg=replace(cfg, top_universe=100_000, min_raw_price=0),
    )
    feats = feats.drop(columns=["industry", "broad_sector", "cal_ret", "excess_pool",
                               "ind_mom_20", "ind_rel_mom_20", "cap_rank"])
    members = pool.reset_index()[["trade_date", "ts_code", "l1_code", "l1_name", "eligible", "amount_20"]].copy()
    members["date"] = pd.to_datetime(members.pop("trade_date"))
    members = members.rename(columns={"ts_code": "symbol", "l1_code": "industry", "l1_name": "broad_sector",
                                      "eligible": "pit_eligible"})
    panel = feats.merge(members, on=["date", "symbol"], how="inner", validate="one_to_one")
    panel = panel.loc[panel.pit_eligible.eq(True) & panel.industry.notna() & panel.amount_20.ge(20_000_000)].copy()
    panel["ind_mom_20"] = panel.groupby(["date", "industry"]).mom_20.transform("mean")
    panel["ind_rel_mom_20"] = panel.mom_20 - panel.ind_mom_20
    for horizon in (5, 20):
        forward = price.shift(-horizon - 1).div(price.shift(-1)).sub(1)
        keys = pd.MultiIndex.from_frame(panel[["date", "symbol"]])
        observed = pd.Series(forward.to_numpy().reshape(-1), index=pd.MultiIndex.from_product(
            [forward.index, forward.columns],
        )).reindex(keys).to_numpy()
        column = f"target_{horizon}"
        panel[column] = observed
        panel[column] -= panel.groupby("date")[column].transform("mean")
        closeout = pd.Series(dates_index, index=dates_index).shift(-horizon - 1)
        panel[f"known_{horizon}"] = panel.date.map(closeout)
    return panel.sort_values(["date", "symbol"], ignore_index=True)


def walk_forward(panel, dates, evaluation_dates, horizon, config, features, ensemble):
    frames = []
    observed_dates = pd.DatetimeIndex(dates)
    cutoff = pd.DatetimeIndex(evaluation_dates)
    # Each calendar month reuses one model across all signals and phase probes.
    for _, group in pd.Series(cutoff).groupby(cutoff.to_period("M")):
        first = group.iloc[0]
        fit_index = observed_dates.get_loc(first)
        low = observed_dates[max(0, fit_index - config.train_days)]
        train = panel.loc[panel.date.ge(low) & panel[f"known_{horizon}"].lt(first)]
        if train.date.nunique() < 80:
            raise ValueError(f"Insufficient PIT training dates at {first.date()}, horizon {horizon}")
        candidate = panel.loc[panel.date.isin(group), ["date", "symbol", "ret_std_20", *features]]
        model = ensemble.fit(train, feature_names=features, target_col=f"target_{horizon}", cfg=config)
        pred = candidate[["date", "symbol", "ret_std_20"]].copy()
        pred["pred_ret"] = model.predict(candidate)
        pred["trained_at"] = first
        pred["training_label_max_date"] = train[f"known_{horizon}"].max()
        frames.append(pred)
    return pd.concat(frames, ignore_index=True)


def build_scores(panel, dates, windows, cfg, upstream_features, upstream_model, sector_tilt):
    features = upstream_features.get_v3_plus_feature_names()
    evaluation = sorted({pd.Timestamp(day) for window in ("undisturbed_history", "development")
                         for day in windows[window].index})
    from timesfm_cn_forecast.v3_plus.data import to_broad_sector

    panel = panel.assign(broad_sector=panel.broad_sector.map(to_broad_sector))
    tilt = sector_tilt.compute_sector_heat_vol_scores(panel, mode="trad", refresh_stride=1)
    outputs = {}
    for horizon in (5, 20):
        # Sample every fifth historical cross section for both horizons.
        pred = walk_forward(panel, dates, evaluation, horizon, replace(cfg, train_stride=5),
                            features, upstream_model.V3PlusEnsemble)
        pred = pred.merge(panel[["date", "symbol", "industry", "broad_sector"]],
                          on=["date", "symbol"], validate="one_to_one")
        pred[f"v3_{horizon}d"] = pred.pred_ret.div(pred.ret_std_20.clip(lower=0.01))
        if horizon == 20:
            with_tilt = sector_tilt.apply_sector_heat_vol_tilt(pred, tilt, weight=0.25)
            pred["v3_20d_trad"] = with_tilt.pred_ret.div(with_tilt.ret_std_20.clip(lower=0.01))
        pred = pred.drop(columns=["pred_ret", "ret_std_20", "broad_sector"])
        outputs[horizon] = pred
        print(f"Horizon {horizon} completed, {len(pred):,} scored rows", flush=True)
    return outputs[20].merge(
        outputs[5][["date", "symbol", "v3_5d"]], on=["date", "symbol"], validate="one_to_one",
    ).rename(columns={"symbol": "ts_code"})


def scoring_function(by_day, variant):
    def score(rows, mode):
        baseline = ORIGINAL(rows, mode)
        day = rows.index[0]
        panel = by_day[day].reindex(baseline.ts_code).set_axis(baseline.index)
        baseline = baseline.copy()
        if variant == "v3_20d_blend":
            baseline["score"] = blend_score(baseline.score, panel.v3_20d, baseline.l1_code)
        else:
            # Hold the eligible universe fixed, with neutral ranks for missing ML scores.
            pred = panel[variant].groupby(baseline.l1_code.to_numpy()).rank(pct=True).fillna(0.5)
            baseline["score"] = pred
        return baseline.sort_values(["score", "ts_code"], ascending=[False, True])
    return score


def replay_windows(out, market, pool, windows, predictions):
    by_day = {str(day.date()).replace("-", ""): frame.set_index("ts_code")
              for day, frame in predictions.groupby("date", sort=False)}
    rows = []
    for name in ("undisturbed_history", "development"):
        benchmark = windows[name]
        days = benchmark.index.to_list()
        for offset in (0, 5, 10, 15):
            variants = VARIANTS if offset == 0 else ("baseline", "v3_20d_blend")
            for variant in variants:
                for fee in (engine.ONE_WAY_COST, engine.ONE_WAY_COST * 2):
                    scorer = ORIGINAL if variant == "baseline" else scoring_function(by_day, variant)
                    with patch.object(engine, "score_candidates", scorer):
                        daily, trades, holdings = engine.replay(
                            pool, market, days, "sw1_pv_value", None, fee, POLICY,
                            entry_model="next_open", review_offset=offset,
                        )
                    label = f"{name}_{variant}_off{offset}_{round(fee * 10_000)}bp"
                    rolling = ((daily.buy_turnover + daily.sell_turnover) / 2).rolling(252, min_periods=1).sum()
                    common = daily.iloc[16:]
                    stats = engine.metrics(common, benchmark.loc[common.index], BENCHMARK)
                    rows.append(dict(window=name, offset=offset, variant=variant, fee_bp=round(fee * 10_000),
                                     rolling_turnover=rolling.max(), **stats))
                    if offset == 0:
                        daily.join(benchmark).to_csv(out / f"{label}_daily.csv")
                        trades.to_parquet(out / f"{label}_trades.parquet", index=False)
                        holdings.to_parquet(out / f"{label}_holdings.parquet", index=False)
            print(f"Replay {name} offset {offset} completed", flush=True)
    stats = pd.DataFrame(rows)
    control = stats.loc[stats.variant.eq("baseline"), ["window", "offset", "fee_bp", "total_return"]]
    comparison = stats.merge(control.rename(columns={"total_return": "baseline_return"}),
                             on=["window", "offset", "fee_bp"], validate="many_to_one")
    comparison["delta_vs_baseline"] = comparison.total_return - comparison.baseline_return
    comparison.to_csv(out / "comparison.csv", index=False)


def publish_scores(out, pool, predictions):
    dates = set(predictions.date.dt.strftime("%Y%m%d"))
    frames = []
    eligible_pool = pool.loc[pool.index.isin(dates)].reset_index()
    for day, group in eligible_pool.groupby("trade_date", sort=True):
        scored = ORIGINAL(group, "sw1_pv_value")
        frames.append(scored[["trade_date", "ts_code", "l1_code", "score"]])
    baseline = pd.concat(frames, ignore_index=True).rename(columns={"score": "baseline_score"})
    baseline["date"] = pd.to_datetime(baseline.pop("trade_date"))
    model_columns = ["date", "ts_code", "v3_20d", "trained_at", "training_label_max_date"]
    merged = baseline.merge(predictions[model_columns], on=["date", "ts_code"], how="left", validate="one_to_one")
    groups = [merged.date, merged.l1_code]
    merged["score"] = blend_score(merged.baseline_score, merged.v3_20d, groups)
    merged = merged.rename(columns={"date": "signal_date", "ts_code": "stock_code", "l1_code": "industry"})
    board = merged[["signal_date", "stock_code", "industry", "score", "v3_20d",
                    "trained_at", "training_label_max_date"]].rename(columns={"v3_20d": "score_raw"})
    board = board.sort_values(["signal_date", "stock_code"], ignore_index=True)
    file = out / "scores.parquet"
    board.to_parquet(file, index=False)
    digest = sha256_file(file)
    (out / "manifest.json").write_text(json.dumps({
        "schema_version": "v3_plus_scores/1", "strategy_id": STRATEGY_ID,
        "strategy_version": VERSION, "score_sha256": digest, "upstream_revision": UPSTREAM_REVISION,
        "first_signal_date": str(board.signal_date.min().date()),
        "last_signal_date": str(board.signal_date.max().date()),
        "trained_at": "month_start", "horizon": HORIZON, "blend_weight": MODEL_WEIGHT,
        "universe": INDEX, "signal_semantics": "factor_research",
    }, ensure_ascii=False, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--events", required=True, type=Path)
    parser.add_argument("--upstream", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "-C", str(args.upstream), "rev-parse", "HEAD"], text=True).strip()
    if revision != UPSTREAM_REVISION:
        raise ValueError(f"Expected frozen upstream {UPSTREAM_REVISION}, got {revision}")
    if subprocess.check_output(["git", "-C", str(args.upstream), "status", "--porcelain", "--", "src"], text=True).strip():
        raise ValueError("Upstream source tree has uncommitted changes")
    spec = find_spec("timesfm_cn_forecast")
    expected_path = args.upstream.resolve() / "src/timesfm_cn_forecast/__init__.py"
    if spec is None or spec.origin is None or Path(spec.origin).resolve() != expected_path:
        raise ValueError("Install the specified upstream checkout in editable mode before training")
    from timesfm_cn_forecast.v3_plus import features, model, sector_tilt
    from timesfm_cn_forecast.v3_plus.config import V3PlusConfig

    args.output.mkdir(parents=True, exist_ok=False)
    market_dates, market, pool, windows = load_research_panel(args.data, args.events)
    print("PIT data loaded", len(market_dates), len(market), len(pool), flush=True)
    cfg = V3PlusConfig()
    panel = make_features(market_dates, market, pool, cfg, features)
    print("Features prepared", len(panel), flush=True)
    predictions = build_scores(panel, market_dates, windows, cfg, features, model, sector_tilt)
    predictions.to_parquet(args.output / "predictions.parquet", index=False)
    publish_scores(args.output, pool, predictions)
    replay_windows(args.output, market, pool, windows, predictions)


if __name__ == "__main__":
    main()
