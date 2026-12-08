"""Daily post-close refresh, paper simulation, ETF defense snapshot, and Chinese report generator.

Designed for GitHub Actions (`.github/workflows/daily_paper.yml`) and local cron execution.
Never prints environment variables, `.env`, or API tokens.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from short_alpha_admission.commands._common import (
    project_root,
    resolve_app_config,
    resolve_runtime_paths,
)
from short_alpha_admission.contracts.fpe_context import export_strategy_runtime_context
from short_alpha_admission.etf.research import run_research as run_etf_research
from short_alpha_admission.etf.sources import acquire as acquire_etf_sources
from short_alpha_admission.infrastructure.paths import canonical_output_root
from short_alpha_admission.paper.main import run_paper_daily
from short_alpha_admission.plugins.configs import policy, run_config
from short_alpha_admission.workflows.data_refresh import run_refresh
from short_alpha_admission.workflows.paper import (
    ensure_python_book,
    execution_contract,
    run_due_session,
)

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
DEFAULT_PROFILE = "live_low_turnover_v1"
DEFAULT_REHEARSAL_BOOK = "live_low_turnover_v1_rehearsal"


def shanghai_today_iso() -> str:
    return datetime.now(SHANGHAI_TZ).date().isoformat()


def check_a_share_trading_day(
    trade_date: str,
    data_root: Path,
    *,
    allow_remote_lookup: bool = True,
) -> tuple[bool, str]:
    """Return `(is_open, reason)` for the A-share SSE calendar on `trade_date`."""
    ts = pd.Timestamp(trade_date)
    if ts.weekday() >= 5:
        return False, "周末休市"

    cal_path = data_root / "tushare" / "trade_cal" / "all.parquet"
    if cal_path.is_file():
        try:
            cal = pd.read_parquet(cal_path, columns=["trade_date", "is_open"])
            cal["trade_date"] = pd.to_datetime(cal["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
            hit = cal.loc[cal["trade_date"] == trade_date]
            if not hit.empty:
                is_open = int(pd.to_numeric(hit["is_open"], errors="coerce").fillna(0).iloc[-1]) == 1
                return is_open, ("SSE 交易日（本地日历）" if is_open else "A 股法定节假日休市（本地日历）")
        except Exception:
            pass

    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if allow_remote_lookup and token:
        try:
            import tushare as ts_sdk

            pro = ts_sdk.pro_api(token)
            ymd = trade_date.replace("-", "")
            cal = pro.trade_cal(exchange="SSE", start_date=ymd, end_date=ymd, fields="cal_date,is_open")
            if cal is not None and not cal.empty:
                is_open = int(cal["is_open"].iloc[-1]) == 1
                return is_open, ("SSE 交易日（Tushare 实时日历）" if is_open else "A 股法定节假日休市（Tushare 实时日历）")
        except Exception:
            pass

    return True, "工作日（未命中本地交易日历，按交易日继续）"


def ensure_trade_calendar_bootstrapped(data_root: Path, *, end_year: int = 2027) -> Path:
    """Ensure ``data/tushare/trade_cal/all.parquet`` exists before running ``run_refresh``."""
    cal_path = data_root / "tushare" / "trade_cal" / "all.parquet"
    if cal_path.is_file():
        return cal_path
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        raise RuntimeError(f"trade calendar missing ({cal_path}) and TUSHARE_TOKEN is not set")
    import tushare as ts_sdk

    pro = ts_sdk.pro_api(token, timeout=60)
    raw = pro.trade_cal(
        exchange="SSE",
        start_date="20180101",
        end_date=f"{end_year}1231",
        fields="exchange,cal_date,is_open,pretrade_date",
    )
    if raw is None or raw.empty:
        raise RuntimeError("Tushare trade_cal returned empty response during cold-start bootstrap")
    frame = pd.DataFrame({
        "exchange": raw["exchange"].astype(str),
        "trade_date": pd.to_datetime(raw["cal_date"], format="%Y%m%d", errors="coerce").dt.strftime("%Y-%m-%d"),
        "is_open": pd.to_numeric(raw["is_open"], errors="coerce").fillna(0).astype("int64"),
        "pretrade_date": pd.to_datetime(raw["pretrade_date"], format="%Y%m%d", errors="coerce").dt.strftime(
            "%Y-%m-%d"
        ),
    }).dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
    cal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cal_path.with_suffix(".parquet.writing")
    frame.to_parquet(tmp, index=False)
    os.replace(tmp, cal_path)
    return cal_path


def _ts_to_stock_code(ts_code: str) -> str:
    text = str(ts_code or "").strip()
    if "." not in text:
        return text
    digits, market = text.split(".", 1)
    return f"{market.lower()}.{digits}"


def ensure_index_weights_bootstrapped(
    data_root: Path,
    trade_date: str,
    *,
    lookback_months: int = 12,
) -> None:
    """Ensure ``csi1000_pit.parquet`` and ``csi500_pit.parquet`` exist and are fresh."""
    out_dir = data_root / "tushare" / "index_weight"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = pd.Timestamp(trade_date)
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        return

    specs = (
        ("000852.SH", out_dir / "csi1000_pit.parquet"),
        ("000905.SH", out_dir / "csi500_pit.parquet"),
    )
    need_fetch: list[tuple[str, Path]] = []
    for index_code, path in specs:
        if not path.is_file():
            need_fetch.append((index_code, path))
            continue
        try:
            existing = pd.read_parquet(path, columns=["snapshot_date"])
            latest = pd.to_datetime(existing["snapshot_date"], errors="coerce").max()
            if pd.isna(latest) or (target - latest).days > 40:
                need_fetch.append((index_code, path))
        except Exception:
            need_fetch.append((index_code, path))
    if not need_fetch:
        return

    import time
    import tushare as ts_sdk

    pro = ts_sdk.pro_api(token, timeout=60)
    months = pd.date_range(end=target, periods=lookback_months, freq="ME")
    for index_code, path in need_fetch:
        chunks: list[pd.DataFrame] = []
        if path.is_file():
            try:
                chunks.append(pd.read_parquet(path))
            except Exception:
                pass
        for m_end in months:
            m_start = m_end.replace(day=1)
            try:
                raw = pro.index_weight(
                    index_code=index_code,
                    start_date=m_start.strftime("%Y%m%d"),
                    end_date=min(m_end, target).strftime("%Y%m%d"),
                )
            except Exception:
                raw = None
            time.sleep(0.15)
            if raw is None or raw.empty:
                continue
            df = pd.DataFrame({
                "snapshot_date": pd.to_datetime(raw["trade_date"], format="%Y%m%d", errors="coerce"),
                "stock_code": raw["con_code"].map(_ts_to_stock_code),
                "weight": pd.to_numeric(raw["weight"], errors="coerce").fillna(0.0) / 100.0,
            }).dropna(subset=["snapshot_date", "stock_code"])
            if not df.empty:
                chunks.append(df)
        if chunks:
            combined = (
                pd.concat(chunks, ignore_index=True)
                .drop_duplicates(subset=["snapshot_date", "stock_code"], keep="last")
                .sort_values(["snapshot_date", "stock_code"])
                .reset_index(drop=True)
            )
            tmp = path.with_suffix(".parquet.writing")
            combined.to_parquet(tmp, index=False)
            os.replace(tmp, path)


def is_first_trading_day_of_month(trade_date: str, data_root: Path) -> bool:
    cal_path = data_root / "tushare" / "trade_cal" / "all.parquet"
    ts = pd.Timestamp(trade_date)
    if cal_path.is_file():
        try:
            cal = pd.read_parquet(cal_path, columns=["trade_date", "is_open"])
            cal["dt"] = pd.to_datetime(cal["trade_date"], errors="coerce")
            open_days = cal.loc[
                pd.to_numeric(cal["is_open"], errors="coerce").eq(1)
                & (cal["dt"].dt.year == ts.year)
                & (cal["dt"].dt.month == ts.month),
                "dt",
            ].dropna()
            if not open_days.empty:
                return open_days.min().date().isoformat() == trade_date
        except Exception:
            pass
    return ts.day <= 3 and ts.weekday() < 5


def _load_latest_etf_targets(etf_out_dir: Path, trade_date: str) -> pd.DataFrame:
    path = etf_out_dir / "etf_targets.parquet"
    if not path.is_file():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if df.empty or "strategy_id" not in df.columns:
        return pd.DataFrame()
    sub = df[df["strategy_id"] == "etf_defense_momentum_no_equity"].copy()
    if sub.empty:
        return pd.DataFrame()
    sub["signal_date_str"] = pd.to_datetime(sub["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    sub = sub[sub["signal_date_str"] <= trade_date]
    if sub.empty:
        return pd.DataFrame()
    latest = sub["signal_date_str"].max()
    return sub[sub["signal_date_str"] == latest].sort_values("target_weight", ascending=False)


def render_daily_report_markdown(
    *,
    trade_date: str,
    profile_id: str,
    book_id: str,
    book_kind: str,
    session_dir: Path,
    refresh_status: str,
    etf_targets: pd.DataFrame | None = None,
    etf_status: str = "SKIPPED",
    monthly_rebalance_due: bool = False,
    runtime_context_path: Path | None = None,
) -> str:
    """Build a concise, human-readable Chinese Markdown daily report from session artifacts."""
    lines: list[str] = [
        f"# 量化模拟盘每日例行日报（{trade_date}）",
        "",
        f"- **配置方案**：`{profile_id}` ｜ **账本**：`{book_id}`（`{book_kind}`）",
        f"- **数据增量刷新**：`{refresh_status}` ｜ **无权益 ETF 防御通道**：`{etf_status}`",
    ]
    if monthly_rebalance_due:
        ctx_note = f"（已导出 `{runtime_context_path.name}`）" if runtime_context_path else ""
        lines.append(
            f"- **月度 FPE 调权提醒**：今日为本月第 1 个交易日{ctx_note}，建议在 "
            "`factor-portfolio-engine` 中运行月度调权（Scheme A 退化度缩放 + `max_strategy_risk_contribution: 0.22`）。"
        )
    lines.append("")

    alerts: list[str] = []

    # 1. Data health
    dh_path = session_dir / "data_health.parquet"
    lines.append("## 1. 数据源健康度")
    if dh_path.is_file():
        dh = pd.read_parquet(dh_path)
        total_checks = len(dh)
        pass_cnt = int((dh["status"] == "PASS").sum()) if "status" in dh.columns else 0
        warn_rows = dh[dh["status"] == "WARN"] if "status" in dh.columns else pd.DataFrame()
        block_rows = dh[dh["status"] == "BLOCK"] if "status" in dh.columns else pd.DataFrame()
        lines.append(
            f"- 健康检查汇总：**{pass_cnt}/{total_checks} PASS**，`WARN={len(warn_rows)}`，`BLOCK={len(block_rows)}`"
        )
        if not block_rows.empty:
            alerts.append(f"数据源出现 {len(block_rows)} 项 BLOCK 阻断")
            for _, row in block_rows.head(10).iterrows():
                lines.append(
                    f"  - BLOCK: `{row.get('strategy_id')}` / `{row.get('dataset_id')}` ({row.get('reason')})"
                )
        if not warn_rows.empty:
            alerts.append(f"数据源出现 {len(warn_rows)} 项 WARN 提示")
            for _, row in warn_rows.head(10).iterrows():
                lines.append(
                    f"  - WARN: `{row.get('strategy_id')}` / `{row.get('dataset_id')}` ({row.get('reason')})"
                )
    else:
        lines.append("- 未找到 `data_health.parquet`。")
        alerts.append("缺失 data_health.parquet")
    lines.append("")

    # 2. Portfolio overview
    lines.append("## 2. 组合总览与风控集中度")
    pt_path = session_dir / "portfolio_targets.parquet"
    if pt_path.is_file():
        pt = pd.read_parquet(pt_path)
        w_col = "feasible_weight" if "feasible_weight" in pt.columns else "target_weight"
        active_pt = pt[pt[w_col] > 1e-6].copy() if not pt.empty and w_col in pt.columns else pd.DataFrame()
        stock_weight = float(active_pt[w_col].sum()) if not active_pt.empty else 0.0
        cash_weight = max(0.0, 1.0 - stock_weight)
        n_stocks = int(active_pt["stock_code"].nunique()) if not active_pt.empty and "stock_code" in active_pt.columns else 0
        max_stock_w = float(active_pt[w_col].max()) if not active_pt.empty else 0.0
        max_stock_code = (
            str(active_pt.loc[active_pt[w_col].idxmax(), "stock_code"])
            if not active_pt.empty and "stock_code" in active_pt.columns
            else "-"
        )
        max_ind_name, max_ind_w = "-", 0.0
        if not active_pt.empty and "industry" in active_pt.columns:
            ind_grp = active_pt.groupby("industry")[w_col].sum().sort_values(ascending=False)
            if not ind_grp.empty:
                max_ind_name = str(ind_grp.index[0])
                max_ind_w = float(ind_grp.iloc[0])
        lines.extend([
            "| 指标 | 数值 |",
            "| :--- | :--- |",
            f"| 股票总目标仓位 / 现金比例 | **{stock_weight * 100:.2f}%** / **{cash_weight * 100:.2f}%** |",
            f"| 股票持仓只数 | **{n_stocks}** 只 |",
            f"| 最大单票占比 | **{max_stock_w * 100:.2f}%**（`{max_stock_code}`） |",
            f"| 最大行业占比 | **{max_ind_w * 100:.2f}%**（{max_ind_name}） |",
        ])
        if max_stock_w > 0.05 + 1e-6:
            alerts.append(f"最大单票占比 {max_stock_w * 100:.2f}% 超过 5%")
        if max_ind_w > 0.25 + 1e-6:
            alerts.append(f"最大行业占比 {max_ind_w * 100:.2f}%（{max_ind_name}）超过 25%")
    else:
        lines.append("- 未找到 `portfolio_targets.parquet`。")

    if etf_targets is not None and not etf_targets.empty:
        sig_dt = str(etf_targets["signal_date_str"].iloc[0])
        parts = [
            f"`{r['security_code']}` {float(r['target_weight']) * 100:.1f}%"
            for _, r in etf_targets.iterrows()
            if float(r["target_weight"]) > 1e-6
        ]
        lines.append(f"- **无权益 ETF 防御参考配置**（最新信号日 `{sig_dt}`，动量防御桶内权重）：" + " + ".join(parts))
    lines.append("")

    # 3 & 4. ACTIVE & SHADOW engines
    ss_path = session_dir / "strategy_status.csv"
    lines.append("## 3. ACTIVE 实盘引擎当日状态")
    shadow_lines: list[str] = ["## 4. SHADOW 影子观察池记录"]
    if ss_path.is_file():
        ss = pd.read_csv(ss_path)
        active_df = ss[ss["run_state"] == "ACTIVE"] if "run_state" in ss.columns else ss
        shadow_df = ss[ss["run_state"] == "SHADOW"] if "run_state" in ss.columns else pd.DataFrame()

        lines.extend([
            "| 策略 ID | 当日状态 | 开/空仓 | 信号股数 | 计划单数 | 说明 |",
            "| :--- | :---: | :---: | :---: | :---: | :--- |",
        ])
        for _, row in active_df.iterrows():
            sid = str(row.get("strategy_id", ""))
            st = str(row.get("status", ""))
            sig_n = int(pd.to_numeric(row.get("current_signal_count", 0), errors="coerce") or 0)
            ord_n = int(pd.to_numeric(row.get("planned_order_count", 0), errors="coerce") or 0)
            pos_label = "开仓" if sig_n > 0 else "空仓"
            reason = "" if pd.isna(row.get("reason")) else str(row.get("reason"))
            if sid in {"sniper_panic_pcr_breadth_v1", "panic_rebound_v1"} and sig_n > 0:
                reason = f"触发恐慌信号! {reason}".strip()
            lines.append(f"| `{sid}` | `{st}` | {pos_label} | {sig_n} | {ord_n} | {reason or '-'} |")
            if str(row.get("execution_status", "SUCCEEDED")) not in {"SUCCEEDED", "OK", ""}:
                alerts.append(f"ACTIVE 策略 `{sid}` 执行状态异常：{row.get('execution_status')}")

        if not shadow_df.empty:
            shadow_lines.extend([
                "| 影子策略 ID | 观察状态 | 今日信号股数 | 说明 |",
                "| :--- | :---: | :---: | :--- |",
            ])
            for _, row in shadow_df.iterrows():
                sid = str(row.get("strategy_id", ""))
                st = str(row.get("status", ""))
                sig_n = int(pd.to_numeric(row.get("current_signal_count", 0), errors="coerce") or 0)
                reason = "" if pd.isna(row.get("reason")) else str(row.get("reason"))
                shadow_lines.append(f"| `{sid}` | `{st}` | {sig_n} | {reason or '-'} |")
        else:
            shadow_lines.append("- 当前无 SHADOW 引擎。")
    else:
        lines.append("- 未找到 `strategy_status.csv`。")
        shadow_lines.append("- 未找到 `strategy_status.csv`。")
    lines.append("")
    lines.extend(shadow_lines)
    lines.append("")

    # 5. Daily PnL & Netted orders + Top Holdings/Orders preview
    lines.append("## 5. 今日绩效与次日净额调仓摘要")
    pnl_path = session_dir / "portfolio_daily_pnl.parquet"
    if pnl_path.is_file():
        pnl = pd.read_parquet(pnl_path)
        if not pnl.empty and "net_return" in pnl.columns:
            day_ret = float(pnl["net_return"].iloc[-1])
            act_cnt = int(pnl["active_strategy_count"].iloc[-1]) if "active_strategy_count" in pnl.columns else 0
            lines.append(f"- **当日模拟净收益**：**{day_ret * 100:+.2f}%**（活跃持仓引擎数：{act_cnt}）")
    ord_path = session_dir / "netted_orders.parquet"
    if ord_path.is_file():
        ords = pd.read_parquet(ord_path)
        if not ords.empty and "action" in ords.columns:
            buys = ords[ords["action"].astype(str).str.upper() == "BUY"]
            sells = ords[ords["action"].astype(str).str.upper() == "SELL"]
            buy_notional = float(buys["order_notional"].abs().sum()) if "order_notional" in buys.columns else 0.0
            sell_notional = float(sells["order_notional"].abs().sum()) if "order_notional" in sells.columns else 0.0
            turnover_est = float(ords["delta_weight"].abs().sum()) / 2.0 if "delta_weight" in ords.columns else 0.0
            lines.append(
                f"- **次日净额调仓单**：买入 **{len(buys)}** 笔（约 ¥{buy_notional:,.0f}），"
                f"卖出 **{len(sells)}** 笔（约 ¥{sell_notional:,.0f}），估算单边换手 **{turnover_est * 100:.2f}%**"
            )
            top_ords = ords.assign(_abs=ords["order_notional"].abs() if "order_notional" in ords.columns else 0.0)
            top_ords = top_ords.sort_values("_abs", ascending=False).head(15)
            lines.extend([
                "",
                "### 主要调仓单 Top 15（完整清单见下载附件 `netted_orders_*.csv`）",
                "| 方向 | 股票代码 | 行业 | 目标权重 | 调仓股数 | 预估金额(元) |",
                "| :---: | :--- | :--- | :---: | :---: | :---: |",
            ])
            for _, row in top_ords.iterrows():
                act = str(row.get("action", "")).upper()
                code = str(row.get("stock_code", ""))
                ind = str(row.get("industry", "-"))
                tw = float(pd.to_numeric(row.get("target_weight", 0.0), errors="coerce") or 0.0)
                sh = int(pd.to_numeric(row.get("order_shares", 0), errors="coerce") or 0)
                notional = float(pd.to_numeric(row.get("order_notional", 0.0), errors="coerce") or 0.0)
                lines.append(f"| {act} | `{code}` | {ind} | {tw * 100:.2f}% | {sh:,} | ¥{abs(notional):,.0f} |")
        else:
            lines.append("- **次日净额调仓单**：0 笔（维持现状）。")
    if pt_path.is_file():
        pt_top = pd.read_parquet(pt_path)
        w_col = "feasible_weight" if "feasible_weight" in pt_top.columns else "target_weight"
        if not pt_top.empty and w_col in pt_top.columns:
            pt_top = pt_top[pt_top[w_col] > 1e-6].sort_values(w_col, ascending=False).head(20)
            if not pt_top.empty:
                lines.extend([
                    "",
                    "### 当前目标持仓 Top 20（完整股票清单见下载附件 `holdings_*.csv`）",
                    "| 排名 | 股票代码 | 行业 | 目标权重 | 命中策略数 |",
                    "| :---: | :--- | :--- | :---: | :---: |",
                ])
                for rank_idx, (_, row) in enumerate(pt_top.iterrows(), start=1):
                    code = str(row.get("stock_code", ""))
                    ind = str(row.get("industry", "-"))
                    w_val = float(row[w_col])
                    cnt = int(pd.to_numeric(row.get("contributing_strategy_count", 1), errors="coerce") or 1)
                    lines.append(f"| {rank_idx} | `{code}` | {ind} | {w_val * 100:.2f}% | {cnt} |")
    lines.append("")

    # 6. Alerts
    lines.append("## 6. 风险与异常告警")
    if alerts:
        for item in alerts:
            lines.append(f"- ⚠️ {item}")
    else:
        lines.append("- 无告警")
    lines.append("")
    return "\n".join(lines)


def _write_step_summary(markdown: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_file:
        with Path(summary_file).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Daily CI runner for live_low_turnover_v1 paper simulation")
    parser.add_argument("--date", default="", help="Trade date YYYY-MM-DD (defaults to Asia/Shanghai today)")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="SAA profile preset ID")
    parser.add_argument("--book", default=DEFAULT_REHEARSAL_BOOK, help="Paper book ID")
    parser.add_argument("--skip-refresh", action="store_true", help="Skip Tushare incremental refresh")
    parser.add_argument("--skip-etf", action="store_true", help="Skip ETF defense refresh")
    parser.add_argument("--portfolio-release", default="", help="Optional approved FPE portfolio_release.json")
    parser.add_argument("--portfolio-approval", default="", help="Optional FPE portfolio_approval.json")
    parser.add_argument("--export-runtime-context", action="store_true", help="Force export runtime context")
    args = parser.parse_args(argv)

    project = project_root()
    app, _ = resolve_app_config([])
    trade_date = args.date.strip() or shanghai_today_iso()

    is_open, cal_reason = check_a_share_trading_day(
        trade_date,
        app.paths.data_root,
        allow_remote_lookup=not args.skip_refresh,
    )
    if not is_open:
        msg = f"# 量化模拟盘每日例行日报（{trade_date}）\n\n- 今日 A 股休市（{cal_reason}），已自动跳过增量刷新与模拟盘。\n"
        print(msg)
        _write_step_summary(msg)
        return 0

    refresh_status = "SKIPPED"
    if not args.skip_refresh:
        if not os.environ.get("TUSHARE_TOKEN", "").strip():
            err_msg = (
                f"# 量化模拟盘执行失败（{trade_date}）\n\n"
                "- 缺少 `TUSHARE_TOKEN` 环境变量，请在 GitHub 仓库 Settings → Secrets and variables → Actions "
                "中添加 `TUSHARE_TOKEN` 后重试。\n"
            )
            print(err_msg, file=sys.stderr)
            _write_step_summary(err_msg)
            return 2
        ensure_trade_calendar_bootstrapped(app.paths.data_root)
        ensure_index_weights_bootstrapped(app.paths.data_root, trade_date)
        from dataclasses import replace

        backfill_start = os.environ.get("SAA_BACKFILL_START_DATE", "").strip() or app.refresh.backfill_start
        cold_start = False
        if not backfill_start:
            ledger_path = app.paths.data_root / "source_publish_times.json"
            if ledger_path.is_file():
                try:
                    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                    sd_dates = sorted(
                        ledger.get("datasets", {}).get("stock_daily", {}).get("by_trade_date", {}).keys()
                    )
                    if sd_dates:
                        backfill_start = str(sd_dates[-1])[:10]
                except Exception:
                    pass
            if not backfill_start:
                cold_start = True
                backfill_start = (pd.Timestamp(trade_date) - pd.Timedelta(days=210)).date().isoformat()
        if backfill_start:
            app = replace(app, refresh=replace(app.refresh, backfill_start=backfill_start))
        refresh_res = run_refresh(date=trade_date, profile_ids=[args.profile], app=app)
        refresh_status = str(refresh_res.get("status", "UNKNOWN"))
        print(
            json.dumps(
                {
                    "stage": "data_refresh",
                    "status": refresh_status,
                    "trade_date": trade_date,
                    "details": refresh_res.get("profiles", {}).get(args.profile)
                    if refresh_status not in {"COMPLETE", "DATA_READY", "SKIPPED"}
                    else None,
                },
                ensure_ascii=False,
                default=str,
            )
        )
    else:
        cold_start = False
        backfill_start = ""

    etf_status = "SKIPPED"
    etf_base_dir = project / "var" / "etf_defense"
    etf_out_dir = etf_base_dir / "latest"
    etf_targets = pd.DataFrame()
    if not args.skip_etf:
        import shutil

        token = os.environ.get("TUSHARE_TOKEN", "").strip()
        etf_src_dir = etf_base_dir / f"source_{trade_date}"
        etf_run_dir = etf_base_dir / f"run_{trade_date}"
        try:
            if not args.skip_refresh and token:
                if etf_src_dir.exists():
                    shutil.rmtree(etf_src_dir)
                if etf_run_dir.exists():
                    shutil.rmtree(etf_run_dir)
                acquire_etf_sources(token, "2020-01-01", trade_date, etf_src_dir)
                run_etf_research(etf_src_dir, etf_run_dir, "2020-01-01", trade_date, None)
                if etf_out_dir.exists():
                    shutil.rmtree(etf_out_dir)
                shutil.copytree(etf_run_dir, etf_out_dir)
                shutil.rmtree(etf_src_dir, ignore_errors=True)
                shutil.rmtree(etf_run_dir, ignore_errors=True)
                etf_status = "COMPLETE"
            elif (etf_out_dir / "etf_targets.parquet").is_file():
                etf_status = "CACHED"
            etf_targets = _load_latest_etf_targets(etf_out_dir, trade_date)
        except Exception as exc:
            etf_status = f"WARN:{type(exc).__name__}"

    runtime = resolve_runtime_paths(run_config(args.profile, project_root=project), app)
    activation = policy(app.daily.activation_policy)
    contract = execution_contract(runtime, app)
    roster = [item.strategy_id for item in runtime.allocations if item.enabled]
    effective_history_start = (
        max(str(runtime.start)[:10], backfill_start)
        if cold_start and backfill_start
        else runtime.start
    )

    release_text = args.portfolio_release.strip() or os.environ.get("SAA_PORTFOLIO_RELEASE", "").strip()
    approval_text = args.portfolio_approval.strip() or os.environ.get("SAA_PORTFOLIO_APPROVAL", "").strip()
    release_path = Path(release_text).expanduser().resolve() if release_text else None
    approval_path = Path(approval_text).expanduser().resolve() if approval_text else None

    if release_path and approval_path and release_path.is_file() and approval_path.is_file():
        book_kind = "FORWARD"
        ensure_python_book(
            project_root=project,
            app=app,
            runtime=runtime,
            profile_id=args.profile,
            book_id=args.book,
            trade_date=trade_date,
            activation_policy=activation,
            cutover=False,
            portfolio_release_path=release_path,
            portfolio_approval_path=approval_path,
        )
        session_dir = run_due_session(
            project_root=project,
            app=app,
            runtime=runtime,
            profile_id=args.profile,
            book_id=args.book,
            trade_date=trade_date,
            activation_policy=activation,
            portfolio_release_path=release_path,
            portfolio_approval_path=approval_path,
        )
    else:
        book_kind = "REHEARSAL"
        session_dir = run_paper_daily(
            root=project,
            project_root=project,
            strategy_ids=roster,
            trade_date=trade_date,
            history_start=effective_history_start,
            output_root=canonical_output_root(project) / "paper",
            run_id=args.book,
            config=runtime,
            config_id=args.profile,
            cost=contract["one_way_cost"],
            paper_slippage_bps=contract["paper_slippage_bps"],
            capital_base_cny=contract["capital_base_cny"],
            min_amount_cny=contract["min_amount_cny"],
            max_open_gap=contract["max_open_gap"],
            participation_rate=contract["participation_rate"],
            book_kind="REHEARSAL",
            activation_policy=activation,
        )

    reports_dir = project / "var" / "daily_reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    monthly_due = args.export_runtime_context or is_first_trading_day_of_month(trade_date, app.paths.data_root)
    rt_ctx_path: Path | None = None
    if monthly_due:
        rt_ctx_path = reports_dir / f"runtime_context_{trade_date}.yaml"
        export_strategy_runtime_context(
            strategy_ids=roster,
            as_of=f"{trade_date}T20:00:00+08:00",
            known_at=f"{trade_date}T20:00:00+08:00",
            output_path=rt_ctx_path,
        )

    report_md = render_daily_report_markdown(
        trade_date=trade_date,
        profile_id=args.profile,
        book_id=args.book,
        book_kind=book_kind,
        session_dir=session_dir,
        refresh_status=refresh_status,
        etf_targets=etf_targets,
        etf_status=etf_status,
        monthly_rebalance_due=monthly_due,
        runtime_context_path=rt_ctx_path,
    )
    (reports_dir / f"daily_report_{trade_date}.md").write_text(report_md, encoding="utf-8")
    # Export Excel-friendly UTF-8-BOM CSV copies so full holdings & orders open directly without Python
    for src_name, dst_prefix, sort_col in (
        ("portfolio_targets.parquet", "holdings", "feasible_weight"),
        ("netted_orders.parquet", "netted_orders", "order_notional"),
    ):
        src_p = session_dir / src_name
        if src_p.is_file():
            try:
                df_exp = pd.read_parquet(src_p)
                if not df_exp.empty and sort_col in df_exp.columns:
                    df_exp = df_exp.assign(_sort=df_exp[sort_col].abs()).sort_values("_sort", ascending=False).drop(
                        columns=["_sort"]
                    )
                df_exp.to_csv(reports_dir / f"{dst_prefix}_{trade_date}.csv", index=False, encoding="utf-8-sig")
            except Exception:
                pass
    print(report_md)
    _write_step_summary(report_md)

    manifest_path = session_dir / "manifest.json"
    if manifest_path.is_file():
        manifest: dict[str, Any] = json.loads(manifest_path.read_text(encoding="utf-8"))
        return 0 if manifest.get("status") == "COMPLETE" else 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
