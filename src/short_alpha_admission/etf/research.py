"""Repeatable backtest evaluation and report generation."""

from __future__ import annotations

from datetime import datetime
from itertools import product
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from short_alpha_admission.etf.defense import STRATEGIES, VERSION, backtest, build_targets, load_market
from short_alpha_admission.etf.evidence import publish, write_json
from short_alpha_admission.infrastructure.files import sha256_file


def _performance(returns: pd.Series) -> tuple[float, float, float, float]:
    nav = (1 + returns).cumprod()
    total = nav.iloc[-1] - 1
    periods = len(nav)
    risk = returns.std()
    sharpe = returns.mean() / risk * np.sqrt(252) if risk > 0 else np.nan
    return total, nav.iloc[-1] ** (252 / periods) - 1, sharpe, (nav / nav.cummax().clip(lower=1) - 1).min()


def _comparison(returns: pd.Series, stock: pd.Series) -> dict:
    pair = pd.concat([returns.rename("etf"), stock.rename("stock")], axis=1).dropna()
    if pair.empty:
        return {"days": 0, "weeks": 0, "daily_corr": np.nan, "weekly_corr": np.nan, "down_beta": np.nan}
    weekly = (1 + pair).groupby(pair.index.to_period("W-FRI")).prod() - 1
    # Remove partial sample endpoint weeks.
    weekly = weekly.iloc[1:-1]
    down = pair.loc[pair["stock"].lt(0)]
    variance = down["stock"].var()
    return {
        "days": len(pair), "weeks": len(weekly),
        "daily_corr": pair["etf"].corr(pair["stock"]),
        "weekly_corr": weekly["etf"].corr(weekly["stock"]) if len(weekly) > 1 else np.nan,
        "down_beta": down["etf"].cov(down["stock"]) / variance if variance > 0 else np.nan,
    }


def _report(
    output: Path, results: pd.DataFrame, comparisons: pd.DataFrame, coverage: pd.DataFrame,
    first: pd.Timestamp, last: pd.Timestamp, actual_stock: bool,
) -> None:
    def table(frame: pd.DataFrame) -> str:
        values = frame.copy()
        for col in values.select_dtypes(include="floating"):
            values[col] = values[col].map(lambda x: "—" if pd.isna(x) else f"{x:.3f}")
        header = "| " + " | ".join(values.columns) + " |"
        divider = "| " + " | ".join(["---"] * len(values.columns)) + " |"
        body = ["| " + " | ".join(map(str, row)) + " |" for row in values.to_numpy()]
        return "\n".join([header, divider, *body])

    view = results.copy()
    rate_cols = ["total", "cagr252", "max_drawdown", "fee_sum", "avg_equity", "max_adv_per_million"]
    view[rate_cols] *= 100
    report = [
        "# A 股场内跨资产 ETF 防御回测",
        f"实测日线区间 {first.date()} 至 {last.date()}。风险收益以人民币计价。"
        "基准为中证 1000 和沪深 300 价格指数。",
        "## 收益、回撤与成本",
        "总收益、年化、回撤、费用、平均权益权重和每百万元最大成交额占比均以百分点表示。"
        "夏普按 252 个交易日和零无风险利率计算。费用为日费率之和。",
        table(view),
        "## 股票相关性与组合改善",
        "相关性为 Pearson。按共同交易日计算日度相关性及复利周收益相关性，剔除首尾周。"
        "下跌日 Beta 以基准下跌日为样本。80/20 组合按日固定比例复利，未扣外层再平衡成本。",
        ("已使用用户提供的股票策略净收益。" if actual_stock else
         "本次使用中证 1000 和沪深 300 作为股票组合代理，实际持仓相关性仍需用其真实净收益复核。"),
        table(comparisons),
        "## 资产资格与溢价过滤",
        "以下为月度信号截面的统计。ADV 为最近 20 个交易日平均成交金额。"
        "溢价拦截是在通过历史和流动性门槛后，因折溢价数据缺失、过期或高于上限而排除的信号数。",
        table(coverage),
        "## 数据快照与回测口径",
        "下载文件和运行产物的 SHA-256 见各自 manifest。"
        "更详细的参数、数据来源、时点假设、执行边界和 FPE 接入方式见仓库 ETF 防御研究说明。",
    ]
    (output / "report.md").write_text("\n\n".join(report) + "\n", encoding="utf-8")


def run_research(
    source: Path, output: Path, start: str, end: str, stock_returns: Path | None = None,
) -> None:
    market = load_market(source)
    first, last = pd.Timestamp(start), pd.Timestamp(end)
    cal = market.closes.index
    sample = cal[(cal >= first) & (cal <= last)]
    if sample.empty or (cal < first).sum() < 127 or last > cal[-1] + pd.Timedelta(days=6):
        raise ValueError("backtest interval or warm-up outside ETF snapshot coverage")
    first, last = sample[0], sample[-1]
    stock = market.benchmarks.pct_change(fill_method=None).loc[first:last]
    if stock_returns:
        frame = pd.read_parquet(stock_returns)
        dates = pd.to_datetime(frame["trade_date"], errors="raise")
        external = frame.set_index(dates)["net_return"].reindex(sample)
        if not np.isfinite(external).all() or external.le(-1).any():
            raise ValueError("stock portfolio returns must cover the full backtest calendar")
        stock["actual_stock"] = external
    windows = {
        "full": (first, last), "3y": (last - pd.DateOffset(years=3) + pd.Timedelta(days=1), last),
        "6y": (last - pd.DateOffset(years=6) + pd.Timedelta(days=1), last),
        "2022": (pd.Timestamp("2022-01-01"), pd.Timestamp("2022-12-31")),
        "2024": (pd.Timestamp("2024-01-01"), pd.Timestamp("2024-12-31")),
        "2025": (pd.Timestamp("2025-01-01"), pd.Timestamp("2025-12-31")),
        "2026_pre_may": (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-04-30")),
        "2026_may_dec": (pd.Timestamp("2026-05-01"), min(last, pd.Timestamp("2026-12-31"))),
    }
    crisis_index = market.benchmarks.loc["2026-04-30":windows["2026_may_dec"][1], "000852.SH"]
    if first <= pd.Timestamp("2026-05-01") and len(crisis_index) > 1:
        trough = crisis_index.div(crisis_index.cummax()).idxmin()
        peak = crisis_index.loc[:trough].idxmax()
        if peak < trough:
            windows["2026_csi1000_peak_trough"] = (peak + pd.Timedelta(days=1), trough)
    output.mkdir(parents=True, exist_ok=False)
    results, comparisons, holdings, screens, all_pnl = [], [], [], [], []
    specs = {}
    for strategy, defense_only in product(STRATEGIES, (False, True)):
        strategy_id = strategy + "_no_equity" if defense_only else strategy
        specs[strategy_id] = {
            "strategy_version": VERSION, "family_id": "cross_asset_etf_defense",
            "execution_contract": "saa_etf_target/1.0", "max_portfolio_weight": .20,
        }
        for cadence in ("monthly", "biweekly"):
            targets, screen = build_targets(market, strategy, cadence, first, last, defense_only=defense_only)
            identity = {"strategy_id": strategy_id, "strategy_version": VERSION, "cadence": cadence}
            holdings.append(targets.assign(**identity))
            screens.append(screen.assign(**identity))
            for cost_bps in (5, 10):
                scenario = f"next_open_{cadence}_{cost_bps}bp"
                pnl = backtest(market, targets, first, last, cost_bps).set_index("trade_date")
                r = pnl["net_return"]
                all_pnl.append(pnl.reset_index().assign(**identity, scenario_id=scenario))
                for name, (lo, hi) in windows.items():
                    period = pnl.loc[lo:hi]
                    if period.empty or (name in {"3y", "6y"} and lo < pd.Timestamp(start)):
                        continue
                    total, annual, sharpe, mdd = _performance(period["net_return"])
                    results.append((
                        strategy_id, scenario, name, len(period), period.index[0].date(),
                        period.index[-1].date(), total, annual, sharpe, mdd,
                        period["cost_return"].sum(), period["equity_weight"].mean(),
                        period["max_adv_per_million"].max(),
                    ))
                for name, (lo, hi) in windows.items():
                    if name in {"3y", "6y"} and lo < pd.Timestamp(start):
                        continue
                    if r.loc[lo:hi].empty:
                        continue
                    for benchmark in stock:
                        b = stock[benchmark].loc[lo:hi]
                        base_total, _, _, base_dd = _performance(b)
                        blend_total, _, _, blend_dd = _performance(.8 * b + .2 * r.loc[lo:hi])
                        comparison = _comparison(r.loc[lo:hi], b)
                        comparisons.append({
                            "strategy": strategy_id, "scenario": scenario, "window": name, "stock": benchmark,
                            **comparison, "stock_total_pct": base_total * 100, "stock_mdd_pct": base_dd * 100,
                            "blend_total_pct": blend_total * 100, "blend_mdd_pct": blend_dd * 100,
                        })
    results = pd.DataFrame(results, columns=[
        "strategy", "scenario", "window", "sessions", "from", "through", "total",
        "cagr252", "sharpe", "max_drawdown", "fee_sum", "avg_equity", "max_adv_per_million",
    ])
    comparisons = pd.DataFrame(comparisons)
    targets = pd.concat(holdings, ignore_index=True)
    local_tz = "Asia/Shanghai"
    targets["decision_at"] = (pd.to_datetime(targets["signal_date"]) + pd.Timedelta(hours=20)).dt.tz_localize(local_tz)
    targets["effective_from"] = (
        pd.to_datetime(targets["effective_date"]) + pd.Timedelta(hours=9, minutes=30)
    ).dt.tz_localize(local_tz)
    targets["schema_version"] = "saa_etf_target/1.0"
    targets["known_at"] = targets["decision_at"]
    targets.to_parquet(output / "etf_targets.parquet", index=False)
    screen = pd.concat(screens, ignore_index=True)
    screen.to_parquet(output / "etf_eligibility.parquet", index=False)
    monthly = screen.loc[screen["cadence"].eq("monthly") & ~screen["strategy_id"].str.endswith("_no_equity")].copy()
    monthly["premium_blocked"] = monthly["history_ok"] & monthly["liquidity_ok"] & ~monthly["available"]
    coverage = monthly.groupby(["strategy_id", "security_code"]).agg(
        observations=("signal_date", "size"), liquid=("liquidity_ok", "sum"),
        premium_blocks=("premium_blocked", "sum"), mean_weight=("target_weight", "mean"),
        max_premium=("premium_guard", "max"),
    ).reset_index()
    results.to_csv(output / "performance.csv", index=False)
    comparisons.to_csv(output / "stock_comparisons.csv", index=False)
    coverage.to_csv(output / "eligibility_summary.csv", index=False)
    _report(
        output, results.query("window in ['3y', '6y', '2026_may_dec', '2026_csi1000_peak_trough']"),
        comparisons.query("scenario == 'next_open_monthly_10bp' and window in ['full', '2026_may_dec']"),
        coverage, first, last, stock_returns is not None,
    )
    source_hashes = {"tushare_manifest_sha256": sha256_file(source / "manifest.json")}
    if stock_returns:
        source_hashes["stock_returns_sha256"] = sha256_file(stock_returns)
    known_at = datetime.now(ZoneInfo(local_tz)).isoformat()
    write_json(output / "role_evidence.json", {
        "schema_version": "role_evidence_set/1.0", "known_at": known_at,
        "strategies": [
            {
                "strategy_id": sid, "eligibility_state": "INELIGIBLE",
                "intended_functions": ["PROTECTION", "DIVERSIFICATION"], "qualified_functions": [],
                "implementation_form": "STANDALONE", "return_sources": ["ETF_TARGET_WEIGHT"],
                "evidence_id": f"research:{output.name}:{sid}", "logic_status": "NOT_TESTED",
                "empirical_status": "NOT_TESTED", "limits": {"max_role_budget": .20},
            }
            for sid in specs
        ],
    })
    publish(output, pd.concat(all_pnl, ignore_index=True), specs, source_hashes, known_at)
