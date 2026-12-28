from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from short_alpha_admission.config.card_loader import StrategyCard


@dataclass
class SourceSnapshot:
    logical_name: str
    paths: tuple[str, ...]
    file_count: int
    byte_count: int
    date_min: str | None
    date_max: str | None
    fingerprint: str
    status: str
    issues: tuple[str, ...]
    known_at_policy: str | None
    unit_contract: str | None
    actual_fetch_ts: str | None = None


FRESHNESS_RULES = {
    "stock_daily": {"required_gap_calendar_days": 5, "block_if_older_than": 10},
    "stk_limit": {"required_gap_calendar_days": 5, "block_if_older_than": 10},
    "daily_basic": {"required_gap_calendar_days": 5, "block_if_older_than": 10},
    "moneyflow": {"required_gap_calendar_days": 5, "block_if_older_than": 10},
    "benchmark_csi1000": {"required_gap_calendar_days": 3, "block_if_older_than": 7},
    "option_pcr": {"required_gap_calendar_days": 5, "block_if_older_than": 10},
    "st_flags_pit": {"required_gap_calendar_days": 14, "block_if_older_than": 45},
    "universe_csi1000_pit": {"required_gap_calendar_days": 120, "block_if_older_than": 190},
    "universe_csi500_pit": {"required_gap_calendar_days": 120, "block_if_older_than": 190},
    # LHB is event driven.  A quiet market or a delayed event feed is useful
    # operational information, but cannot by itself block unrelated sleeves.
    "lhb_detail_summary": {
        "required_gap_calendar_days": 5,
        "block_if_older_than": 10,
        "empty_status": "WARN",
        "stale_status": "WARN",
    },
    "repurchase": {
        "required_gap_calendar_days": 5,
        "block_if_older_than": 10,
        "empty_status": "WARN",
        "stale_status": "WARN",
    },
}


def check_freshness(
    provider,
    rules: dict[str, dict] | None = None,
    trade_date: str | None = None,
) -> pd.DataFrame:
    """Return per-logical-source PASS/WARN/BLOCK with last_available_date."""
    from short_alpha_admission.market_data.contracts import DataRequest

    active_rules: dict[str, Any] = rules if rules is not None else FRESHNESS_RULES
    ref_date = pd.Timestamp(trade_date) if trade_date else pd.Timestamp(datetime.now(SHANGHAI_TZ).date())
    rows: list[dict[str, Any]] = []

    for source_name, rule in active_rules.items():
        required_gap = int(rule.get("required_gap_calendar_days", 5))
        block_older = int(rule.get("block_if_older_than", 10))
        try:
            data = provider.read(source_name, DataRequest.build())
        except ModuleNotFoundError:
            raise
        except Exception:
            rows.append({
                "logical_source": source_name, "status": "BLOCK",
                "last_available_date": None, "days_gap": None,
                "reason": "source_unreadable",
            })
            continue

        if data.empty:
            empty_status = str(rule.get("empty_status", "BLOCK"))
            rows.append({
                "logical_source": source_name, "status": empty_status,
                "last_available_date": None, "days_gap": None,
                "reason": "source_empty" if empty_status == "BLOCK" else "source_empty_event_or_sparse",
            })
            continue

        date_col = None
        for col in ("trade_date", "date", "上榜日"):
            if col in data.columns:
                date_col = col
                break
        if date_col is None:
            rows.append({
                "logical_source": source_name, "status": "WARN",
                "last_available_date": None, "days_gap": None,
                "reason": "no_date_column",
            })
            continue

        last_date = data[date_col].max()
        last_dt = pd.to_datetime(last_date)
        days_gap = (ref_date - last_dt).days

        if days_gap > block_older:
            status = "BLOCK"
        elif days_gap > required_gap:
            status = "WARN"
        else:
            status = "PASS"

        if status == "BLOCK" and rule.get("stale_status"):
            status = str(rule["stale_status"])

        rows.append({
            "logical_source": source_name,
            "status": status,
            "last_available_date": str(last_dt.date()) if pd.notna(last_dt) else None,
            "days_gap": int(days_gap),
            "reason": status,
        })

    return pd.DataFrame(rows)


def map_freshness_to_hard_blocks(freshness: pd.DataFrame) -> list[str]:
    """Map data freshness failures to activation hard_blocks."""
    blocks: list[str] = []
    if freshness.empty:
        return blocks
    blocked = freshness[freshness.status.eq("BLOCK")]
    if not blocked.empty:
        for _, row in blocked.iterrows():
            blocks.append(f"data_source_stale:{row['logical_source']}")
    return blocks


def _file_fingerprint(paths: list[Path]) -> tuple[int, str]:
    digest = hashlib.sha256()
    total = 0
    for path in paths:
        stat = path.stat()
        total += stat.st_size
        digest.update(str(path).encode())
        digest.update(str(stat.st_size).encode())
        digest.update(str(stat.st_mtime_ns).encode())
    return total, digest.hexdigest()


def _date_range(paths: list[Path]) -> tuple[str | None, str | None]:
    values: list[pd.Timestamp] = []
    for path in paths:
        try:
            parquet = pq.ParquetFile(path)
            names = parquet.schema.names
            date_col = next((col for col in (
                "trade_date", "snapshot_date", "date", "上榜日", "pub_date",
            ) if col in names), None)
            if date_col is None:
                continue
            index = names.index(date_col)
            for group_index in range(parquet.metadata.num_row_groups):
                stats = parquet.metadata.row_group(group_index).column(index).statistics
                if stats is not None and stats.has_min_max:
                    values.extend(pd.to_datetime([stats.min, stats.max], errors="coerce").dropna().tolist())
        except (OSError, ValueError, TypeError, pa.ArrowException):
            continue
    if not values:
        return None, None
    parsed_dates = pd.to_datetime(values)
    return str(parsed_dates.min().date()), str(parsed_dates.max().date())


def _paths_for_source(root: Path, logical_name: str, provider: object = None) -> list[Path]:
    resolver = getattr(provider, "source_files", None)
    if callable(resolver):
        return [Path(path) for path in resolver(logical_name)]
    # Core supports a provider-neutral convention for small custom sources.
    # Vendor layouts belong to the data-source extension and are intentionally
    # not guessed here.
    data = root / "data"
    mapping = [data / logical_name, data / f"{logical_name}.parquet"]
    matches: list[Path] = []
    for candidate in mapping:
        if candidate.is_file():
            matches.append(candidate)
        elif candidate.is_dir():
            matches.extend(sorted(candidate.rglob("*.parquet")))
    return matches


def _missing_required_columns(
    paths: list[Path], logical_name: str, provider: object = None,
) -> list[str]:
    contract = getattr(provider, "source_required_columns", None)
    expected = set(contract(logical_name)) if callable(contract) else set()
    if not expected or not paths:
        return []
    try:
        columns = set(pq.ParquetFile(paths[0]).schema.names)
    except (OSError, ValueError, TypeError, pa.ArrowException):
        return [f"schema_unreadable:{paths[0].name}"]
    if logical_name == "daily_basic.turnover_rate_f" and ("turnover_rate_f" in columns or "turnover_rate" in columns):
        expected = expected - {"turnover_rate_f"}
    if logical_name == "lhb_detail_summary" and {"trade_date", "stock_code"}.issubset(columns):
        expected = expected - {"上榜日", "代码"}
    return [f"missing_column:{column}" for column in sorted(expected - columns)]


def _source_coverage_issues(
    logical_name: str,
    start: str,
    end: str | None,
    spec: dict[str, object],
    provider: object = None,
) -> list[str]:
    """Ask a provider to validate source coverage that file presence cannot prove.

    Partitioned PIT sources may contain thousands of valid files while still
    missing one security required by the requested universe.  The catalog is
    provider-neutral, so the concrete coverage rule remains with the provider.
    Any coverage-check error is blocking: preflight must not become READY when
    it could not establish that the runtime inputs are complete.
    """
    validator = getattr(provider, "source_coverage_issues", None)
    if not callable(validator):
        return []
    try:
        return [str(issue) for issue in validator(logical_name, start, end, spec)]
    except ModuleNotFoundError:
        raise
    except Exception as exc:
        return [f"coverage_check_failed:{type(exc).__name__}:{exc}"]



def _pit_timestamp_check(name: str, known_at: str | None, provider: object) -> tuple[list[str], str | None]:
    """Check if the provider records an explicit source publication timestamp.

    For sources with assumed publish times (e.g. ``lhb_detail_summary``),
    A local process read/fetch timestamp is not publication evidence: reading
    an old file now cannot prove it existed at the decision time.

    Returns a tuple of (issues, actual_fetch_ts) where actual_fetch_ts is
    an ISO-8601 string or None.
    """
    if provider is None:
        return [], None
    if not hasattr(provider, "published_at"):
        return ["pit_publish_timestamp_unavailable"], None
    try:
        ts = provider.published_at(name)
    except ModuleNotFoundError:
        raise
    except Exception:
        return ["pit_publish_timestamp_unavailable"], None
    if ts is None:
        return ["pit_publish_timestamp_unavailable"], None
    from datetime import timezone
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    iso_ts = dt.isoformat(timespec="seconds")
    age_hours = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
    issues: list[str] = []
    if age_hours > 24 * 7:
        issues.append(f"pit_fetch_stale:{age_hours:.0f}h")
    if known_at and "assumed" in str(known_at).lower():
        issues.append("source_publish_time_assumed")
    return issues, iso_ts


def verify_publish_time_assumption(
    snapshot: SourceSnapshot,
    market_close_hour: int = 15,
    market_close_tz: str = "Asia/Shanghai",
) -> dict[str, object]:
    """Verify whether a source's known_at assumption is supported by fetch timestamps.

    For sources like ``lhb_detail_summary`` with an assumed ``T_after_close``
    publish time, this checks if the actual fetch timestamp recorded by the
    provider falls within a reasonable window after market close.

    Parameters
    ----------
    snapshot : SourceSnapshot
        A single source snapshot, typically with ``actual_fetch_ts`` set.
    market_close_hour : int, default 15
        Market close hour in local time (CST).
    market_close_tz : str, default "Asia/Shanghai"

    Returns
    -------
    dict with keys:
        verified (bool): True if fetch timestamp confirms publish-after-close.
        actual_fetch_ts (str | None): The recorded fetch timestamp.
        market_close_ts (str): Yesterday's market close timestamp for comparison.
        hours_after_close (float | None): Hours between fetch and market close.
        status (str): one of "verified", "assumed_unverified", "no_fetch_data".
        detail (str): Human-readable explanation.
    """

    result: dict[str, object] = {
        "verified": False,
        "actual_fetch_ts": snapshot.actual_fetch_ts,
        "market_close_ts": None,
        "hours_after_close": None,
        "status": "no_fetch_data",
        "detail": "No fetch timestamp recorded for this source.",
    }

    if not snapshot.actual_fetch_ts:
        return result

    try:
        fetch_dt = datetime.fromisoformat(snapshot.actual_fetch_ts)
    except (ValueError, TypeError):
        result["detail"] = "Fetch timestamp is not valid ISO-8601."
        return result

    tz = ZoneInfo(market_close_tz)
    fetch_local = fetch_dt.astimezone(tz)

    # Anchor market close to snapshot.date_max when available; fall back to fetch date otherwise.
    anchor_date = fetch_local.date()
    if snapshot.date_max:
        try:
            raw_max = str(snapshot.date_max).strip()
            anchor_date = datetime.fromisoformat(raw_max.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    close_dt = datetime(
        anchor_date.year, anchor_date.month, anchor_date.day, market_close_hour, 0, 0, tzinfo=tz,
    )
    result["market_close_ts"] = close_dt.isoformat()

    hours_diff = (fetch_local - close_dt).total_seconds() / 3600.0
    result["hours_after_close"] = round(hours_diff, 2)

    if hours_diff >= 0 and hours_diff <= 4:
        # Fetched between close and ~7pm CST — assumed verified
        result["verified"] = True
        result["status"] = "verified"
        result["detail"] = (
            f"Fetch occurred {hours_diff:.1f}h after market close "
            f"({market_close_hour}:00 CST) -> publish_time_assumption confirmed."
        )
    elif hours_diff < 0:
        result["status"] = "assumed_unverified"
        result["detail"] = (
            f"Fetch occurred {-hours_diff:.1f}h BEFORE market close -> "
            f"publish_time_assumption may be invalid or pre-market snapshot."
        )
    else:
        result["status"] = "assumed_unverified"
        result["detail"] = (
            f"Fetch occurred {hours_diff:.1f}h after close -> "
            f"outside typical window (0-4h), may be stale or delayed data."
        )

    return result


def verify_all_publish_time_assumptions(
    snapshots: list[SourceSnapshot],
) -> dict[str, dict[str, object]]:
    """Run ``verify_publish_time_assumption`` for all snapshots that have an
    ``actual_fetch_ts`` recorded.

    Returns a dict mapping logical source name to verification result.
    """
    results = {}
    for snap in snapshots:
        if snap.actual_fetch_ts:
            results[snap.logical_name] = verify_publish_time_assumption(snap)
    return results


def snapshot_sources(root: Path, cards: Iterable[StrategyCard], start: str, end: str | None, provider: object = None) -> list[SourceSnapshot]:
    source_specs: dict[str, dict[str, object]] = {}
    for card in cards:
        for spec in card.data_sources:
            name = str(spec.get("logical_name", ""))
            if name:
                source_specs[name] = spec
    snapshots: list[SourceSnapshot] = []
    for name, spec in sorted(source_specs.items()):
        paths = _paths_for_source(root, name, provider)
        size, fingerprint = _file_fingerprint(paths) if paths else (0, "missing")
        date_min, date_max = _date_range(paths) if paths else (None, None)
        issues: list[str] = []
        status = "PASS"
        schema_issues = _missing_required_columns(paths, name, provider)
        if schema_issues:
            status, issues = "BLOCK", schema_issues
        if not paths:
            if name == "index_rebalance_announcements_pit":
                status, issues = "WARN", ["sparse_event_source_no_file"]
            else:
                status, issues = "BLOCK", ["source_missing"]
        coverage_issues = _source_coverage_issues(name, start, end, spec, provider)
        if coverage_issues:
            status = "BLOCK"
            issues.extend(coverage_issues)
        elif status == "PASS" and date_max and end and date_max < start:
            # Slow-moving PIT maps and sparse event feeds are intentionally
            # carried forward/empty on quiet dates; they are not stale daily
            # bars and must not be treated as missing current-day rows.
            carry_forward = set(getattr(provider, "carry_forward_sources", ()))
            status = "WARN" if name in carry_forward else "BLOCK"
            issues = ["source_ends_before_run"]
        elif status == "PASS" and end and date_min and date_min > end:
            status, issues = "BLOCK", ["source_starts_after_run"]
        elif status == "PASS" and date_min and date_min > start:
            status, issues = "WARN", ["source_starts_after_run_start"]
        elif status == "PASS" and end and date_max and date_max < end:
            status, issues = "WARN", ["source_ends_before_run_end"]
        known_at = spec.get("known_at")
        if "assumed" in str(known_at) or name in {"lhb_detail_summary", "option_pcr"}:
            status = "WARN" if status == "PASS" else status
            issues.append("source_publish_time_assumed")
        known_at_str = str(known_at) if known_at is not None else None
        pit_issues, actual_fetch_ts = _pit_timestamp_check(name, known_at_str, provider) if provider is not None else ([], None)
        for pi in pit_issues:
            if pi not in issues:
                issues.append(pi)
        # After-close sources are not admissible on a date-only assumption.
        # Keep rehearsal utilities usable, but admission snapshots fail closed
        # whenever the provider cannot prove a source publication timestamp.
        requires_publish_proof = (
            provider is not None
            and ("after_close" in str(known_at).lower() or name in {"lhb_detail_summary", "option_pcr"})
        )
        if requires_publish_proof and actual_fetch_ts is None and status != "BLOCK":
            # LHB is an event-driven research sleeve.  On a quiet day, an
            # unavailable publication receipt must remain visible but cannot
            # invalidate the entire multi-strategy candidate release.  The
            # local quarterly/PIT caches (financial indicators and historical
            # ST flags) have the same explicit source-time limitation: their
            # card must carry the assumption, and the release must retain a
            # WARN rather than pretending the timestamp was proven.
            assumption_only = {
                "lhb_detail_summary",
                "repurchase",
                "fina_indicator",
                "fina.indicator",
                "financial_balance",
                "pit.financial_balance",
                "financial_income",
                "pit.financial_income",
                "st_flags_pit",
                "stock_basic",
                "universe_csi1000_pit",
                "universe.csi1000_pit",
                "universe_csi500_pit",
                "universe.csi500_pit",
                "universe_csi300_pit",
                "universe.csi300_pit",
                "etf_daily",
                "index_rebalance_announcements_pit",
            }
            status = "WARN" if name in assumption_only else "BLOCK"
            if "pit_publish_timestamp_unavailable" not in issues:
                issues.append("pit_publish_timestamp_unavailable")
        unit = spec.get("unit") or ("moneyflow_source_units_pending_audit" if name == "moneyflow" else None)
        snapshots.append(SourceSnapshot(
            logical_name=name, paths=tuple(str(p) for p in paths), file_count=len(paths),
            byte_count=size, date_min=date_min, date_max=date_max, fingerprint=fingerprint,
            status=status, issues=tuple(sorted(set(issues))), known_at_policy=str(known_at) if known_at else None,
            unit_contract=str(unit) if unit else None,
            actual_fetch_ts=actual_fetch_ts,
        ))
    return snapshots


def snapshot_json(snapshots: Iterable[SourceSnapshot]) -> dict[str, object]:
    rows = [asdict(item) for item in snapshots]
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, default=str, allow_nan=False).encode()).hexdigest()
    return {"schema_version": "data_snapshot/1.0", "snapshot_sha256": digest, "sources": rows}
