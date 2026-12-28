from __future__ import annotations

import logging

from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, get_args, get_origin, get_type_hints

from short_alpha_admission.infrastructure.paths import canonical_output_root


@dataclass(frozen=True)
class PathsConfig:
    project_root: Path
    data_root: Path
    state_root: Path


@dataclass(frozen=True)
class RetryConfig:
    max_attempts: int = 3
    delay_seconds: int = 300
    refresh_timeout_seconds: int = 900
    portfolio_timeout_seconds: int = 21_600


@dataclass(frozen=True)
class AdmissionCommandConfig:
    profile: str = "paper_roster_v1"
    all_scenarios: bool = False


@dataclass(frozen=True)
class DailyConfig:
    action: str = "run"
    portfolio_profile: str = "unified_portfolio_v1"
    portfolio_book: str = "unified_portfolio_v1"
    activation_policy: str = "forward_holdout_v1"
    catch_up: bool = True
    generate_review: bool = True
    generate_index: bool = True


@dataclass(frozen=True)
class RefreshConfig:
    action: str = "sync"
    resume: bool = True
    publish: bool = True
    verify: bool = True
    skip_if_current: bool = True
    refresh_slow_sources_if_stale: bool = True
    backfill_start: str | None = None
    sleep_seconds: float = 0.13
    max_stocks: int | None = None
    min_free_gib: float = 2.0


@dataclass(frozen=True)
class PaperCommandConfig:
    action: str = "run_due"
    book_kind: str = "FORWARD"
    history_days: int = 800
    paper_slippage_bps: float = 5.0
    generate_html: bool = False
    min_active_fill_ratio: float = 0.30
    max_active_lot_too_small_ratio: float = 0.05
    max_daily_zero_signal_streak: int = 0


@dataclass(frozen=True)
class ReviewCommandConfig:
    action: str = "daily"
    baseline_name: str = "current"
    open_browser: bool = False
    verify_hashes: bool = True
    overwrite_generated: bool = True
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass(frozen=True)
class AlertConfig:
    enabled: bool = True
    recover_on_success: bool = True


@dataclass(frozen=True)
class AppConfig:
    schema_version: str
    paths: PathsConfig
    admission: AdmissionCommandConfig = field(default_factory=AdmissionCommandConfig)
    daily: DailyConfig = field(default_factory=DailyConfig)
    refresh: RefreshConfig = field(default_factory=RefreshConfig)
    paper: PaperCommandConfig = field(default_factory=PaperCommandConfig)
    review: ReviewCommandConfig = field(default_factory=ReviewCommandConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)


def default_app_config(project_root: Path | None = None) -> AppConfig:
    project = Path(
        project_root or os.environ.get("SAA_PROJECT_ROOT") or Path.cwd()
    ).expanduser().resolve()
    data = Path(os.environ.get("SAA_DATA_ROOT", project / "data")).expanduser().resolve()
    output = canonical_output_root(project)
    return AppConfig(
        schema_version="app_config/2.0",
        paths=PathsConfig(project, data, output.parent),
    )


def _parse_scalar(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _coerce(value: Any, expected: Any, path: str) -> Any:
    origin = get_origin(expected)
    args = get_args(expected)
    if origin is not None and type(None) in args:
        if value is None:
            return None
        expected = next(item for item in args if item is not type(None))
    if expected is Path:
        return Path(value).expanduser().resolve()
    if expected is bool:
        if not isinstance(value, bool):
            raise ValueError(f"{path} must be true or false")
        return value
    if expected is int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{path} must be an integer")
        return value
    if expected is float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{path} must be a number")
        return float(value)
    if expected is str and not isinstance(value, str):
        raise ValueError(f"{path} must be a string")
    return value


def apply_overrides(config: AppConfig, expressions: list[str]) -> tuple[AppConfig, dict[str, str]]:
    """Apply strict dot-path overrides to frozen nested dataclasses."""
    result = config
    sources: dict[str, str] = {}
    for expression in expressions:
        key, separator, raw_value = expression.partition("=")
        if not separator or not key or "." not in key:
            raise ValueError(f"override must be section.field=value: {expression}")
        section_name, field_name = key.split(".", 1)
        if section_name == "paths":
            raise ValueError("paths must be configured via environment variables")
        if "." in field_name or not hasattr(result, section_name):
            raise ValueError(f"unknown config field: {key}")
        section = getattr(result, section_name)
        hints = get_type_hints(type(section))
        if field_name not in hints:
            raise ValueError(f"unknown config field: {key}")
        value = _coerce(_parse_scalar(raw_value), hints[field_name], key)
        result = replace(result, **{section_name: replace(section, **{field_name: value})})
        sources[key] = "CLI_SET"
    validate_app_config(result)
    return result, sources


def validate_app_config(config: AppConfig) -> None:
    if config.daily.action != "run":
        raise ValueError(f"unsupported daily.action: {config.daily.action}")
    if config.refresh.action not in {
        "sync", "verify", "publish", "rebuild_gdhs", "rebuild_fundamentals",
    }:
        raise ValueError(f"unsupported refresh.action: {config.refresh.action}")
    if config.paper.action not in {"run_due", "init", "replay", "check", "cutover"}:
        raise ValueError(f"unsupported paper.action: {config.paper.action}")
    if config.review.action not in {
        "daily", "packet", "baseline_compare", "baseline_register",
    }:
        raise ValueError(f"unsupported review.action: {config.review.action}")
    if config.retry.max_attempts < 1:
        raise ValueError("retry.max_attempts must be positive")
    if config.retry.delay_seconds < 0:
        raise ValueError("retry.delay_seconds must be non-negative")
    if config.retry.refresh_timeout_seconds <= 0 or config.retry.portfolio_timeout_seconds <= 0:
        raise ValueError("retry timeouts must be positive")
    if config.refresh.min_free_gib < 0:
        raise ValueError("refresh.min_free_gib must be non-negative")
    if not math.isfinite(config.refresh.sleep_seconds) or config.refresh.sleep_seconds < 0:
        raise ValueError("refresh.sleep_seconds must be finite and non-negative")
    if config.refresh.max_stocks is not None and config.refresh.max_stocks < 1:
        raise ValueError("refresh.max_stocks must be positive")
    if config.refresh.backfill_start is not None:
        date.fromisoformat(str(config.refresh.backfill_start))
    if not math.isfinite(config.paper.paper_slippage_bps) or config.paper.paper_slippage_bps < 0:
        raise ValueError("paper.paper_slippage_bps must be finite and non-negative")
    if not math.isfinite(config.paper.min_active_fill_ratio) or not 0.0 <= config.paper.min_active_fill_ratio <= 1.0:
        raise ValueError("paper.min_active_fill_ratio must be in [0, 1]")
    if (
        not math.isfinite(config.paper.max_active_lot_too_small_ratio)
        or not 0.0 <= config.paper.max_active_lot_too_small_ratio <= 1.0
    ):
        raise ValueError("paper.max_active_lot_too_small_ratio must be in [0, 1]")
    if config.paper.history_days < 1:
        raise ValueError("paper.history_days must be positive")
    if str(config.paper.book_kind).upper() not in {"FORWARD", "REHEARSAL"}:
        raise ValueError(f"unsupported paper.book_kind: {config.paper.book_kind}")
    if config.paper.max_daily_zero_signal_streak < 0:
        raise ValueError("paper.max_daily_zero_signal_streak must be non-negative")
    if not 1 <= config.review.port <= 65535:
        raise ValueError("review.port must be in [1, 65535]")
    for field_name in ("portfolio_profile", "portfolio_book", "activation_policy"):
        if not str(getattr(config.daily, field_name)).strip():
            raise ValueError(f"daily.{field_name} must not be empty")


def app_config_payload(config: AppConfig) -> dict[str, Any]:
    payload = asdict(config)
    payload["paths"] = {key: str(value) for key, value in payload["paths"].items()}
    return payload


def app_config_sha256(config: AppConfig) -> str:
    return hashlib.sha256(json.dumps(
        app_config_payload(config), ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()


def resolve_trade_calendar_path(data_root: Path | None = None) -> Path | None:
    """Resolve qdata trading_calendar first, falling back to legacy tushare/trade_cal/all.parquet."""
    roots: list[Path] = []
    for env_key in ("QDATA_ROOT", "QDATA_MARKET_DATA_DIR"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            roots.append(Path(env_val).expanduser())
    if data_root is not None:
        roots.append(Path(data_root))
    from short_alpha_admission.qdata_snapshot import publication

    for root in roots:
        manifest = publication(root)
        if manifest is not None:
            return manifest
        for rel in (
            Path("market_data") / "meta" / "trading_calendar.parquet",
            Path("market_data") / "meta" / "trading_calendar",
            Path("meta") / "trading_calendar.parquet",
            Path("meta") / "trading_calendar",
            Path("trading_calendar.parquet"),
        ):
            cand = root / rel
            if cand.is_file():
                return cand
            if cand.is_dir() and any(cand.glob("*.parquet")):
                return cand
    if data_root is not None:
        legacy = Path(data_root) / "tushare" / "trade_cal" / "all.parquet"
        if legacy.is_file():
            return legacy
    return None


def _read_trade_calendar_frame(calendar: Path):
    import pandas as pd

    if calendar.suffix == ".json":
        from short_alpha_admission.qdata_snapshot import open_snapshot, query_frame

        frame = query_frame(open_snapshot(calendar), "trading_calendar")
        if frame.empty:
            raise ValueError(f"Missing trading_calendar in {calendar}")
    elif calendar.is_dir():
        files = sorted(calendar.glob("*.parquet"))
        if not files:
            raise FileNotFoundError(f"no parquet files under trade calendar directory {calendar}")
        frame = pd.concat([pd.read_parquet(p) for p in files], ignore_index=True)
    else:
        frame = pd.read_parquet(calendar)
    if "trade_date" not in frame.columns and "date" in frame.columns:
        frame = frame.rename(columns={"date": "trade_date"})
    if "is_open" not in frame.columns and "is_trading_day" in frame.columns:
        frame["is_open"] = frame["is_trading_day"].astype("boolean").fillna(False).astype(int)
    if "trade_date" in frame.columns:
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        frame = frame.dropna(subset=["trade_date"]).drop_duplicates(subset=["trade_date"], keep="last")
        frame = frame.sort_values("trade_date").reset_index(drop=True)
    return frame


def _parse_iso_date_strict(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date()


def resolved_trade_date(requested: str | None, data_root: Path | None = None, *, strict: bool = False) -> str:
    if requested:
        return _parse_iso_date_strict(requested).isoformat()
    if data_root is not None:
        calendar = resolve_trade_calendar_path(Path(data_root))
        if calendar is not None and calendar.exists():
            try:
                import pandas as pd

                frame = _read_trade_calendar_frame(calendar)
                dates = pd.to_datetime(frame.loc[pd.to_numeric(frame["is_open"], errors="coerce").eq(1), "trade_date"], errors="coerce")
                shanghai_today = datetime.now(SHANGHAI_TZ).date()
                eligible = dates[dates.dt.date <= shanghai_today]
                if not eligible.empty:
                    return eligible.max().date().isoformat()
            except Exception as exc:
                raise RuntimeError(f"failed to read trade calendar {calendar}: {exc}") from exc
    if strict:
        raise FileNotFoundError("trade_cal/all.parquet missing; refusing wall-clock date fallback")
    shanghai_today = datetime.now(SHANGHAI_TZ).date()
    logging.getLogger(__name__).warning("trade_cal missing or unreadable under %s; falling back to Asia/Shanghai today", data_root)
    return shanghai_today.isoformat()


__all__ = [
    "AdmissionCommandConfig", "AlertConfig", "AppConfig", "DailyConfig", "PaperCommandConfig",
    "PathsConfig", "RefreshConfig", "RetryConfig", "ReviewCommandConfig",
    "app_config_payload", "app_config_sha256", "apply_overrides", "default_app_config",
    "resolved_trade_date", "validate_app_config",
]
