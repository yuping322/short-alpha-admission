"""Daily post-close refresh, paper simulation, ETF defense snapshot, and rich Chinese report generator.

Designed for GitHub Actions (`.github/workflows/daily_paper.yml`) and local cron execution.
Never prints environment variables, `.env`, or API tokens.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date, datetime
from functools import partial
import json
import math
import os
from pathlib import Path
import sys
from typing import Any
from uuid import UUID
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import pandas as pd

from short_alpha_admission.commands._common import (
    project_root,
    resolve_app_config,
    resolve_runtime_paths,
)
from short_alpha_admission.contracts.fpe_context import export_strategy_runtime_context
from short_alpha_admission.config.runtime import config_sha256

ETF_PNL_FILE = "standalone_strategy_daily_pnl.parquet"
from short_alpha_admission_extensions.etf.overnight_c2_data import check_engine8_day, refresh_orthogonal_inputs
from short_alpha_admission.infrastructure.files import (
    atomic_copy_file,
    atomic_write_csv,
    atomic_write_parquet,
    atomic_write_text,
    canonical_json_dumps,
    read_json_dict,
    safe_float,
    safe_int,
)
from short_alpha_admission.infrastructure.paths import canonical_output_root, data_release_root
from short_alpha_admission.paper.book import release_manifest
from short_alpha_admission.paper.evidence import session_artifact_issues
from short_alpha_admission.execution.small_cap_adapter import SmallCapConfig
from short_alpha_admission.paper.main import run_paper_daily
from short_alpha_admission.paper.reconcile import summarize_paper_deviation
from short_alpha_admission.plugins.configs import policy, run_config
from short_alpha_admission.workflows.data_refresh import run_refresh
from short_alpha_admission.workflows.paper import (
    ensure_python_book,
    execution_contract,
    run_due_session,
)

DEFAULT_PROFILE = "live_low_turnover_v1"
DEFAULT_REHEARSAL_BOOK = "live_low_turnover_v1_candidate"
PURE_EQUITY_PROFILE = "live_pure_equity_v0140"
PURE_EQUITY_PROFILES = frozenset({
    "live_pure_equity_v0140",
    "live_pure_equity_v0141_capwt_cand",
    "live_pure_equity_v0141_e8",
    "live_pure_equity_v0142",
    "live_pure_equity_v0143",
    "live_attack_v0100",
    "live_attack_v0200_cand",
    "live_attack_v0201",
    "live_spear_v0100",
    "live_spear_v0200",
    "live_spear_v0300",
})
CSI300_PROFILES = PURE_EQUITY_PROFILES | frozenset({
    "live_ortho_hybrid_v0141",
    "live_ortho_hybrid_v0143",
})
PROFILE_LABELS = {
    "live_pure_equity_v0143": "v0.1.43-A 纯股票 Micro-BRAR",
    "live_ortho_hybrid_v0143": "v0.1.43-B 正交混合 C2 + Engine 8",
}
STABLE_BOOK = "live_low_turnover_v1_rehearsal"
UNKNOWN_CALENDAR = "交易日历缺失且无法校验，停止结算"

STRATEGY_LABELS: dict[str, str] = {
    "csi300_low_beta_buf_v1": "沪深300低贝塔缓冲",
    "csi300_cash_earnings_yield_buf_v1": "沪深300现金盈利收益率缓冲",
    "csi300_low_skew_buf_v1": "沪深300低偏度缓冲",
    "val_lowvol_liquid_20d_v1": "全A价值低波",
    "sniper_panic_pcr_breadth_v1": "恐慌PCR宽度狙击",
    "sue_pead_v1": "财报超预期PEAD",
    "structure_repair_buf_v1": "结构修复缓冲15d",
    "regime_continuous_allocation_v1": "宏观连续择时",
    "industry_composite_rotation_v1": "申万行业轮动",
    "small_val_lowvol_rev_20d_v1": "小盘价值低波反转",
    "true_sue_v1": "真季度EPS盈余惊喜PEAD",
    "right_trend_quality_mom_20d_v1": "右侧趋势质量动量20d",
    "right_trend_spear_top8_10d_v1": "右侧趋势极速长矛Top8(10d)",
    "spear_small_repurchase_val_rev_v1": "高攻击长矛6号:中小盘120日回购反转",
    "spear_small_earnings_catalyst_v1": "高攻击长矛7号:中小盘业绩催化反转",
    "alpha_governor_cluster_v9": "AGv9动态聚类纯股",
    "micro_cap_core_v3": "微盘核心v3",
    "alpha_governor_fortress_v8": "AGv8多池治理纯股堡垒",
    "zz1800_div_lowto_capwt_30d_v1": "中证1800高股息低换手市值加权",
    "l3a_div_roe_trend_buf_v1": "中证500+1000红利质量趋势L3a",
    "csi500_micro_brar_gate_30d_v1": "中证500微观结构BRAR双门控",
    "csi500_ind_pv_val_20d_v1": "中证500行业量价",
    "pead_profit_gap_v1": "业绩断层事件",
    "structure_repair_d15": "资金结构修复15d",
    "panic_rebound_v1": "极端恐慌抄底",
    "regime_timing_sleeve_v1": "旧版离散择时",
    "cgo_disposition_v1_d15": "处置效应CGO15d",
    "ind_neutral_val_lowvol_20d_v1": "影子:行业中性价值低波",
    "quality_cashflow_lowvol_v1": "影子:质量现金流低波",
    "ind_neutral_quality_cashflow_20d_v1": "影子:行业中性质量现金流",
    "industry_reversal_v1": "影子:行业超跌反转",
    "linear_trend_momentum_v1": "影子:120日线性趋势动量",
    "piotroski_like_v1": "影子:F分数低估值",
    "industry_relative_pb_v1": "影子:行业相对低PB",
}

ETF_LABELS: dict[str, str] = {
    "511090.SH": "30年国债ETF",
    "511010.SH": "国债ETF",
    "511260.SH": "十年国债ETF",
    "511360.SH": "短融ETF",
    "511880.SH": "银华日利",
    "518880.SH": "黄金ETF",
    "159934.SZ": "黄金ETF易方达",
    "159985.SZ": "豆粕ETF",
    "159980.SZ": "有色ETF",
    "513100.SH": "纳指ETF",
}


def shanghai_today_iso() -> str:
    return datetime.now(SHANGHAI_TZ).date().isoformat()


def shanghai_now() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def after_close_cutoff_passed(*, now: datetime | None = None) -> bool:
    """True once Asia/Shanghai local time clears the 20:00 T_AFTER_CLOSE_POLICY cutoff."""
    current = now or shanghai_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    return current.hour >= 20


def last_exchange_open_on_or_before(calendar_path: Path, trade_date: str) -> str:
    """Return the latest SSE open date on or before ``trade_date``."""
    if not calendar_path.is_file():
        raise FileNotFoundError(f"trade calendar is missing: {calendar_path}")
    calendar = pd.read_parquet(calendar_path, columns=["trade_date", "is_open"])
    days = pd.to_datetime(
        calendar.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1), "trade_date"],
        errors="coerce",
    ).dropna()
    dates = days.dt.strftime("%Y-%m-%d")
    eligible = dates[dates.le(trade_date)]
    if eligible.empty:
        raise RuntimeError(f"no exchange-open date on or before {trade_date}")
    return str(eligible.max())


def resolve_settle_trade_date(
    requested: str,
    *,
    calendar_path: Path | None = None,
    now: datetime | None = None,
    date_explicit: bool = False,
) -> tuple[str, str | None]:
    """Clamp an implicit "today" settle date to the last after-close-safe open session.

    Explicit ``--date`` overrides keep the caller-selected session. Scheduled /
    default runs before 20:00 Asia/Shanghai must not settle Shanghai "today":
    refresh publishes only through T-1 under ``T_AFTER_CLOSE_POLICY``, and
    paper preflight then fails with ``no_rows_for_trade_date`` /
    ``fina_indicator_raw_refresh_stale``.
    """
    current = now or shanghai_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=SHANGHAI_TZ)
    else:
        current = current.astimezone(SHANGHAI_TZ)
    today = current.date().isoformat()
    if date_explicit or requested != today or after_close_cutoff_passed(now=current):
        return requested, None
    provisional = (pd.Timestamp(current.date()) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
    if calendar_path is not None and calendar_path.is_file():
        safe = last_exchange_open_on_or_before(calendar_path, provisional)
    else:
        safe = provisional
    note = (
        f"before 20:00 Asia/Shanghai T_AFTER_CLOSE_POLICY cutoff; "
        f"clamping settle date from {requested} to {safe}"
    )
    return safe, note


def _open_flag(values: pd.Series) -> bool:
    flags = pd.to_numeric(values, errors="coerce")
    if not flags.isin([0, 1]).all() or flags.nunique() != 1:
        raise ValueError("invalid or conflicting SSE is_open values")
    return bool(flags.iloc[0])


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
                is_open = _open_flag(hit["is_open"])
                return is_open, ("SSE 交易日（本地日历）" if is_open else "A 股法定节假日休市（本地日历）")
        except Exception as exc:
            raise RuntimeError(f"failed to read local trade calendar {cal_path}: {exc}") from exc

    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if allow_remote_lookup and token:
        try:
            import tushare as ts_sdk

            pro = ts_sdk.pro_api(token, timeout=60)
            ymd = trade_date.replace("-", "")
            cal = pro.trade_cal(exchange="SSE", start_date=ymd, end_date=ymd, fields="cal_date,is_open")
            if cal is not None and not cal.empty:
                if not cal["cal_date"].astype(str).eq(ymd).all():
                    raise ValueError("SSE returned a different calendar date")
                is_open = _open_flag(cal["is_open"])
                return is_open, ("SSE 交易日（Tushare 实时日历）" if is_open else "A 股法定节假日休市（Tushare 实时日历）")
        except Exception as exc:
            raise RuntimeError(f"failed to query remote trade calendar for {trade_date}: {exc}") from exc

    return False, UNKNOWN_CALENDAR


def ensure_trade_calendar_bootstrapped(data_root: Path, *, trade_date: str) -> Path:
    """Ensure ``data/tushare/trade_cal/all.parquet`` exists before running ``run_refresh``."""
    cal_path = data_root / "tushare" / "trade_cal" / "all.parquet"
    end_year = pd.Timestamp(trade_date).year + 1
    if cal_path.is_file():
        existing = pd.read_parquet(cal_path, columns=["trade_date", "is_open"])
        dates = pd.to_datetime(existing["trade_date"], errors="coerce")
        future = dates.gt(pd.Timestamp(trade_date)) & pd.to_numeric(existing["is_open"], errors="coerce").eq(1)
        if dates.eq(pd.Timestamp(trade_date)).any() and future.any():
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
    flags = pd.to_numeric(raw["is_open"], errors="coerce")
    if not flags.isin([0, 1]).all() or raw["cal_date"].duplicated().any():
        raise RuntimeError("invalid SSE trade calendar during bootstrap")
    frame = pd.DataFrame({
        "exchange": raw["exchange"].astype(str),
        "trade_date": pd.to_datetime(raw["cal_date"], format="%Y%m%d", errors="coerce").dt.strftime("%Y-%m-%d"),
        "is_open": flags.astype("int64"),
        "pretrade_date": pd.to_datetime(raw["pretrade_date"], format="%Y%m%d", errors="coerce").dt.strftime(
            "%Y-%m-%d"
        ),
    }).dropna(subset=["trade_date"]).sort_values("trade_date").reset_index(drop=True)
    opens = frame.loc[frame["is_open"].eq(1), "trade_date"]
    if trade_date not in set(opens) or not opens.gt(trade_date).any():
        raise RuntimeError(f"SSE calendar must cover {trade_date} and a subsequent open day")
    atomic_write_parquet(frame, cal_path)
    return cal_path


def missed_exchange_sessions(book: Path, trade_date: str, calendar_path: Path) -> list[str]:
    completed = sorted(
        path.parent.name.removeprefix("trade_date=")
        for path in (book / "sessions").glob("trade_date=*/manifest.json")
    )
    if not completed or completed[-1] >= trade_date:
        return []
    if not calendar_path.is_file():
        raise RuntimeError(f"trade calendar missing ({calendar_path}); cannot recover {trade_date}")
    calendar = pd.read_parquet(calendar_path, columns=["trade_date", "is_open"])
    days = pd.to_datetime(calendar.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1), "trade_date"])
    dates = days.dt.strftime("%Y-%m-%d")
    if trade_date not in set(dates):
        raise RuntimeError(f"Missing official exchange calendar coverage for {trade_date}")
    return sorted(set(dates[dates.gt(completed[-1]) & dates.lt(trade_date)]))


def replay_missed_rehearsal_sessions(
    *,
    book: Path,
    trade_date: str,
    calendar_path: Path,
    refresh_day,
    run_day,
) -> list[str]:
    """Refresh and settle each missed open day before the requested session.

    REHEARSAL catch-up must not depend on a durable same-day DATA_READY release:
    GitHub Actions only caches ``data/`` and the paper ledger, so release receipts
    from prior runs are ephemeral. Refresh each gap day first, then settle it.
    """
    missing = missed_exchange_sessions(book, trade_date, calendar_path)
    accepted = {"COMPLETE", "DATA_READY", "SKIPPED"}
    for day in missing:
        status = str(refresh_day(day))
        if status not in accepted:
            raise RuntimeError(f"gap refresh failed for {day}: {status}")
        print(f"Recovering verified paper session {day}")
        session_dir = Path(run_day(day))
        if session_dir.parent.name != "sessions":
            raise RuntimeError(f"Paper recovery did not complete for {day}")
    return missing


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
    lookback_months: int = 18,
    include_csi300: bool = False,
) -> None:
    """Bootstrap monthly PIT index snapshots required by this profile."""
    out_dir = data_root / "tushare" / "index_weight"
    out_dir.mkdir(parents=True, exist_ok=True)
    target = pd.Timestamp(trade_date)
    token = os.environ.get("TUSHARE_TOKEN", "").strip()
    if not token:
        return

    specs: tuple[tuple[str, Path], ...] = (
        ("000852.SH", out_dir / "csi1000_pit.parquet"),
        ("000905.SH", out_dir / "csi500_pit.parquet"),
    )
    if include_csi300:
        specs += (("000300.SH", out_dir / "csi300_pit.parquet"),)
    need_fetch: list[tuple[str, Path]] = []
    for index_code, path in specs:
        if not path.is_file():
            need_fetch.append((index_code, path))
            continue
        try:
            existing = pd.read_parquet(path, columns=["snapshot_date"])
            dts = pd.to_datetime(existing["snapshot_date"], errors="coerce").dropna()
            latest = dts.max() if not dts.empty else pd.NaT
            earliest = dts.min() if not dts.empty else pd.NaT
            if pd.isna(latest) or (target - latest).days > 40 or pd.isna(earliest) or (target - earliest).days < 400:
                need_fetch.append((index_code, path))
        except Exception:
            need_fetch.append((index_code, path))
    if not need_fetch:
        return

    import time
    import tushare as ts_sdk

    pro = ts_sdk.pro_api(token, timeout=60)
    months = pd.date_range(end=target, periods=lookback_months, freq=pd.offsets.MonthEnd())
    for index_code, path in need_fetch:
        chunks: list[pd.DataFrame] = []
        if path.is_file():
            try:
                chunks.append(pd.read_parquet(path))
            except Exception as exc:
                print(f"[warn] run_daily_paper_ci.py:396: {type(exc).__name__}: {exc}", file=sys.stderr)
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
            atomic_write_parquet(combined, path)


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
        except Exception as exc:
            raise RuntimeError(f"failed to read local trade calendar {cal_path}: {exc}") from exc
    return False


def _load_latest_etf_targets(etf_out_dir: Path, trade_date: str) -> pd.DataFrame:
    path = etf_out_dir / "etf_targets.parquet"
    if not path.is_file():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if df.empty:
        return pd.DataFrame()
    if not {"strategy_id", "signal_date", "security_code", "target_weight", "cadence"}.issubset(df.columns):
        raise ValueError("ETF target snapshot does not match its schema")
    sub = df[df["strategy_id"] == "etf_defense_momentum_no_equity"].copy()
    sub = sub[sub["cadence"] == "monthly"]
    if sub.empty:
        return pd.DataFrame()
    sub["signal_date_str"] = pd.to_datetime(sub["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    sub = sub[sub["signal_date_str"] <= trade_date]
    if sub.empty:
        return pd.DataFrame()
    latest = sub["signal_date_str"].max()
    if pd.Timestamp(trade_date) - pd.Timestamp(latest) > pd.Timedelta(days=45):
        raise ValueError(f"monthly ETF target is stale: {latest}")
    snapshot = sub[sub["signal_date_str"] == latest].copy()
    weights = pd.to_numeric(snapshot["target_weight"], errors="coerce")
    if (
        weights.isna().any() or not weights.between(0.0, 1.0).all()
        or weights.sum() > 1.000001 or snapshot["security_code"].duplicated().any()
    ):
        raise ValueError("ETF target snapshot contains invalid weights or duplicate securities")
    return snapshot.sort_values("target_weight", ascending=False)


def refresh_etf_snapshot(
    *, root: Path, trade_date: str, token: str, refresh: bool,
) -> tuple[pd.DataFrame, str, Path | None]:
    """Publish targets and shadow PnL together by changing one snapshot pointer."""
    pointer = root / "latest.json"
    cached_dir = None
    cached = pd.DataFrame()
    cached_through = None
    try:
        if pointer.is_file():
            receipt = json.loads(pointer.read_text(encoding="utf-8"))
            if not isinstance(receipt, dict):
                raise ValueError("ETF snapshot pointer must be a JSON object")
            snapshot = root / "snapshots" / UUID(receipt["snapshot"]).hex
            cached = _load_latest_etf_targets(snapshot, trade_date)
            if not cached.empty and len(_load_etf_shadow_ledger(snapshot, trade_date)) == 2:
                cached_dir = snapshot
                cached_through = receipt["research_through"]
            else:
                raise ValueError("ETF snapshot is missing targets or shadow returns")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        cached = pd.DataFrame()
        cached_dir = None
        cache_status = f"WARN:ETF_CACHE:{type(exc).__name__}"
    else:
        cache_status = "WARN:ETF_CACHE_MISSING" if cached.empty else "CACHED"
    if cached_dir is not None and cached_through == trade_date:
        return cached, "COMPLETE", cached_dir
    if refresh:
        try:
            raise RuntimeError(
                "Legacy ETF defense pipeline retired to etf-strategy-admission; pass --skip-etf"
            )
        except Exception as exc:
            detail = " ".join(str(exc).split())
            if token:
                detail = detail.replace(token, "[redacted]")
            print(f"ETF refresh failed: {type(exc).__name__}: {detail[:500]}", file=sys.stderr)
            status = f"WARN:{type(exc).__name__}"
            return cached, status, cached_dir
    return cached, cache_status, cached_dir


def _load_etf_shadow_ledger(etf_out_dir: Path | None, trade_date: str) -> list[dict[str, Any]]:
    """Load daily, 20d, and YTD performance for the two Gate 3/4-verified no-equity ETF shadow sleeves."""
    if etf_out_dir is None:
        return []
    path = etf_out_dir / ETF_PNL_FILE
    if not path.is_file():
        return []
    try:
        df = pd.read_parquet(path)
    except Exception:
        return []
    if df.empty or not {"strategy_id", "trade_date", "net_return"}.issubset(df.columns):
        return []
    df = df.copy()
    if "scenario_id" in df.columns:
        scens = sorted(df["scenario_id"].dropna().astype(str).unique().tolist())
        fallback = "next_open_monthly_10bp" if "next_open_monthly_10bp" in scens else (scens[0] if scens else None)
        chosen = next((s for s in scens if "20bp" in s), fallback)
        if chosen:
            df = df[df["scenario_id"].astype(str) == chosen]
    df["dt"] = pd.to_datetime(df["trade_date"], errors="coerce").dt.normalize()
    target = pd.Timestamp(trade_date)
    df = df[df["dt"].notna() & (df["dt"] <= target)].sort_values("dt")
    rows: list[dict[str, Any]] = []
    for sid, label in (
        ("etf_defense_momentum_no_equity", "跨资产无权益ETF动量"),
        ("etf_defense_risk_parity_no_equity", "跨资产无权益ETF风险平价"),
    ):
        sub = df[df["strategy_id"] == sid].copy()
        if sub.empty:
            continue
        r = pd.to_numeric(sub.set_index("dt")["net_return"], errors="coerce").dropna()
        if r.empty or not r.index.is_unique:
            continue
        last_dt = r.index[-1].date().isoformat()
        ret1 = float(r.iloc[-1])
        ret20 = float((1.0 + r.tail(20)).prod() - 1.0)
        ytd_r = r[r.index.year == target.year]
        ytd_nav = (1.0 + ytd_r).cumprod()
        ytd_ret = float(ytd_nav.iloc[-1] - 1.0) if not ytd_nav.empty else float("nan")
        ytd_mdd = float((ytd_nav / ytd_nav.cummax().clip(lower=1.0) - 1.0).min()) if not ytd_nav.empty else float("nan")
        rows.append({
            "strategy_id": sid,
            "label": label,
            "last_date": last_dt,
            "ret1": ret1,
            "ret20": ret20,
            "ytd_ret": ytd_ret,
            "ytd_mdd": ytd_mdd,
        })
    return rows


def _load_stock_name_map(data_root: Path | None) -> dict[str, str]:
    if data_root is None:
        return {}
    path = data_root / "tushare" / "stock_basic" / "static.parquet"
    if not path.is_file():
        return {}
    try:
        df = pd.read_parquet(path)
        if "stock_code" in df.columns and "name" in df.columns:
            return dict(zip(df["stock_code"].astype(str), df["name"].astype(str)))
        if "ts_code" in df.columns and "name" in df.columns:
            return dict(zip(df["ts_code"].map(_ts_to_stock_code), df["name"].astype(str)))
    except Exception:
        return {}
    return {}


def _load_market_snapshot(data_root: Path | None, trade_date: str) -> dict[str, Any]:
    """Compute CSI1000 / CSI500 daily & trend stats + SSE option PCR snapshot."""
    snap: dict[str, Any] = {}
    if data_root is None:
        return snap
    target = pd.Timestamp(trade_date)

    for key, rel_path in (
        ("csi1000", "benchmark/benchmark_csi1000.parquet"),
        ("csi500", "benchmark/benchmark_zz500.parquet"),
    ):
        p = data_root / rel_path
        if not p.is_file():
            continue
        try:
            df = pd.read_parquet(p)
            df["dt"] = pd.to_datetime(df["trade_date"], errors="coerce")
            df = df.dropna(subset=["dt"]).sort_values("dt")
            df = df[df["dt"] <= target]
            if df.empty:
                continue
            close = pd.to_numeric(df["close"], errors="coerce")
            ret1 = float(pd.to_numeric(df["daily_return"], errors="coerce").iloc[-1])
            ret20 = float(close.iloc[-1] / close.iloc[-21] - 1.0) if len(close) >= 21 else float("nan")
            ma60 = float(close.tail(60).mean()) if len(close) >= 60 else float("nan")
            above_ma60 = bool(close.iloc[-1] >= ma60) if pd.notna(ma60) else None
            snap[key] = {
                "date": str(df["dt"].iloc[-1].date()),
                "close": float(close.iloc[-1]),
                "ret1": ret1,
                "ret20": ret20,
                "above_ma60": above_ma60,
            }
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:622: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue

    pcr_path = data_root / "cross_asset" / "option_pcr.parquet"
    if pcr_path.is_file():
        try:
            pcr = pd.read_parquet(pcr_path)
            pcr["dt"] = pd.to_datetime(pcr["trade_date"], errors="coerce")
            pcr = pcr.dropna(subset=["dt", "pcr_volume"])
            daily_pcr = pcr.groupby("dt", as_index=False)["pcr_volume"].mean().sort_values("dt")
            daily_pcr = daily_pcr[daily_pcr["dt"] <= target]
            if not daily_pcr.empty:
                cur = float(daily_pcr["pcr_volume"].iloc[-1])
                win = daily_pcr["pcr_volume"].tail(60)
                pct60 = float((win <= cur).mean()) if len(win) >= 60 else float("nan")
                snap["pcr"] = {
                    "date": str(daily_pcr["dt"].iloc[-1].date()),
                    "value": cur,
                    "pct60": pct60,
                }
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:642: {type(exc).__name__}: {exc}", file=sys.stderr)
    return snap


def _load_book_nav_history(session_dir: Path, data_root: Path | None) -> pd.DataFrame:
    """Aggregate all historical sessions in the same book into a cumulative NAV & excess table."""
    sessions_root = session_dir.parent
    if not sessions_root.is_dir():
        return pd.DataFrame()
    rows: list[pd.DataFrame] = []
    for p in sorted(sessions_root.glob("trade_date=*/portfolio_daily_pnl.parquet")):
        try:
            df = pd.read_parquet(p)
            if not df.empty and {"trade_date", "net_return"}.issubset(df.columns):
                rows.append(df)
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:658: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue
    if not rows:
        return pd.DataFrame()
    hist = pd.concat(rows, ignore_index=True)
    hist["trade_date"] = pd.to_datetime(hist["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    hist = hist.dropna(subset=["trade_date"]).drop_duplicates("trade_date", keep="last").sort_values("trade_date")
    hist["net_return"] = pd.to_numeric(hist["net_return"], errors="coerce")
    hist = hist.dropna(subset=["net_return"])
    hist["nav"] = (1.0 + hist["net_return"]).cumprod()
    hist["cum_ret"] = hist["nav"] - 1.0
    hist["drawdown"] = hist["nav"] / hist["nav"].cummax().clip(lower=1.0) - 1.0

    bench_map: dict[str, float] = {}
    if data_root is not None:
        bp = data_root / "benchmark" / "benchmark_csi1000.parquet"
        if bp.is_file():
            try:
                bdf = pd.read_parquet(bp)
                bdf["d"] = pd.to_datetime(bdf["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
                bench_map = dict(zip(bdf["d"], pd.to_numeric(bdf["daily_return"], errors="coerce")))
            except Exception as exc:
                print(f"[warn] run_daily_paper_ci.py:679: {type(exc).__name__}: {exc}", file=sys.stderr)
    hist["bench_ret"] = hist["trade_date"].map(bench_map)
    hist["excess_day"] = hist["net_return"] - hist["bench_ret"]
    hist["bench_nav"] = (1.0 + hist["bench_ret"]).cumprod(skipna=False)
    hist["cum_excess"] = hist["nav"] - hist["bench_nav"]
    return hist.reset_index(drop=True)


def _strategy_stock_map(session_dir: Path) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Map submitted orders and observation-only signals for the daily report."""
    stock_to_strats: dict[str, list[str]] = {}
    strat_to_stocks: dict[str, list[str]] = {}
    for filename, submitted in (("planned_orders.parquet", True), ("research_signals.parquet", False)):
        path = session_dir / filename
        if not path.is_file():
            continue
        frame = pd.read_parquet(path)
        if not {"strategy_id", "stock_code"}.issubset(frame.columns):
            continue
        for sort_col in ("feasible_portfolio_weight", "target_weight", "score"):
            if sort_col in frame.columns:
                frame = frame.sort_values(sort_col, ascending=False, kind="stable")
                break
        for sid, grp in frame.groupby("strategy_id", sort=False):
            codes = list(dict.fromkeys(grp["stock_code"].astype(str).tolist()))
            strat_to_stocks.setdefault(str(sid), codes)
            if submitted:
                for code in codes:
                    stock_to_strats.setdefault(code, []).append(str(sid))
    return stock_to_strats, strat_to_stocks


def _fmt_bar(weight: float, max_weight: float, width: int = 14) -> str:
    if (
        not (math.isfinite(weight) and math.isfinite(max_weight))
        or max_weight <= 1e-12
        or weight <= 0.0
    ):
        return ""
    filled = max(1, int(round(weight / max_weight * width)))
    return "█" * filled


def _compute_stock_shadow_pnl(
    session_dir: Path,
    data_root: Path | None,
    trade_date: str,
    *,
    project_root_dir: Path | None = None,
    profile_id: str | None = None,
    shadow_output_path: Path | None = None,
) -> dict[str, dict[str, float]]:
    """Compute virtual T+1 VWAP ex-rights daily & cumulative returns for stock SHADOW sleeves."""
    if data_root is None:
        return {}
    sessions_root = session_dir.parent
    if not sessions_root.is_dir():
        return {}
    frames: list[pd.DataFrame] = []
    for sdir in sorted(sessions_root.glob("trade_date=*")):
        d_str = sdir.name.replace("trade_date=", "")
        if d_str > trade_date:
            continue
        p = sdir / "research_signals.parquet"
        if p.is_file():
            try:
                df = pd.read_parquet(p)
                if not df.empty:
                    frames.append(df)
            except Exception as exc:
                print(f"[warn] run_daily_paper_ci.py:745: {type(exc).__name__}: {exc}", file=sys.stderr)
                continue
    if not frames:
        return {}
    all_sigs = pd.concat(frames, ignore_index=True)
    if not {"strategy_id", "stock_code", "signal_date"}.issubset(all_sigs.columns):
        return {}
    all_sigs["signal_date"] = pd.to_datetime(all_sigs["signal_date"], errors="coerce").dt.normalize()
    all_sigs = all_sigs.dropna(subset=["signal_date", "stock_code"])
    all_sigs = all_sigs[all_sigs["signal_date"] <= pd.Timestamp(trade_date)]
    if all_sigs.empty:
        return {}
    all_sigs = all_sigs.drop_duplicates(["strategy_id", "signal_date", "stock_code"], keep="last")
    if "strategy_version" not in all_sigs.columns:
        all_sigs["strategy_version"] = "v1"
    if "hold_days" not in all_sigs.columns:
        all_sigs["hold_days"] = 20
    if "target_weight" not in all_sigs.columns:
        all_sigs["target_weight"] = 1.0 / all_sigs.groupby(["strategy_id", "signal_date"])["stock_code"].transform("count")
    if "side" not in all_sigs.columns:
        all_sigs["side"] = "long"

    try:
        from short_alpha_admission.execution.accounting import daily_pnl
        from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
        from short_alpha_admission.market_data import DataRequest, local_provider_from_config

        root = project_root_dir or project_root()
        cfg = run_config(profile_id or DEFAULT_PROFILE, project_root=root)
        provider = local_provider_from_config(data_root, root, cfg.data)
        start_str = str(all_sigs["signal_date"].min().date())
        codes = sorted(all_sigs["stock_code"].dropna().astype(str).unique().tolist())
        req = DataRequest.build(start=start_str, end=trade_date, stock_codes=codes)
        prices = provider.read("stock_daily", req)
        if prices is None or prices.empty:
            return {}
        prices = prices.copy()
        prices["volume"] = prices.get("volume_shares", prices.get("volume", 1.0))
        try:
            limits = provider.read("stk_limit", req)
            if limits is not None and not limits.empty:
                prices = prices.merge(
                    limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
                    on=["stock_code", "trade_date"],
                    how="left",
                )
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:791: {type(exc).__name__}: {exc}", file=sys.stderr)
        cal_df = provider.read("trade_calendar", DataRequest.build(start=start_str, end=trade_date))
        calendar = (
            cal_df.loc[pd.to_numeric(cal_df["is_open"], errors="coerce").eq(1), ["trade_date"]]
            if cal_df is not None and not cal_df.empty and "is_open" in cal_df.columns
            else None
        )
        ex_cfg = ExecutionConfig(
            one_way_cost=0.0015,
            capital_base_cny=10_000_000.0,
            min_amount_cny=10_000_000.0,
            entry_model="next_vwap",
            block_static_st=False,
            block_star_board=False,
            scenario_id="shadow_virtual_15bp",
        )
        out: dict[str, dict[str, float]] = {}
        rows_to_save: list[dict[str, object]] = []
        target_ts = pd.Timestamp(trade_date)
        for sid, grp in all_sigs.groupby("strategy_id", sort=False):
            execs = apply_execution(grp.copy(), prices, ex_cfg, calendar=calendar)
            daily, _ = daily_pnl(execs, prices, calendar=calendar, netted_rebalance=True)
            if daily.empty:
                continue
            daily = daily.sort_values("trade_date")
            daily["trade_date"] = pd.to_datetime(daily["trade_date"]).dt.normalize()
            daily = daily[daily["trade_date"] <= target_ts]
            if daily.empty:
                continue
            rets = pd.to_numeric(daily["net_return"], errors="coerce").fillna(0.0)
            cum_ret = float((1.0 + rets).prod() - 1.0)
            today_rows = daily[daily["trade_date"] == target_ts]
            day_ret = float(today_rows["net_return"].iloc[-1]) if not today_rows.empty else float("nan")
            active_days = int(len(daily))
            out[str(sid)] = {"net_return": day_ret, "cum_return": cum_ret, "days": float(active_days)}
            rows_to_save.append({
                "strategy_id": str(sid),
                "trade_date": trade_date,
                "net_return": day_ret,
                "cum_return": cum_ret,
                "active_days": active_days,
            })
        if rows_to_save:
            out_path = shadow_output_path or (
                session_dir.parent.parent / "shadow" / f"shadow_daily_pnl_{trade_date}.parquet"
            )
            try:
                atomic_write_parquet(pd.DataFrame(rows_to_save), out_path)
            except Exception as exc:
                print(f"[warn] run_daily_paper_ci.py:840: {type(exc).__name__}: {exc}", file=sys.stderr)
        return out
    except Exception:
        return {}


def render_daily_report_markdown(
    *,
    trade_date: str,
    profile_id: str,
    book_id: str,
    book_kind: str,
    session_dir: Path,
    refresh_status: str,
    data_root: Path | None = None,
    etf_targets: pd.DataFrame | None = None,
    etf_status: str = "SKIPPED",
    etf_dir: Path | None = None,
    monthly_rebalance_due: bool = False,
    runtime_context_path: Path | None = None,
    allocation_weights: dict[str, float] | None = None,
    shadow_pnl: dict[str, dict[str, float]] | None = None,
) -> str:
    """Build a rich, scannable Chinese Markdown daily dashboard for GitHub Actions Summary."""
    name_map = _load_stock_name_map(data_root)
    market_snap = _load_market_snapshot(data_root, trade_date)
    nav_hist = _load_book_nav_history(session_dir, data_root)
    if not nav_hist.empty:
        nav_hist = nav_hist[nav_hist["trade_date"].le(trade_date)]
    stock_to_strats, strat_to_stocks = _strategy_stock_map(session_dir)
    weight_lookup = allocation_weights or {}
    shadow_pnl_map = shadow_pnl or {}

    def _stock_label(code: str) -> str:
        nm = name_map.get(code, "")
        return f"`{code}` {nm}".strip()

    def _short_strat(sid: str) -> str:
        base = STRATEGY_LABELS.get(sid, sid)
        w = weight_lookup.get(sid)
        if w is not None and w > 0:
            return f"{base}({w * 100:.0f}%)"
        return base

    lines: list[str] = [
        f"# 📊 量化模拟盘每日全景日报（{trade_date}）",
        "",
        f"> **方案**：`{profile_id}` ｜ **账本**：`{book_id}`（`{book_kind}`）｜ "
        f"**数据刷新**：`{refresh_status}` ｜ **无权益 ETF 通道**：`{etf_status}`",
        "",
    ]
    if profile_id in PROFILE_LABELS:
        lines.insert(1, f"**{PROFILE_LABELS[profile_id]}**")
    if monthly_rebalance_due and profile_id not in PURE_EQUITY_PROFILES:
        ctx_note = f"（已导出 `{runtime_context_path.name}`）" if runtime_context_path else ""
        lines.append(
            f"> 📅 **月度 FPE 调权提醒**：今日为本月第 1 个交易日{ctx_note}，建议结合 "
            "`factor-portfolio-engine`（Scheme A + 单策略风险封顶 `0.22`）复核月度配权。"
        )
        lines.append("")

    alerts: list[str] = []
    if etf_status.startswith(("WARN", "DEGRADED")):
        alerts.append(f"ETF 通道降级（{etf_status}）")
    for key, label in (("csi1000", "中证1000"), ("csi500", "中证500"), ("pcr", "期权 PCR")):
        snapshot = market_snap.get(key)
        if snapshot is None or snapshot["date"] != trade_date:
            source_date = snapshot["date"] if snapshot else "缺失"
            alerts.append(f"{label}数据日期为 {source_date}")

    # 0. Market & Portfolio KPI banner
    lines.append("## 0. 今日市场与组合核心仪表盘")
    kpi_rows: list[str] = [
        "| 维度 | 核心指标 | 说明 |",
        "| :--- | :--- | :--- |",
    ]
    if "csi1000" in market_snap:
        c1k = market_snap["csi1000"]
        trend_txt = {True: "站上60日线", False: "位于60日线下"}.get(c1k["above_ma60"], "60日均线样本不足")
        r20_txt = f"近20日 {c1k['ret20'] * 100:+.2f}%" if pd.notna(c1k["ret20"]) else ""
        kpi_rows.append(
            f"| **中证 1000** | 收盘 `{c1k['close']:.2f}`（**{c1k['ret1'] * 100:+.2f}%**） | {c1k['date']} ｜ {r20_txt} ｜ {trend_txt} |"
        )
    if "csi500" in market_snap:
        c5 = market_snap["csi500"]
        r20_txt = f"近20日 {c5['ret20'] * 100:+.2f}%" if pd.notna(c5["ret20"]) else ""
        kpi_rows.append(
            f"| **中证 500** | 收盘 `{c5['close']:.2f}`（**{c5['ret1'] * 100:+.2f}%**） | {c5['date']} ｜ {r20_txt} |"
        )
    if "pcr" in market_snap:
        pcr = market_snap["pcr"]
        pct_txt = f"60日分位 **{pcr['pct60'] * 100:.0f}%**" if pd.notna(pcr["pct60"]) else ""
        mood = "分位样本不足"
        if pd.notna(pcr["pct60"]):
            mood = "⚠️ 极端恐慌区" if pcr["pct60"] >= 0.85 else "正常区间"
        kpi_rows.append(f"| **上交所期权 PCR** | `{pcr['value']:.3f}` {pct_txt} | {pcr['date']} ｜ {mood} |")

    if not nav_hist.empty and nav_hist.iloc[-1]["trade_date"] == trade_date:
        last = nav_hist.iloc[-1]
        mdd = float(nav_hist["drawdown"].min())
        ex_day_txt = f"{float(last['excess_day']) * 100:+.2f}%" if pd.notna(last["excess_day"]) else "-"
        ex_cum_txt = f"{float(last['cum_excess']) * 100:+.2f}%" if pd.notna(last["cum_excess"]) else "-"
        kpi_rows.append(
            f"| **模拟盘净值（已跑 {len(nav_hist)} 日）** | 当日 **{float(last['net_return']) * 100:+.2f}%** ｜ "
            f"累计 **{float(last['cum_ret']) * 100:+.2f}%** | 当日超额 `{ex_day_txt}` ｜ 累计超额 **{ex_cum_txt}** ｜ 最大回撤 `{mdd * 100:.2f}%` |"
        )
        if pd.notna(last.get("cash_cny")) and pd.notna(last.get("equity_cny")) and last["equity_cny"] > 0:
            cash_weight_actual = float(last["cash_cny"] / last["equity_cny"])
            kpi_rows.append(
                f"| **收盘实际仓位** | 股票 **{1 - cash_weight_actual:.2%}** / 现金 **{cash_weight_actual:.2%}** "
                f"| 现金 ¥{last['cash_cny']:,.2f} ｜ 净资产 ¥{last['equity_cny']:,.2f} |"
            )
        if pd.notna(last.get("one_way_turnover")):
            kpi_rows.append(
                f"| **当日成交** | 单边换手 **{last['one_way_turnover']:.2%}** "
                f"| 买入 ¥{last['buy_notional_cny']:,.2f} ｜ 卖出 ¥{last['sell_notional_cny']:,.2f} "
                f"｜ 费用 ¥{last['fees_cny']:,.2f} |"
            )

    pt_path = session_dir / "portfolio_targets.parquet"
    active_pt = pd.DataFrame()
    w_col = "feasible_weight"
    if pt_path.is_file():
        pt = pd.read_parquet(pt_path)
        w_col = "feasible_weight" if "feasible_weight" in pt.columns else "target_weight"
        if not pt.empty and w_col in pt.columns:
            active_pt = pt[pt[w_col] > 1e-6].copy()
            stock_weight = float(active_pt[w_col].sum())
            cash_weight = max(0.0, 1.0 - stock_weight)
            n_stocks = int(active_pt["stock_code"].nunique()) if "stock_code" in active_pt.columns else 0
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
            kpi_rows.append(
                f"| **目标仓位与集中度** | 股票 **{stock_weight * 100:.2f}%** / 现金 **{cash_weight * 100:.2f}%**（**{n_stocks}** 只） "
                f"| 最大单票 **{max_stock_w * 100:.2f}%**（{_stock_label(max_stock_code)}）｜ 最大行业 **{max_ind_w * 100:.2f}%**（{max_ind_name}） |"
            )
            if max_stock_w > 0.05 + 1e-6:
                alerts.append(f"最大单票占比 {max_stock_w * 100:.2f}% 超过 5%")
            if max_ind_w > 0.25 + 1e-6:
                alerts.append(f"最大行业占比 {max_ind_w * 100:.2f}%（{max_ind_name}）超过 25%")

    if etf_targets is not None and not etf_targets.empty:
        sig_col = "signal_date_str" if "signal_date_str" in etf_targets.columns else "signal_date"
        sig_dt = str(etf_targets[sig_col].iloc[0]) if sig_col in etf_targets.columns else trade_date
        parts = []
        for _, r in etf_targets.iterrows():
            w_etf = float(r["target_weight"])
            if w_etf > 1e-6:
                code = str(r["security_code"])
                lbl = ETF_LABELS.get(code, "")
                parts.append(f"`{code}` {lbl} **{w_etf * 100:.0f}%**".strip())
        effective = pd.to_datetime(etf_targets.get("effective_date"), errors="coerce")
        effective_text = f"，生效日 `{effective.iloc[0].date()}`" if isinstance(effective, pd.Series) and pd.notna(effective.iloc[0]) else ""
        kpi_rows.append("| **无权益 ETF 观察** | " + " + ".join(parts) + f" | 月度信号日 `{sig_dt}`{effective_text} |")

    lines.extend(kpi_rows)
    lines.append("")

    # 1. ACTIVE 12 strategies full board (merged with daily_pnl.parquet!)
    dp_map: dict[str, dict[str, float]] = {}
    dp_path = session_dir / "daily_pnl.parquet"
    if dp_path.is_file():
        try:
            dp = pd.read_parquet(dp_path)
            if not dp.empty and "strategy_id" in dp.columns:
                for _, row in dp.iterrows():
                    dp_map[str(row["strategy_id"])] = {
                        "net_return": safe_float(row.get("net_return"), 0.0),
                        "capital_usage": safe_float(row.get("capital_usage"), 0.0),
                    }
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:1021: {type(exc).__name__}: {exc}", file=sys.stderr)

    ss_path = session_dir / "strategy_status.csv"
    lines.append("## 1. ACTIVE 策略信号与当日收益")
    shadow_lines: list[str] = ["## 6. SHADOW 影子观察池 & 数据源健康度"]
    if ss_path.is_file():
        ss = pd.read_csv(ss_path)
        active_df = ss[ss["run_state"] == "ACTIVE"] if "run_state" in ss.columns else ss
        shadow_df = ss[ss["run_state"] == "SHADOW"] if "run_state" in ss.columns else pd.DataFrame()

        lines.extend([
            "| 策略（基准占比） | 状态 | 当日净收益 | 信号股数 | 今日前 3 只代表选股 | 备注 |",
            "| :--- | :---: | :---: | :---: | :--- | :--- |",
        ])
        for _, row in active_df.iterrows():
            sid = str(row.get("strategy_id", ""))
            st = str(row.get("status", ""))
            sig_n = safe_int(row.get("current_signal_count", 0), 0)
            pnl_info = dp_map.get(sid)
            pos_label = "有新信号" if sig_n > 0 else "无新信号"
            if pnl_info is not None and pd.notna(pnl_info["capital_usage"]):
                pos_label += f" / 策略资金使用 {pnl_info['capital_usage']:.2%}"
            ret_txt = f"**{pnl_info['net_return'] * 100:+.2f}%**" if pnl_info is not None and pd.notna(pnl_info["net_return"]) else "-"
            top3 = strat_to_stocks.get(sid, [])[:3] if sig_n > 0 else []
            top3_txt = "、".join(_stock_label(c) for c in top3) if top3 else "-"
            reason = "" if pd.isna(row.get("reason")) else str(row.get("reason"))
            if st == "OBSERVATION_ONLY":
                alerts.append(f"已分配权重的策略 `{sid}` 处于仅观察模式，不能生成模拟订单")
            if reason == "rebalance_not_due:monthly":
                reason = "今日不触发月度调仓"
            if sid in {"sniper_panic_pcr_breadth_v1", "panic_rebound_v1"} and sig_n > 0:
                reason = f"🔥 触发恐慌信号! {reason}".strip()
            lines.append(
                f"| {_short_strat(sid)} (`{sid}`) | {pos_label} `{st}` | {ret_txt} | {sig_n} | {top3_txt} | {reason or '-'} |"
            )
            if str(row.get("execution_status", "SUCCEEDED")) not in {"SUCCEEDED", "OK", ""}:
                alerts.append(f"ACTIVE 策略 `{sid}` 执行状态异常：{row.get('execution_status')}")

        if not shadow_df.empty:
            shadow_lines.extend([
                "### A 股股票影子观察池（不占资金，独立虚拟账本 T+1 VWAP 复权记账）",
                "| 影子策略 | 观察状态 | 当日净收益 | 累计净收益 | 今日信号股数 | 今日前 3 只代表选股 | 说明 |",
                "| :--- | :---: | :---: | :---: | :---: | :--- | :--- |",
            ])
            for _, row in shadow_df.iterrows():
                sid = str(row.get("strategy_id", ""))
                st = str(row.get("status", ""))
                sig_n = safe_int(row.get("current_signal_count", 0), 0)
                pnl_info = shadow_pnl_map.get(sid) or dp_map.get(sid)
                day_r = pnl_info.get("net_return") if pnl_info is not None else None
                cum_r = pnl_info.get("cum_return") if pnl_info is not None else None
                days_n = int(pnl_info.get("days", 0)) if pnl_info is not None else 0
                ret_txt = f"**{day_r * 100:+.2f}%**" if day_r is not None and pd.notna(day_r) else "-"
                cum_txt = (
                    f"**{cum_r * 100:+.2f}%** ({days_n}日)"
                    if cum_r is not None and pd.notna(cum_r) and days_n > 0
                    else "-"
                )
                top3 = strat_to_stocks.get(sid, [])[:3] if sig_n > 0 else []
                top3_txt = "、".join(_stock_label(c) for c in top3) if top3 else "-"
                reason = "" if pd.isna(row.get("reason")) else str(row.get("reason"))
                shadow_lines.append(
                    f"| {_short_strat(sid)} (`{sid}`) | `{st}` | {ret_txt} | {cum_txt} | {sig_n} | {top3_txt} | {reason or '-'} |"
                )

        etf_shadow_rows = _load_etf_shadow_ledger(etf_dir, trade_date)
        if etf_shadow_rows:
            shadow_lines.extend([
                "",
                "### 跨资产无权益 ETF 影子账本（0% A股权益，已过修后 Gate 3 & Gate 4）",
                "| ETF 影子策略 | 统计日 | 当日净收益 | 近 20 日收益 | 今年累计收益 | 今年最大回撤 |",
                "| :--- | :---: | :---: | :---: | :---: | :---: |",
            ])
            for er in etf_shadow_rows:
                ytd_r = f"**{er['ytd_ret'] * 100:+.2f}%**" if pd.notna(er["ytd_ret"]) else "-"
                ytd_m = f"`{er['ytd_mdd'] * 100:.2f}%`" if pd.notna(er["ytd_mdd"]) else "-"
                shadow_lines.append(
                    f"| {er['label']} (`{er['strategy_id']}`) | `{er['last_date']}` | "
                    f"**{er['ret1'] * 100:+.2f}%** | {er['ret20'] * 100:+.2f}% | {ytd_r} | {ytd_m} |"
                )
    else:
        lines.append("- 未找到 `strategy_status.csv`。")
    lines.append("")

    # 2. Industry Distribution Top 10
    lines.append("## 2. 次日目标持仓行业分布 Top 10")
    if not active_pt.empty and "industry" in active_pt.columns:
        ind_summary = (
            active_pt.groupby("industry", as_index=False)
            .agg(weight=(w_col, "sum"), count=("stock_code", "nunique"))
            .sort_values("weight", ascending=False)
            .head(10)
        )
        max_w = float(ind_summary["weight"].max()) if not ind_summary.empty else 1.0
        lines.extend([
            "| 排名 | 行业 | 持股数 | 权重占比 | 分布条 |",
            "| :---: | :--- | :---: | :---: | :--- |",
        ])
        for idx, (_, r) in enumerate(ind_summary.iterrows(), start=1):
            w_val = float(r["weight"])
            lines.append(
                f"| {idx} | {r['industry']} | {int(r['count'])} | **{w_val * 100:.2f}%** | `{_fmt_bar(w_val, max_w)}` |"
            )
    else:
        lines.append("- 次日无目标持仓或缺少行业数据。")
    lines.append("")

    # 3. Next-day Netted Orders (Buy & Sell Top 15 + Collapsible Full List)
    lines.append("## 3. 次日净额调仓单（带中文名与来源策略）")
    ord_path = session_dir / "netted_orders.parquet"
    if ord_path.is_file():
        ords = pd.read_parquet(ord_path)
        if not ords.empty and "action" in ords.columns:
            ords = ords.copy()
            ords["_act"] = ords["action"].astype(str).str.upper()
            ords["_abs_n"] = pd.to_numeric(ords.get("order_notional", 0.0), errors="coerce").abs().fillna(0.0)
            buys = ords[ords["_act"] == "BUY"].sort_values("_abs_n", ascending=False)
            sells = ords[ords["_act"] == "SELL"].sort_values("_abs_n", ascending=False)
            executable = pd.concat([buys, sells], ignore_index=True)
            turnover_est = float(pd.to_numeric(ords.get("delta_weight", 0.0), errors="coerce").abs().sum()) / 2.0
            latest = nav_hist.iloc[-1] if not nav_hist.empty else pd.Series(dtype=float)
            equity = latest.get("equity_cny")
            ordered_turnover = f" ｜ 下单单边换手 {executable['_abs_n'].sum() / (2 * equity):.2%}" if pd.notna(equity) and equity > 0 else ""
            lines.append(
                f"- **调仓汇总**：买入 **{len(buys)}** 笔（约 ¥{float(buys['_abs_n'].sum()):,.0f}），"
                f"卖出 **{len(sells)}** 笔（约 ¥{float(sells['_abs_n'].sum()):,.0f}），目标单边换手 **{turnover_est * 100:.2f}%**"
                f" ｜ 维持 {ords['_act'].eq('HOLD').sum()} 行，"
                f"不足最小申报数量 {ords['_act'].eq('LOT_TOO_SMALL').sum()} 行{ordered_turnover}"
            )
            if pd.notna(equity) and equity > 0 and latest.get("trade_date") == trade_date:
                lines.append(
                    f"- 按参考价和申报股数估算，买单占收盘净资产 **{buys['_abs_n'].sum() / equity:.2%}**，"
                    f"卖单占 **{sells['_abs_n'].sum() / equity:.2%}**。实际模拟成交以次日结算为准。"
                )
            too_small = ords.loc[ords["_act"].eq("LOT_TOO_SMALL"), "stock_code"]
            if not too_small.empty:
                lines.append("- 未达最小申报数量，未下单的标的包括 " + "、".join(_stock_label(c) for c in too_small.head(10)))
            lines.append("")

            def _render_order_table(df_sub: pd.DataFrame, title: str, limit: int) -> None:
                if df_sub.empty:
                    return
                lines.extend([
                    f"### {title}",
                    "| 方向 | 股票 | 行业 | 当前→目标权重 | 调仓股数 | 预估金额 | 来源策略 |",
                    "| :---: | :--- | :--- | :---: | :---: | :---: | :--- |",
                ])
                for _, r in df_sub.head(limit).iterrows():
                    code = str(r.get("stock_code", ""))
                    ind = str(r.get("industry", "-"))
                    cw = safe_float(r.get("current_weight", 0.0), 0.0)
                    tw = safe_float(r.get("target_weight", 0.0), 0.0)
                    sh = pd.to_numeric(r.get("order_shares"), errors="coerce")
                    sh_text = f"{int(sh):,}" if pd.notna(sh) else "-"
                    notional = float(r["_abs_n"])
                    src_list = [STRATEGY_LABELS.get(s, s).split("(")[0] for s in stock_to_strats.get(code, [])[:3]]
                    src_txt = "、".join(src_list) if src_list else "-"
                    icon = "🟢 买" if r["_act"] == "BUY" else "🔴 卖"
                    lines.append(
                        f"| {icon} | {_stock_label(code)} | {ind} | {cw * 100:.2f}%→{tw * 100:.2f}% | {sh_text} | ¥{notional:,.0f} | {src_txt} |"
                    )
                lines.append("")

            _render_order_table(buys, "主要买入单 Top 15", 15)
            _render_order_table(sells, "主要卖出单 Top 15", 15)
            if max(len(buys), len(sells)) > 15:
                lines.append(f"<details><summary>📋 展开 {len(executable)} 笔次日净额调仓单（完整 Excel 版见底部 Artifacts `netted_orders_{trade_date}.csv`）</summary>\n")
                _render_order_table(executable, "买卖订单", 200)
                if len(executable) > 200:
                    lines.append(f"*（仅在网页展示前 200 笔，其余请下载 `netted_orders_{trade_date}.csv` 查看）*")
                lines.append("</details>\n")
        else:
            lines.append("- 次日净额调仓单：0 笔（维持现状）。\n")
    else:
        lines.append("- 未找到 `netted_orders.parquet`。\n")

    # 4. Target Holdings Top 30 + Collapsible Full List
    lines.append("## 4. 当前目标持仓股票（带中文名与命中策略）")
    if not active_pt.empty:
        pt_sorted = active_pt.sort_values(w_col, ascending=False).reset_index(drop=True)

        def _render_holdings_rows(df_sub: pd.DataFrame, start_rank: int = 1) -> None:
            lines.extend([
                "| 排名 | 股票 | 行业 | 目标权重 | 命中策略数 | 买入它的策略 |",
                "| :---: | :--- | :--- | :---: | :---: | :--- |",
            ])
            for idx, (_, r) in enumerate(df_sub.iterrows(), start=start_rank):
                code = str(r.get("stock_code", ""))
                ind = str(r.get("industry", "-"))
                w_val = float(r[w_col])
                cnt = int(pd.to_numeric(r.get("contributing_strategy_count", 1), errors="coerce") or 1)
                src_list = [STRATEGY_LABELS.get(s, s).split("(")[0] for s in stock_to_strats.get(code, [])]
                src_txt = "、".join(src_list[:4]) + ("…" if len(src_list) > 4 else "") if src_list else "-"
                lines.append(f"| {idx} | {_stock_label(code)} | {ind} | **{w_val * 100:.2f}%** | {cnt} | {src_txt} |")

        lines.append("### 核心重仓 Top 30")
        _render_holdings_rows(pt_sorted.head(30), start_rank=1)
        lines.append("")
        if len(pt_sorted) > 30:
            lines.append(
                f"<details><summary>📋 点击展开剩余 {len(pt_sorted) - 30} 只持仓股票（共 {len(pt_sorted)} 只；Excel 完整表见底部 Artifacts `holdings_{trade_date}.csv`）</summary>\n"
            )
            _render_holdings_rows(pt_sorted.iloc[30:], start_rank=31)
            lines.append("\n</details>\n")
    else:
        lines.append("- 当前目标持仓为空。\n")

    # 5. Recent 15 trading days NAV & Excess table + Execution Fill Audit
    lines.append("## 5. 近期累计净值走势 & 成交拦截审计")
    if not nav_hist.empty:
        recent = nav_hist.tail(15).iloc[::-1]
        lines.extend([
            "| 交易日 | 组合日收益 | 组合累计净值 | 中证1000日涨跌 | 当日超额 | 累计超额 | 活跃引擎数 |",
            "| :--- | :---: | :---: | :---: | :---: | :---: | :---: |",
        ])
        for _, r in recent.iterrows():
            br = f"{float(r['bench_ret']) * 100:+.2f}%" if pd.notna(r["bench_ret"]) else "-"
            ed = f"{float(r['excess_day']) * 100:+.2f}%" if pd.notna(r["excess_day"]) else "-"
            ec = f"**{float(r['cum_excess']) * 100:+.2f}%**" if pd.notna(r["cum_excess"]) else "-"
            ac = int(r["active_strategy_count"]) if "active_strategy_count" in r and pd.notna(r["active_strategy_count"]) else 0
            lines.append(
                f"| `{r['trade_date']}` | **{float(r['net_return']) * 100:+.2f}%** | `{float(r['nav']):.4f}` | {br} | {ed} | {ec} | {ac} |"
            )
        lines.append("")

    fills_path = session_dir / "fills.parquet"
    if fills_path.is_file():
        try:
            fl = pd.read_parquet(fills_path)
            if not fl.empty:
                if "execution_status" in fl.columns:
                    status = fl["execution_status"]
                    counts = status.value_counts()
                    rejected_rows = fl[status.eq("REJECTED")]
                    accepted = fl[status.isin(["FILLED", "PARTIAL"])]
                    message = (
                        f"- **成交审计**：全成 `{counts.get('FILLED', 0)}` 笔，"
                        f"部分成交 `{counts.get('PARTIAL', 0)}` 笔，拒绝 `{counts.get('REJECTED', 0)}` 笔，"
                        f"内部划转 `{int(fl.get('internal_shares', pd.Series(dtype=float)).gt(0).sum())}` 行"
                    )
                else:
                    accepted_mask = fl.get("can_enter", pd.Series(True, index=fl.index)).fillna(False)
                    accepted, rejected_rows = fl[accepted_mask], fl[~accepted_mask]
                    message = f"- **成交审计**：成功成交 `{len(accepted)}` 笔，拦截/拒单 `{len(rejected_rows)}` 笔"
                avg_slip = float(pd.to_numeric(accepted["slippage_bps"], errors="coerce").mean()) if "slippage_bps" in fl.columns else float("nan")
                slip_txt = f"，平均滑点 `{avg_slip:.1f}bp`" if pd.notna(avg_slip) else ""
                lines.append(message + slip_txt)
                if not rejected_rows.empty and "reject_reason" in rejected_rows:
                    reasons_cnt = rejected_rows["reject_reason"].astype(str).value_counts().head(5).to_dict()
                    reasons_fmt = "、".join(f"`{k}` ×{v}" for k, v in reasons_cnt.items())
                    lines.append(f"  - 拦截原因分布：{reasons_fmt}")
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:1273: {type(exc).__name__}: {exc}", file=sys.stderr)
    lines.append("")

    # 6. Shadow & Data Health + Alerts
    dh_path = session_dir / "data_health.parquet"
    if dh_path.is_file():
        dh = pd.read_parquet(dh_path)
        total_checks = len(dh)
        pass_cnt = int((dh["status"] == "PASS").sum()) if "status" in dh.columns else 0
        warn_rows = dh[dh["status"] == "WARN"] if "status" in dh.columns else pd.DataFrame()
        block_rows = dh[dh["status"] == "BLOCK"] if "status" in dh.columns else pd.DataFrame()
        shadow_lines.append("")
        shadow_lines.append(
            f"### 数据源健康度：**{pass_cnt}/{total_checks} PASS**（`WARN={len(warn_rows)}`，`BLOCK={len(block_rows)}`）"
        )
        if not block_rows.empty:
            alerts.append(f"数据源出现 {len(block_rows)} 项 BLOCK 阻断")
            for _, row in block_rows.head(10).iterrows():
                shadow_lines.append(f"- BLOCK: `{row.get('strategy_id')}` / `{row.get('dataset_id')}` ({row.get('reason')})")
        if not warn_rows.empty:
            alerts.append(f"数据源出现 {len(warn_rows)} 项 WARN 提示")
            for _, row in warn_rows.head(10).iterrows():
                shadow_lines.append(f"- WARN: `{row.get('strategy_id')}` / `{row.get('dataset_id')}` ({row.get('reason')})")
    else:
        shadow_lines.append("- 未找到 `data_health.parquet`。")
        alerts.append("缺失 data_health.parquet")

    lines.extend(shadow_lines)
    lines.append("")
    sc_plan_path = session_dir / "small_cap_plan.json"
    if sc_plan_path.is_file():
        try:
            sc_payload = json.loads(sc_plan_path.read_text(encoding="utf-8"))
            if not isinstance(sc_payload, dict):
                raise ValueError("small_cap_plan payload must be a JSON object")
            sc_sum = sc_payload.get("summary") or {}
            sc_sweep = sc_payload.get("cash_sweep") or {}
            lines.append("## 6.5 小资金实盘适配计划（Small-Cap Adapter）")
            lines.append(
                f"- **账户预算**：`¥{float(sc_sum.get('capital_cny', 0.0)):,.0f}`"
                f" ｜ 目标持仓 `{int(sc_sum.get('target_positions', 0))}` 只"
                f" ｜ 资金利用率 `{float(sc_sum.get('invested_ratio', 0.0)) * 100:.1f}%`"
                f"（已配 `¥{float(sc_sum.get('invested_cny', 0.0)):,.0f}`，闲置 `¥{float(sc_sum.get('idle_cash_cny', 0.0)):,.0f}`）"
            )
            sweep_sym = sc_sweep.get("symbol") or "无"
            sweep_amt = float(sc_sweep.get("amount_cny", 0.0))
            lines.append(
                f"- **执行过滤与节流**：股价上限 `≤¥{float(sc_sum.get('max_price_cny', 50.0)):.0f}`"
                f" ｜ ADV 下限 `≥¥{float(sc_sum.get('min_adv_cny', 30_000_000.0)) / 1e6:.0f}M`"
                f" ｜ 缓冲 `{float(sc_sum.get('buffer_multiplier', 2.5)):.1f}x`"
                f" ｜ 免调带 `{float(sc_sum.get('no_trade_band_pct', 0.30)) * 100:.0f}%`（跳过 `{int(sc_sum.get('skipped_no_trade_band', 0))}` 笔微调）"
                f" ｜ 预估总费用 `¥{float(sc_sum.get('estimated_total_fee_cny', 0.0)):.2f}`"
            )
            if sc_sweep.get("active"):
                lines.append(f"- **闲置现金扫货基**：申购/买入 `{sweep_sym}` 约 `¥{sweep_amt:,.0f}`")
            sc_ord_path = session_dir / "small_cap_orders.parquet"
            if sc_ord_path.is_file():
                sc_ord = pd.read_parquet(sc_ord_path)
                if not sc_ord.empty:
                    lines.append("")
                    lines.append("| 方向 | 代码 | 名称 | 现有股 | 目标股 | 变动股 | 参考价 | 成交额(元) | 预估费(元) |")
                    lines.append("| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |")
                    for _, srow in sc_ord.sort_values(["side", "notional_cny"], ascending=[True, False]).head(30).iterrows():
                        scode = str(srow.get("stock_code", ""))
                        lines.append(
                            f"| {srow.get('side', '')} | `{scode}` | {name_map.get(scode, '')} | "
                            f"{int(srow.get('current_shares', 0)):,} | {int(srow.get('target_shares', 0)):,} | "
                            f"{int(srow.get('delta_shares', 0)):+,} | {float(srow.get('price', 0.0)):.2f} | "
                            f"{float(srow.get('notional_cny', 0.0)):,.0f} | {float(srow.get('estimated_fee_cny', 0.0)):.2f} |"
                        )
            lines.append("")
        except Exception as exc:
            print(f"[warn] run_daily_paper_ci.py:1343: {type(exc).__name__}: {exc}", file=sys.stderr)

    lines.append("## 7. 风险与异常告警")
    if alerts:
        for item in alerts:
            lines.append(f"- ⚠️ {item}")
    else:
        lines.append("- ✅ 无告警（全部数据、单票、行业及引擎执行均正常）")
    lines.append("")
    return "\n".join(lines)


def _write_step_summary(markdown: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary_file:
        with Path(summary_file).open("a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")


def build_small_cap_config_from_args(args: argparse.Namespace) -> SmallCapConfig | None:
    """Build an opt-in SmallCapConfig from CLI args; returns None when disabled (default)."""
    budget = safe_float(getattr(args, "small_cap_budget", 0.0), 0.0)
    if budget <= 0.0:
        return None
    max_pos = int(getattr(args, "small_cap_max_positions", 0) or 0)
    if max_pos <= 0:
        max_pos = 30 if budget <= 350_000.0 else (40 if budget <= 600_000.0 else 50)
    raw_sweep = str(getattr(args, "small_cap_cash_sweep", "511880.SH") or "").strip()
    sweep_symbol = None if (not raw_sweep or raw_sweep.lower() == "none") else raw_sweep
    return SmallCapConfig(
        capital_cny=budget,
        max_positions=max_pos,
        max_price_cny=float(getattr(args, "small_cap_max_price", 50.0)),
        min_adv_cny=float(getattr(args, "small_cap_min_adv", 30_000_000.0)),
        min_commission_cny=float(getattr(args, "small_cap_min_commission", 0.0)),
        cash_sweep_symbol=sweep_symbol,
    )




def _compute_paper_deviation_summary(session_dir: Path, book_dir: Path) -> pd.DataFrame:
    """Compute paper-vs-model deviation summary if attribution parquet is present."""
    candidates = [
        session_dir / "deviation_attribution.parquet",
        book_dir / "deviation_attribution.parquet",
        session_dir / "paper_deviation.parquet",
        book_dir / "paper_deviation.parquet",
    ]
    for cand in candidates:
        if cand.is_file():
            try:
                raw = pd.read_parquet(cand)
                return summarize_paper_deviation(raw)
            except Exception:
                return pd.DataFrame()
    return pd.DataFrame()


def _render_paper_deviation_section(dev_summary: pd.DataFrame) -> str:
    """Render concise Markdown section for paper-vs-backtest deviation monitoring."""
    if dev_summary is None or dev_summary.empty:
        return ""
    lines = [
        "",
        "## 模拟盘 vs 回测偏差监控 (Paper Reconcile)",
        "",
        "| 策略 | 样本日数 | 累计偏差 | 年化漂移 | 未解释偏差均值 | 状态 | 原因 |",
        "| :--- | ---: | ---: | ---: | ---: | :---: | :--- |",
    ]
    for _, row in dev_summary.iterrows():
        passed = bool(row.get("paper_drift_passed", True))
        badge = "PASS" if passed else "WATCH"
        cum_gap = float(row.get("cum_gap", 0.0))
        ann_drift = float(row.get("ann_drift", 0.0))
        unexp = float(row.get("mean_abs_unexplained", 0.0))
        lines.append(
            f"| `{row.get('strategy_id', '')}` | {int(row.get('n_sessions', 0))} | "
            f"{cum_gap:+.4f} | {ann_drift:+.2%} | {unexp:.4f} | **{badge}** | `{row.get('reason', '')}` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Daily CI runner for live_low_turnover_v1 paper simulation")
    parser.add_argument("--date", default="", help="Trade date YYYY-MM-DD (defaults to Asia/Shanghai today)")
    parser.add_argument("--profile", default=DEFAULT_PROFILE, help="SAA profile preset ID")
    parser.add_argument("--book", default=DEFAULT_REHEARSAL_BOOK, help="Paper book ID")
    parser.add_argument("--skip-refresh", action="store_true", help="Skip Tushare incremental refresh")
    parser.add_argument("--passport", help="Optional strategy-evaluation passport JSON (fail-closed)")
    parser.add_argument("--passport-preset", help="Optional preset name required in strategy passport")
    parser.add_argument("--skip-etf", action="store_true", help="Skip ETF defense refresh")
    parser.add_argument("--portfolio-release", default="", help="Optional approved FPE portfolio_release.json")
    parser.add_argument("--portfolio-approval", default="", help="Optional FPE portfolio_approval.json")
    parser.add_argument("--export-runtime-context", action="store_true", help="Force export runtime context")
    parser.add_argument("--small-cap-budget", type=float, default=0.0, help="Opt-in small-capital overlay budget in CNY (e.g. 300000 or 500000; 0 disables)")
    parser.add_argument("--small-cap-max-positions", type=int, default=0, help="Optional max holdings for small-cap adapter (0=auto: 30 for <=350k, 40 for <=600k, else 50)")
    parser.add_argument("--small-cap-max-price", type=float, default=50.0, help="Max share price CNY for small-cap adapter (default 50.0)")
    parser.add_argument("--small-cap-min-adv", type=float, default=30_000_000.0, help="Minimum 20d ADV CNY floor for small-cap adapter (default 30000000)")
    parser.add_argument("--small-cap-min-commission", type=float, default=0.0, help="Min commission per order in CNY (default 0.0 for fee-exempt accounts; set 5.0 otherwise)")
    parser.add_argument("--small-cap-cash-sweep", default="511880.SH", help="Idle cash sweep ETF symbol (default 511880.SH; pass 'none' to disable)")
    args = parser.parse_args(argv)
    from short_alpha_admission.config.passport_verify import enforce_admission_passport
    _p_ok, _p_payload = enforce_admission_passport(
        args.passport or os.environ.get("SAA_ADMISSION_PASSPORT"),
        expected_preset=args.passport_preset,
    )
    if not _p_ok:
        print(canonical_json_dumps(_p_payload, ensure_ascii=False, sanitize_non_finite=True))
        return 2
    if args.book == STABLE_BOOK and os.environ.get("SAA_ALLOW_STABLE_REHEARSAL_BOOK", "").strip() != "1":
        parser.error(
            "the stable rehearsal book is reserved for the daily_paper workflow; "
            "set SAA_ALLOW_STABLE_REHEARSAL_BOOK=1 to override"
        )
    if not args.book or not all(character.isascii() and (character.isalnum() or character in "_-") for character in args.book):
        parser.error("--book must contain only letters, digits, underscores, or hyphens")

    project = project_root()
    app, _ = resolve_app_config([])
    date_explicit = bool(args.date.strip())
    trade_date = args.date.strip() or shanghai_today_iso()
    try:
        if date.fromisoformat(trade_date).isoformat() != trade_date:
            raise ValueError
    except ValueError:
        parser.error("--date must be in YYYY-MM-DD format")
    calendar_path = app.paths.data_root / "tushare" / "trade_cal" / "all.parquet"
    trade_date, settle_note = resolve_settle_trade_date(
        trade_date,
        calendar_path=calendar_path,
        date_explicit=date_explicit,
    )
    if settle_note:
        print(canonical_json_dumps({"stage": "settle_window", "status": "CLAMPED", "detail": settle_note}, ensure_ascii=False, sanitize_non_finite=True))
        _write_step_summary(f"收盘后结算窗口未到点，已将结算日钳制到 `{trade_date}`（{settle_note}）。")
    state_root = canonical_output_root(project).parent
    book_dir = canonical_output_root(project) / "paper" / args.book
    committed_session = book_dir / "sessions" / f"trade_date={trade_date}"

    is_open, cal_reason = check_a_share_trading_day(
        trade_date,
        app.paths.data_root,
        allow_remote_lookup=not args.skip_refresh,
    )
    if cal_reason == UNKNOWN_CALENDAR:
        _write_step_summary(f"无法确认 {trade_date} 的交易日历，请检查 SSE 日历覆盖和 Tushare 访问。")
        return 2
    if not is_open:
        msg = f"# 📊 量化模拟盘每日全景日报（{trade_date}）\n\n- 今日 A 股休市（{cal_reason}），已自动跳过增量刷新与模拟盘。\n"
        print(msg)
        reports_dir = state_root / "daily_reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(reports_dir / f"daily_report_{trade_date}.md", msg)
        holiday_dir = book_dir / "holidays"
        holiday_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(holiday_dir / f"{trade_date}.done", cal_reason)
        _write_step_summary(msg)
        return 0

    runtime = resolve_runtime_paths(run_config(args.profile, project_root=project), app)
    activation = policy(app.daily.activation_policy)
    contract = execution_contract(runtime, app)
    roster = [item.strategy_id for item in runtime.allocations if item.enabled]
    effective_history_start = runtime.start
    previous_receipts = sorted((book_dir / "sessions").glob("trade_date=*/manifest.json"))
    previous_manifest: dict[str, Any] = {}
    if previous_receipts:
        try:
            loaded_prev = json.loads(previous_receipts[-1].read_text(encoding="utf-8"))
            if isinstance(loaded_prev, dict):
                previous_manifest = loaded_prev
        except (OSError, json.JSONDecodeError):
            previous_manifest = {}
        effective_history_start = str(previous_manifest.get("history_start") or effective_history_start)

    release_text = args.portfolio_release.strip() or os.environ.get("SAA_PORTFOLIO_RELEASE", "").strip()
    approval_text = args.portfolio_approval.strip() or os.environ.get("SAA_PORTFOLIO_APPROVAL", "").strip()
    release_path = Path(release_text).expanduser().resolve() if release_text else None
    approval_path = Path(approval_text).expanduser().resolve() if approval_text else None

    # The existing 38 book predates netted shares and has no opening cash
    # balance. Keep its original execution model for gap days and today's run.
    account_execution = args.book != STABLE_BOOK
    if args.book == STABLE_BOOK and previous_receipts:
        mode = previous_manifest.get("account_execution")
        if mode not in (None, "netted_shares_v1"):
            raise RuntimeError(f"Unknown rehearsal accounting mode: {mode}")
        account_execution = mode == "netted_shares_v1"
    small_cap_cfg = build_small_cap_config_from_args(args)
    run_session = partial(
        run_paper_daily,
        root=project,
        project_root=project,
        strategy_ids=roster,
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
        account_execution=account_execution,
        code_revision=os.environ.get("GITHUB_SHA"),
        **({"small_cap_config": small_cap_cfg} if small_cap_cfg is not None else {}),
    )
    refresh_status = "SKIPPED"
    cold_start = False
    backfill_start = ""
    session_committed = (committed_session / "manifest.json").is_file()
    if session_committed:
        refresh_status = "REUSED_SESSION"
    elif not args.skip_refresh:
        if not os.environ.get("TUSHARE_TOKEN", "").strip():
            err_msg = (
                f"# 量化模拟盘执行失败（{trade_date}）\n\n"
                "- 缺少 `TUSHARE_TOKEN` 环境变量，请在 GitHub 仓库 Settings → Secrets and variables → Actions "
                "中添加 `TUSHARE_TOKEN` 后重试。\n"
            )
            print(err_msg, file=sys.stderr)
            _write_step_summary(err_msg)
            return 2
        ensure_trade_calendar_bootstrapped(app.paths.data_root, trade_date=trade_date)
        ensure_index_weights_bootstrapped(
            app.paths.data_root, trade_date, include_csi300=args.profile in CSI300_PROFILES,
        )

        backfill_start = os.environ.get("SAA_BACKFILL_START_DATE", "").strip() or (app.refresh.backfill_start or "")
        if not backfill_start:
            required_depth_start = (pd.Timestamp(trade_date) - pd.Timedelta(days=420)).date().isoformat()
            depth_grace_cutoff = (pd.Timestamp(required_depth_start) + pd.Timedelta(days=14)).date().isoformat()
            ledger_path = app.paths.data_root / "source_publish_times.json"
            if ledger_path.is_file():
                try:
                    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
                    if not isinstance(ledger, dict):
                        raise ValueError("source_publish_times ledger must be a JSON object")
                    sd_dates = sorted(
                        ledger.get("datasets", {}).get("stock_daily", {}).get("by_trade_date", {}).keys()
                    )
                    if sd_dates:
                        if str(sd_dates[0])[:10] > depth_grace_cutoff:
                            # Warm-started cache lacks full 420d warmup depth (needed by 250d CGO
                            # and 180d trend/regime windows); backfill missing earlier sessions once.
                            backfill_start = required_depth_start
                        else:
                            backfill_start = str(sd_dates[-1])[:10]
                except Exception as exc:
                    print(f"[warn] run_daily_paper_ci.py:1587: {type(exc).__name__}: {exc}", file=sys.stderr)
            if not backfill_start:
                cold_start = True
                backfill_start = required_depth_start
        if backfill_start:
            app = replace(app, refresh=replace(app.refresh, backfill_start=backfill_start))
        ortho_status = refresh_orthogonal_inputs(
            app.paths.data_root,
            roster=roster,
            trade_date=trade_date,
            token=os.environ.get("TUSHARE_TOKEN", "").strip() or None,
            refresh=True,
        )
        if ortho_status.get("c2_status") != "NOT_USED" or ortho_status.get("engine8_status") != "NOT_USED":
            print(canonical_json_dumps({"stage": "orthogonal_inputs", **ortho_status}, ensure_ascii=False, sanitize_non_finite=True))
            if ortho_status.get("engine8_status") not in {"NOT_USED", "CHECKED_NO_EVENTS", "RECEIPT_EXISTS"}:
                print("::warning::Engine 8 公告数据待核验，须通过当日数据凭证检查。")
            _write_step_summary(
                f"正交数据 · C2 `{ortho_status['c2_status']}` · Engine 8 `{ortho_status['engine8_status']}`\n\n"
            )
        refresh_res = run_refresh(date=trade_date, profile_ids=[args.profile], app=app)
        refresh_status = str(refresh_res.get("status", "UNKNOWN"))
        print(
            canonical_json_dumps(
                {
                    "stage": "data_refresh",
                    "status": refresh_status,
                    "trade_date": trade_date,
                    "details": refresh_res.get("profiles", {}).get(args.profile)
                    if refresh_status not in {"COMPLETE", "DATA_READY", "SKIPPED"}
                    else None,
                },
                ensure_ascii=False,
                default=str, sanitize_non_finite=True)
        )
        if refresh_status not in {"COMPLETE", "DATA_READY", "SKIPPED"}:
            _write_step_summary(f"数据刷新未完成（{trade_date}）\n\n- `{refresh_status}`")
            return 2
        _, data_release = release_manifest(data_release_root(project), trade_date, config_sha256(runtime))
        if not data_release or data_release.get("status") != "DATA_READY":
            _write_step_summary(f"缺少 {trade_date} 对应的 DATA_READY 数据发布凭证，模拟盘未结算。")
            return 2

    if cold_start and backfill_start and not previous_receipts:
        effective_history_start = max(str(runtime.start)[:10], backfill_start)

    if previous_receipts and not session_committed and not (release_path or approval_path):
        def refresh_rehearsal_day(day: str) -> str:
            if args.skip_refresh:
                return "SKIPPED"
            if "idx_rebal_semiannual_v1" in roster:
                print(f"Engine 8 {day} {check_engine8_day(app.paths.data_root, day)}")
            gap_refresh = run_refresh(date=day, profile_ids=[args.profile], app=app)
            gap_status = str(gap_refresh.get("status", "UNKNOWN"))
            print(
                canonical_json_dumps(
                    {
                        "stage": "data_refresh",
                        "status": gap_status,
                        "trade_date": day,
                        "recovery": True,
                    },
                    ensure_ascii=False,
                    default=str, sanitize_non_finite=True)
            )
            return gap_status

        def run_rehearsal_day(day: str) -> Path:
            return run_session(
                trade_date=day,
                history_start=effective_history_start,
                require_data_release=False,
            )

        replay_missed_rehearsal_sessions(
            book=book_dir,
            trade_date=trade_date,
            calendar_path=calendar_path,
            refresh_day=refresh_rehearsal_day,
            run_day=run_rehearsal_day,
        )

    etf_status = "SKIPPED"
    etf_base_dir = state_root / "etf_defense"
    etf_targets = pd.DataFrame()
    etf_out_dir = None
    if not args.skip_etf and args.profile not in PURE_EQUITY_PROFILES:
        token = os.environ.get("TUSHARE_TOKEN", "").strip()
        etf_targets, etf_status, etf_out_dir = refresh_etf_snapshot(
            root=etf_base_dir, trade_date=trade_date, token=token,
            refresh=(not args.skip_refresh and not session_committed),
        )
    if session_committed:
        session_dir = committed_session
        try:
            manifest = json.loads((session_dir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Invalid committed session for {args.book} {trade_date}") from exc
        if not isinstance(manifest, dict) or "book_kind" not in manifest:
            raise RuntimeError(f"Invalid committed session for {args.book} {trade_date}")
        book_kind = str(manifest["book_kind"])
        if (
            manifest.get("status") != "COMPLETE"
            or manifest.get("trade_date") != trade_date
            or manifest.get("runtime_config_id") != args.profile
        ):
            raise RuntimeError(f"Invalid committed session for {args.book} {trade_date}")
        if session_artifact_issues(session_dir, manifest, require_forward_context=book_kind == "FORWARD"):
            raise RuntimeError(f"Committed session evidence failed integrity checks for {args.book} {trade_date}")
    elif release_path is not None or approval_path is not None:
        if not (release_path and approval_path and release_path.is_file() and approval_path.is_file()):
            raise RuntimeError(
                "Portfolio Release execution requires both existing --portfolio-release and --portfolio-approval files"
            )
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
        session_dir = run_session(trade_date=trade_date, history_start=effective_history_start)

    reports_dir = state_root / "daily_reports"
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

    alloc_weights = {item.strategy_id: float(item.allocation) for item in runtime.allocations if item.enabled}
    stock_shadow_pnl = _compute_stock_shadow_pnl(
        session_dir, app.paths.data_root, trade_date, project_root_dir=project, profile_id=args.profile,
        shadow_output_path=reports_dir / f"shadow_daily_pnl_{trade_date}.parquet",
    )
    report_md = render_daily_report_markdown(
        trade_date=trade_date,
        profile_id=args.profile,
        book_id=args.book,
        book_kind=book_kind,
        session_dir=session_dir,
        refresh_status=refresh_status,
        data_root=app.paths.data_root,
        etf_targets=etf_targets,
        etf_status=etf_status,
        etf_dir=etf_out_dir,
        monthly_rebalance_due=monthly_due,
        runtime_context_path=rt_ctx_path,
        allocation_weights=alloc_weights,
        shadow_pnl=stock_shadow_pnl,
    )
    dev_summary = _compute_paper_deviation_summary(session_dir, session_dir.parent.parent)
    if not dev_summary.empty:
        atomic_write_csv(dev_summary, reports_dir / f"paper_deviation_summary_{trade_date}.csv", encoding="utf-8-sig")
        report_md = report_md + _render_paper_deviation_section(dev_summary)
    atomic_write_text(reports_dir / f"daily_report_{trade_date}.md", report_md)
    if etf_out_dir is not None:
        atomic_copy_file(etf_out_dir / "etf_targets.parquet", reports_dir / f"etf_targets_{trade_date}.parquet")
        atomic_copy_file(etf_out_dir / ETF_PNL_FILE, reports_dir / f"etf_shadow_pnl_{trade_date}.parquet")

    # Export Excel-friendly UTF-8-BOM CSV copies enriched with Chinese stock names & contributing strategies
    name_map = _load_stock_name_map(app.paths.data_root)
    stock_to_strats, _ = _strategy_stock_map(session_dir)
    export_specs = [
        ("portfolio_targets.parquet", "holdings", "feasible_weight"),
        ("netted_orders.parquet", "netted_orders", "order_notional"),
    ]
    if (session_dir / "small_cap_targets.parquet").is_file():
        export_specs.append(("small_cap_targets.parquet", "small_cap_targets", "target_notional_cny"))
    if (session_dir / "small_cap_orders.parquet").is_file():
        export_specs.append(("small_cap_orders.parquet", "small_cap_orders", "notional_cny"))
    for src_name, dst_prefix, sort_col in export_specs:
        df_exp = pd.read_parquet(session_dir / src_name)
        if "stock_code" in df_exp.columns:
            df_exp.insert(
                df_exp.columns.get_loc("stock_code") + 1,
                "stock_name",
                df_exp["stock_code"].astype(str).map(lambda c: name_map.get(c, "")),
            )
            df_exp["contributing_strategies"] = df_exp["stock_code"].astype(str).map(
                lambda c: ";".join(stock_to_strats.get(c, []))
            )
        if sort_col in df_exp.columns:
            df_exp = df_exp.assign(_sort=df_exp[sort_col].abs()).sort_values("_sort", ascending=False).drop(
                columns=["_sort"]
            )
        atomic_write_csv(df_exp, reports_dir / f"{dst_prefix}_{trade_date}.csv", encoding="utf-8-sig")

    print(report_md)
    _write_step_summary(report_md)

    manifest_path = session_dir / "manifest.json"
    if not manifest_path.is_file() or read_json_dict(manifest_path, default={}).get("status") != "COMPLETE":
        return 3
    # ETF defense is observational for rehearsal CI: WARN must not fail a COMPLETE paper session.
    # Surface the warning in the step summary; keep exit 0 so scheduled catch-up stays green.
    if etf_status.startswith(("WARN", "DEGRADED")):
        _write_step_summary(
            f"ETF defense channel degraded (`{etf_status}`); paper session `{trade_date}` remains COMPLETE."
        )
        print(f"::warning::ETF status {etf_status}; paper session COMPLETE — exiting 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
