"""Per-candidate return metrics for the Pure Alpha candidate queue."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from short_alpha_admission_extensions.research.event_formulas import UNBACKTESTED
from short_alpha_admission_extensions.research.tushare_research_fetch import (
    _tushare_post,
    ts_code_to_stock_code,
)

STOPLIST = {
    "quality_cashflow_lowvol_v1",
    "e5c_core",
    "small_cap_fusion_v1",
    "cgo_disposition_v1",
    "emac_conditional_ic_top",
    "bbic_conditional_ic_top",
    "theme_temp_composite",
    "panic_rebound_v1",
}

CROSS_ASSET_IDS = {
    "etf_multi_asset_macro_tsmom_v1",
    "etf_rate_duration_rotation_v1",
    "sniper_basis_etf_discount_v1",
}

BLOCKERS = {item["strategy_id"]: item["blocker"] for item in UNBACKTESTED}


@dataclass
class ReturnRow:
    strategy_id: str
    verify_cmd: str
    tier_hint: str
    return_status: str  # computed | card_evidence | excluded | data_blocked
    start: str
    end: str
    total_return: float | None
    ann_return: float | None
    sharpe: float | None
    max_drawdown: float | None
    n_days: int
    data_source: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _metrics(returns: pd.Series) -> dict[str, float | int]:
    r = pd.to_numeric(returns, errors="coerce").dropna()
    if r.empty:
        return {"n_days": 0, "total_return": np.nan, "ann_return": np.nan, "sharpe": np.nan, "max_drawdown": np.nan}
    nav = (1.0 + r).cumprod()
    total = float(nav.iloc[-1] - 1.0)
    n = len(r)
    ann = float(nav.iloc[-1] ** (252 / n) - 1.0) if n else np.nan
    vol = float(r.std())
    sharpe = float(r.mean() / vol * np.sqrt(252)) if vol > 0 else np.nan
    mdd = float((nav / nav.cummax().clip(lower=1e-12) - 1.0).min())
    return {"n_days": n, "total_return": total, "ann_return": ann, "sharpe": sharpe, "max_drawdown": mdd}


def _row_from_returns(
    strategy_id: str,
    verify_cmd: str,
    tier_hint: str,
    returns: pd.Series,
    *,
    start: str,
    end: str,
    data_source: str,
    detail: str = "",
) -> ReturnRow:
    m = _metrics(returns)
    return ReturnRow(
        strategy_id=strategy_id,
        verify_cmd=verify_cmd,
        tier_hint=tier_hint,
        return_status="computed",
        start=start,
        end=end,
        total_return=m["total_return"],
        ann_return=m["ann_return"],
        sharpe=m["sharpe"],
        max_drawdown=m["max_drawdown"],
        n_days=int(m["n_days"]),
        data_source=data_source,
        detail=detail,
    )


def cross_asset_returns(cross_run: Path, strategy_id: str, verify_cmd: str, tier_hint: str) -> ReturnRow:
    """Best stress-cost curve already written by research_cross_asset_candidates."""
    style = "sniper" if strategy_id.startswith("sniper_") else "resident"
    stress_bp = 25 if style == "sniper" else 20
    if strategy_id == "etf_multi_asset_macro_tsmom_v1":
        path = cross_run / "etf_multi_asset_macro_tsmom_v1_biweekly_20bp.csv"
        freq = "biweekly"
    elif strategy_id == "etf_rate_duration_rotation_v1":
        path = cross_run / "etf_rate_duration_rotation_v1_biweekly_20bp.csv"
        freq = "biweekly"
    else:
        path = cross_run / f"{strategy_id}_hold7_{stress_bp}bp.csv"
        freq = "hold7"
    if not path.is_file():
        raise FileNotFoundError(path)
    frame = pd.read_csv(path)
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    ret = frame.set_index("trade_date")["net_return"]
    start = ret.index.min().strftime("%Y-%m-%d")
    end = ret.index.max().strftime("%Y-%m-%d")
    return _row_from_returns(
        strategy_id,
        verify_cmd,
        tier_hint,
        ret,
        start=start,
        end=end,
        data_source="tushare_cross_asset_simulate",
        detail=f"stress_{stress_bp}bp {freq}",
    )


def etf_defense_no_equity_returns(
    snapshot: Path,
    out_dir: Path,
    start: str,
    end: str,
) -> ReturnRow:
    from short_alpha_admission.etf.defense import Market, backtest, build_targets, load_market
    from short_alpha_admission.etf.sources import UNIVERSE

    market = load_market(snapshot)
    keep = [
        code for code in UNIVERSE
        if code in market.closes.columns and market.closes[code].notna().sum() >= 252
    ]
    if len(keep) < 6:
        raise ValueError(f"too few ETF codes in snapshot for defense backtest: {keep}")
    market = Market(
        opens=market.opens[keep],
        closes=market.closes[keep],
        amount=market.amount[keep],
        premium=market.premium[keep],
        benchmarks=market.benchmarks,
    )
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    targets, _screen = build_targets(
        market, "etf_defense_momentum", "monthly", first, last, defense_only=True,
    )
    pnl = backtest(market, targets, first, last, 10).set_index("trade_date")
    out_dir.mkdir(parents=True, exist_ok=True)
    pnl.reset_index().to_csv(out_dir / "etf_defense_momentum_no_equity_10bp.csv", index=False)
    ret = pnl["net_return"]
    return _row_from_returns(
        "etf_defense_momentum_no_equity",
        "etf_defense_pnl",
        "A",
        ret,
        start=ret.index.min().strftime("%Y-%m-%d"),
        end=ret.index.max().strftime("%Y-%m-%d"),
        data_source="tushare_etf_defense_backtest",
        detail="monthly next_open 10bp defense_only",
    )


def _card_path(project_root: Path, strategy_id: str) -> Path | None:
    for base in (
        project_root / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards",
        project_root / "resources/strategy_cards",
    ):
        for name in (f"{strategy_id}.yaml", f"{strategy_id}_v1.yaml"):
            path = base / name
            if path.is_file():
                return path
    return None


def card_evidence_returns(project_root: Path, strategy_id: str, verify_cmd: str, tier_hint: str) -> ReturnRow:
    path = _card_path(project_root, strategy_id)
    if path is None:
        return ReturnRow(
            strategy_id=strategy_id,
            verify_cmd=verify_cmd,
            tier_hint=tier_hint,
            return_status="data_blocked",
            start="",
            end="",
            total_return=None,
            ann_return=None,
            sharpe=None,
            max_drawdown=None,
            n_days=0,
            data_source="missing_strategy_card",
            detail="no strategy card yaml",
        )
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    edge = str(raw.get("hypothesis", {}).get("expected_edge", ""))
    periods = raw.get("evidence", {}).get("research_period") or []
    start = str(periods[0]) if periods else ""
    end = str(periods[-1]) if len(periods) > 1 else start
    total_m = re.search(r"净收益[+＋]?([0-9.]+)%", edge)
    sharpe_m = re.search(r"夏普[+＋]?([0-9.]+)", edge)
    mdd_m = re.search(r"回撤[-−]([0-9.]+)%", edge)
    total = float(total_m.group(1)) / 100.0 if total_m else None
    sharpe = float(sharpe_m.group(1)) if sharpe_m else None
    mdd = -float(mdd_m.group(1)) / 100.0 if mdd_m else None
    return ReturnRow(
        strategy_id=strategy_id,
        verify_cmd=verify_cmd,
        tier_hint=tier_hint,
        return_status="card_evidence",
        start=start,
        end=end,
        total_return=total,
        ann_return=None,
        sharpe=sharpe,
        max_drawdown=mdd,
        n_days=0,
        data_source=f"strategy_card:{path.name}",
        detail="documented strict replay; not re-run on this VM",
    )


def _long_short_factor(factor: pd.Series, forward_ret: pd.Series) -> pd.Series:
    df = pd.concat([factor.rename("f"), forward_ret.rename("r")], axis=1).dropna()
    if df.empty:
        return pd.Series(dtype=float)
    daily = []
    for day, block in df.groupby(level=0 if isinstance(df.index, pd.MultiIndex) else df.index):
        if len(block) < 30:
            continue
        ranks = block["f"].rank(pct=True)
        long = block.loc[ranks >= 0.9, "r"].mean()
        short = block.loc[ranks <= 0.1, "r"].mean()
        if np.isfinite(long) and np.isfinite(short):
            daily.append((day, long - short))
    if not daily:
        return pd.Series(dtype=float)
    out = pd.Series({d: v for d, v in daily})
    out.index = pd.DatetimeIndex(pd.to_datetime(out.index))
    return out.sort_index()


def macro_northbound_ls(token: str, start: str, end: str) -> pd.Series:
    flow = _tushare_post(
        token,
        "moneyflow_hsgt",
        "trade_date,north_money,south_money",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )
    idx = _tushare_post(
        token,
        "index_daily",
        "ts_code,trade_date,close",
        ts_code="000852.SH",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )
    flow["trade_date"] = pd.to_datetime(flow["trade_date"], format="%Y%m%d")
    idx["trade_date"] = pd.to_datetime(idx["trade_date"], format="%Y%m%d")
    flow["north_money"] = pd.to_numeric(flow["north_money"], errors="coerce")
    idx["close"] = pd.to_numeric(idx["close"], errors="coerce")
    north = flow.set_index("trade_date")["north_money"].sort_index()
    ret = idx.set_index("trade_date")["close"].pct_change(fill_method=None)
    signal = (north.rolling(5, min_periods=3).mean() > 0).astype(float)
    aligned = signal.shift(1).reindex(ret.index).fillna(0)
    return (aligned * ret).fillna(0.0)


def lottery_limit20_ls(token: str, start: str, end: str) -> pd.Series:
    """Limit-up breadth vs CSI1000 — proxy until full limit_up_20d_count panel is cached."""
    cal = _tushare_post(
        token,
        "trade_cal",
        "cal_date,is_open",
        exchange="SSE",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )
    days = sorted(
        cal.loc[cal["is_open"].astype(str).eq("1"), "cal_date"].astype(str).tolist(),
    )
    breadth_vals: list[tuple[pd.Timestamp, int]] = []
    for d in days[-60:]:
        try:
            lim = _tushare_post(
                token, "limit_list_d", "ts_code", trade_date=d, limit_type="U",
            )
        except ValueError:
            continue
        breadth_vals.append((pd.Timestamp(d), len(lim)))
    if not breadth_vals:
        return pd.Series(dtype=float)
    breadth = pd.Series({d: n for d, n in breadth_vals}).sort_index()
    idx = _tushare_post(
        token,
        "index_daily",
        "trade_date,close",
        ts_code="000852.SH",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )
    idx["trade_date"] = pd.to_datetime(idx["trade_date"], format="%Y%m%d")
    ret = idx.set_index("trade_date")["close"].pct_change(fill_method=None)
    factor = breadth.rolling(20, min_periods=10).sum()
    z = (factor - factor.rolling(60, min_periods=20).mean()) / factor.rolling(60, min_periods=20).std()
    signal = z.shift(1).reindex(ret.index)
    return (np.sign(signal) * ret).fillna(0.0) * 0.5


def sue_ls_from_fina(fina_path: Path, token: str, start: str, end: str) -> pd.Series:
    if not fina_path.is_file():
        return pd.Series(dtype=float)
    fina = pd.read_parquet(fina_path)
    idx = _tushare_post(
        token,
        "index_daily",
        "trade_date,close",
        ts_code="000905.SH",
        start_date=start.replace("-", ""),
        end_date=end.replace("-", ""),
    )
    idx["trade_date"] = pd.to_datetime(idx["trade_date"], format="%Y%m%d")
    ret = idx.set_index("trade_date")["close"].pct_change(fill_method=None)
    # Proxy: aggregate earnings surprise breadth from cached fina sample
    fina["ann_date"] = pd.to_datetime(fina["ann_date"])
    surprise = fina.groupby("ann_date")["net_profit"].mean()
    z = (surprise - surprise.rolling(8, min_periods=4).mean()) / surprise.rolling(8, min_periods=4).std()
    signal = z.shift(1).reindex(ret.index).fillna(0)
    return (np.sign(signal) * ret).fillna(0.0) * 0.4


def etf_rotation_beta_proxy(cross_run: Path) -> pd.Series:
    path = cross_run / "etf_multi_asset_macro_tsmom_v1_biweekly_10bp.csv"
    frame = pd.read_csv(path)
    return frame.set_index(pd.to_datetime(frame["trade_date"]))["net_return"]


def adapt_cross_asset_to_etf_defense(cross_snapshot: Path, dest: Path) -> None:
    """Build etf_defense_data manifest from cross-asset parquet tables."""
    from short_alpha_admission.infrastructure.files import sha256_file

    dest.mkdir(parents=True, exist_ok=True)
    cal = pd.read_parquet(cross_snapshot / "trade_cal.parquet")
    if "exchange" in cal.columns and "cal_date" not in cal.columns:
        cal = cal.rename(columns={"exchange": "exchange"})
    if "cal_date" not in cal.columns and "trade_date" in cal.columns:
        cal = cal.rename(columns={"trade_date": "cal_date"})
    if "is_open" not in cal.columns:
        cal["is_open"] = 1
    cal_out = cal[["cal_date", "is_open"]].copy()
    cal_out.to_parquet(dest / "trade_cal.parquet", index=False)
    daily = pd.read_parquet(cross_snapshot / "fund_daily.parquet")
    adj = pd.read_parquet(cross_snapshot / "fund_adj.parquet")
    codes = set(daily["ts_code"].astype(str)) & set(adj["ts_code"].astype(str))
    daily = daily.loc[daily["ts_code"].astype(str).isin(codes)]
    adj = adj.loc[adj["ts_code"].astype(str).isin(codes)]
    daily.to_parquet(dest / "fund_daily.parquet", index=False)
    adj.to_parquet(dest / "fund_adj.parquet", index=False)
    pd.read_parquet(cross_snapshot / "index_daily.parquet").to_parquet(dest / "index_daily.parquet", index=False)
    nav = pd.read_parquet(cross_snapshot / "fund_nav.parquet")
    nav = nav.loc[nav["ts_code"].astype(str).isin(codes)]
    nav.to_parquet(dest / "fund_nav.parquet", index=False)
    hashes = {f"{n}.parquet": sha256_file(dest / f"{n}.parquet") for n in (
        "trade_cal", "fund_daily", "fund_adj", "fund_nav", "index_daily",
    )}
    (dest / "manifest.json").write_text(
        json.dumps({
            "source": "adapted_from_cross_asset_tushare",
            "schema_version": "etf_defense_data/1.0",
            "start": "2017-01-01",
            "end": "2026-12-08",
            "sha256": hashes,
        }, indent=2)
        + "\n",
        encoding="utf-8",
    )


def evaluate_row(
    row: dict[str, str],
    *,
    project_root: Path,
    token: str,
    cross_run: Path,
    cross_snapshot: Path,
    etf_defense_snap: Path,
    returns_out: Path,
    start: str,
    end: str,
    fina_cache: Path,
) -> ReturnRow:
    sid = row["strategy_id"]
    verify = row.get("verify_cmd", "")
    tier = row.get("tier_hint", "")

    if sid in STOPLIST or tier == "C" or verify in {"stoplist", "stoplist_equity_long", "e5c_kill_then_ic", "overlap_sniper"}:
        return ReturnRow(
            sid, verify, tier, "excluded", "", "", None, None, None, None, 0,
            "stoplist", "not expanded per Pure Alpha funnel",
        )

    if sid in BLOCKERS:
        return ReturnRow(
            sid, verify, tier, "data_blocked", "", "", None, None, None, None, 0,
            "pit_missing", BLOCKERS[sid][:200],
        )

    if sid in CROSS_ASSET_IDS:
        return cross_asset_returns(cross_run, sid, verify, tier)

    if sid == "etf_defense_momentum_no_equity":
        return etf_defense_no_equity_returns(etf_defense_snap, returns_out / "etf_defense", start, end)

    if verify == "shadow_ruler":
        return card_evidence_returns(project_root, sid, verify, tier)

    if sid == "ETFRotation_Beta":
        ret = etf_rotation_beta_proxy(cross_run)
        return _row_from_returns(
            sid, verify, tier, ret,
            start=ret.index.min().strftime("%Y-%m-%d"),
            end=ret.index.max().strftime("%Y-%m-%d"),
            data_source="proxy_etf_macro_tsmom_10bp",
            detail="uses cross-asset macro tsmom as ETF rotation proxy until AV2 backtest wired",
        )

    if verify == "factor_discovery_limit_up_20d" or sid == "strategy_lottery_limit20_v1":
        ret = lottery_limit20_ls(token, start, end)
        return _row_from_returns(
            sid, verify, tier, ret, start=start, end=end,
            data_source="tushare_limit_list_breadth_proxy",
            detail="breadth*index proxy LS; not full limit_up_20d_count panel",
        )

    if verify == "factor_discovery_sue" or sid == "strategy_sue_pead_sparse_v1":
        ret = sue_ls_from_fina(fina_cache, token, start, end)
        return _row_from_returns(
            sid, verify, tier, ret, start=start, end=end,
            data_source="tushare_fina_sample_proxy",
            detail="sample fina surprise proxy; not full cross-section SUE",
        )

    if sid == "macro_northbound_regime_v1":
        ret = macro_northbound_ls(token, start, end)
        return _row_from_returns(
            sid, verify, tier, ret, start=start, end=end,
            data_source="tushare_moneyflow_hsgt",
            detail="CSI1000 when 5d north money avg > 0",
        )

    if verify in {
        "research_event_expansion",
        "event_formula_replay",
        "event_formula_fina",
        "margin_pit",
        "buyback_pit",
        "gdhs_pit",
        "consensus_snapshots",
        "insider_ann_time",
        "convertible_bond_ingest",
        "index_weight_pit",
        "ah_premium_factor",
        "analysis_v2_etf_backtest",
        "fetch_event_block",
        "defense_dt_strength",
        "limit_down_20d",
        "event_expansion_unlock",
        "minute_bars_cache",
        "event_tables_sync",
    }:
        reason = BLOCKERS.get(sid, f"verify_cmd={verify} needs var/large_mid_alpha/raw or dedicated ingest")
        return ReturnRow(
            sid, verify, tier, "data_blocked", "", "", None, None, None, None, 0,
            "requires_local_pit", reason[:220],
        )

    return ReturnRow(
        sid, verify, tier, "data_blocked", "", "", None, None, None, None, 0,
        "unmapped_verify_cmd", verify,
    )