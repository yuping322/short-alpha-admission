from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .accounting import daily_pnl
from .allocation import resolve_base_allocations
from .artifacts import write_json
from .cards import load_card
from .config import load_config
from .execution import ExecutionConfig, apply_execution
from .market_data import DataRequest, local_provider_from_config
from .market_data.contracts import canonical_dataset_id
from .registry import resolve_registry
from .paths import data_release_root
from .paper_book import release_manifest, require_book, file_sha256
from .paper_evidence import evidence_class_for_timestamp
from .artifacts import source_tree_hash
from .schema import validate_signals
from .paper_report import generate_paper_session_report, generate_paper_book_report


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): _hash(path)
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.name != "manifest.json"
    }


def _release_read_set_mismatches(project_root: Path, profile_sha256: str, date: str, provider, release: dict | None) -> list[str]:
    """Verify that the shared cache still matches the immutable release lock."""
    if not release or release.get("schema_version") != "data_release/1.2":
        return ["release_read_set_missing_or_legacy"]
    name = str(release.get("read_set_file", "read_set_manifest.json"))
    path = data_release_root(project_root) / f"trade_date={date}" / f"profile={profile_sha256}" / name
    if not path.exists():
        return ["release_read_set_file_missing"]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ["release_read_set_file_invalid"]
    expected = payload.get("source_files", [])
    if not isinstance(expected, list):
        return ["release_read_set_invalid"]
    serialized = json.dumps(expected, ensure_ascii=False, sort_keys=True)
    expected_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    if payload.get("read_set_sha256") != expected_hash or release.get("read_set_sha256") != expected_hash:
        return ["release_read_set_hash_mismatch"]
    mismatches: list[str] = []
    provider_root = Path(getattr(provider, "root", project_root))
    for item in expected:
        if not isinstance(item, dict) or not item.get("path") or not item.get("sha256"):
            mismatches.append("invalid_read_set_item")
            continue
        candidate = Path(str(item["path"]))
        file_path = candidate if candidate.is_absolute() else provider_root / candidate
        if not file_path.is_file():
            mismatches.append(f"missing:{item['path']}")
        elif _hash(file_path) != str(item["sha256"]):
            mismatches.append(f"hash_changed:{item['path']}")
    return mismatches


_STATIC_DATASETS = {"stock_basic", "universe_csi1000"}
_EVENT_DATASETS = {"lhb_detail_summary"}
_PIT_ASOF_DATASETS = {
    "fina_indicator": "pub_date",
    "universe_csi1000_pit": "snapshot_date",
}


def _prices(provider, signals: pd.DataFrame, start: str, end: str | None) -> pd.DataFrame:
    codes = signals["stock_code"].drop_duplicates().tolist()
    request = DataRequest.build(start=start, end=end, stock_codes=codes)
    prices = provider.read("stock_daily", request)
    limits = provider.read("stk_limit", request)
    if prices.empty or limits.empty:
        raise RuntimeError("paper session requires stock_daily and stk_limit")
    prices = prices.merge(limits[["stock_code", "trade_date", "up_limit", "down_limit"]],
                          on=["stock_code", "trade_date"], how="left", validate="one_to_one")
    # Entry eligibility is point-in-time.  A static name snapshot cannot
    # prove that a symbol was not ST on the execution date, so fail closed
    # instead of silently substituting it when PIT coverage is incomplete.
    try:
        st_pit = provider.read("st_flags_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
    except Exception as exc:
        raise RuntimeError("paper session requires point-in-time ST flags") from exc
    required_st_columns = {"stock_code", "trade_date", "is_st_pit"}
    if st_pit.empty or not required_st_columns.issubset(st_pit.columns):
        raise RuntimeError("paper session requires complete point-in-time ST flags")
    prices = prices.merge(
        st_pit[["stock_code", "trade_date", "is_st_pit"]],
        on=["stock_code", "trade_date"], how="left", validate="one_to_one",
    )
    if prices["is_st_pit"].isna().any():
        raise RuntimeError("paper session point-in-time ST flags have incomplete coverage")
    prices["is_st_static"] = prices["is_st_pit"].astype(bool)
    prices = prices.drop(columns=["is_st_pit"])
    prices["volume"] = prices["volume_shares"]
    return prices


def _apply_paper_fill_price(executions: pd.DataFrame, one_way_slippage_bps: float) -> pd.DataFrame:
    """Put simulated paper slippage into the execution price exactly once.

    Backtest execution keeps ``entry_price`` as the model/reference price.
    Paper execution records both prices, uses the slippage-adjusted price for
    accounting, and removes the old synthetic slippage charge so the same
    effect is not charged twice.
    """
    if executions.empty:
        return executions
    out = executions.copy()
    bps = float(one_way_slippage_bps)
    out["model_entry_price"] = pd.to_numeric(out["entry_price"], errors="coerce")
    side = out.get("side", pd.Series("long", index=out.index)).astype(str).str.lower()
    direction = side.eq("short").map({True: -1.0, False: 1.0})
    out["paper_fill_price"] = out["model_entry_price"] * (1.0 + direction * bps / 10000.0)
    old_weight = pd.to_numeric(out.get("filled_weight", 0.0), errors="coerce").fillna(0.0)
    out["entry_price"] = out["paper_fill_price"]
    if "filled_shares" in out:
        filled_shares = pd.to_numeric(out["filled_shares"], errors="coerce").fillna(0.0)
        requested_shares = pd.to_numeric(out.get("requested_shares", 0.0), errors="coerce").replace(0, np.nan)
        requested_notional = pd.to_numeric(out.get("requested_notional", 0.0), errors="coerce").replace(0, np.nan)
        out["filled_notional"] = filled_shares * out["paper_fill_price"]
        capital = pd.to_numeric(out.get("capital_base_cny", 0.0), errors="coerce").replace(0, np.nan)
        out["filled_weight"] = (out["filled_notional"] / capital).fillna(0.0)
        out["share_fill_ratio"] = (filled_shares / requested_shares).clip(lower=0.0, upper=1.0)
        model_filled_notional = filled_shares * out["model_entry_price"]
        out["fill_ratio"] = (model_filled_notional / requested_notional).clip(lower=0.0, upper=1.0)
        out["notional_fill_ratio"] = out["filled_notional"] / requested_notional
    # apply_execution stores a round-trip slippage column but charges each leg
    # separately.  Remove that synthetic leg before the price carries it.
    slip_leg = old_weight * bps / 10000.0
    if "entry_cost" in out:
        out["entry_cost"] = (pd.to_numeric(out["entry_cost"], errors="coerce").fillna(0.0) - slip_leg).clip(lower=0.0)
    if "exit_cost" in out:
        out["exit_cost"] = (pd.to_numeric(out["exit_cost"], errors="coerce").fillna(0.0) - slip_leg).clip(lower=0.0)
    return out


def _default_profile(project_root: Path) -> Path:
    # The paper and admission CLIs must share the same default universe.
    # Legacy profiles remain available only when passed explicitly.
    preferred = project_root / "config" / "paper_roster_v1.yaml"
    return preferred if preferred.exists() else project_root / "config" / "admission.yaml"


def _paper_context(project_root: Path, specs, weights_text: str | None, profile_path: Path | None = None):
    config_path = (profile_path or _default_profile(project_root)).resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"paper profile is required: {config_path}")
    if weights_text:
        raise ValueError("paper weights are frozen by the profile; create a new profile instead of --weights")
    config = load_config(config_path)
    states = {item.strategy_id: item.run_state for item in config.allocations}
    cards = [load_card(spec.card_path) for spec in specs]
    base = resolve_base_allocations(config, specs, cards)
    weights = {sid: allocation.base_weight for sid, allocation in base.items()}
    for spec, card in zip(specs, cards):
        if states.get(spec.strategy_id) == "ACTIVE" and weights[spec.strategy_id] <= 0:
            raise ValueError(f"paper weight must be positive for {spec.strategy_id}")
        if states.get(spec.strategy_id) == "ACTIVE" and card.max_portfolio_weight is not None and weights[spec.strategy_id] > card.max_portfolio_weight + 1e-9:
            raise ValueError(f"paper weight exceeds card max for {spec.strategy_id}")
    return config, weights, cards, config.primary.entry_model, states, config_path


def _next_trade_date(provider, date: pd.Timestamp) -> pd.Timestamp:
    """Return the next exchange-open date; never approximate it with BDay.

    A weekday is not necessarily an SSE trading day.  The daily runner must
    fail closed when its calendar is incomplete instead of creating an order
    that can never be reconciled across a holiday.
    """
    start = pd.Timestamp(date).normalize()
    calendar = provider.read(
        "trade_calendar",
        DataRequest.build(
            start=(start + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
            end=(start + pd.Timedelta(days=21)).strftime("%Y-%m-%d"),
        ),
    )
    required = {"trade_date", "is_open"}
    if calendar.empty or not required.issubset(calendar.columns):
        raise RuntimeError("paper T+1 scheduling requires a populated exchange trade calendar")
    dates = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.normalize()
    opens = dates.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1) & dates.gt(start)].dropna()
    if opens.empty:
        raise RuntimeError("paper T+1 scheduling cannot find a future exchange session in calendar horizon")
    return opens.min()


def _source_health(provider, cards, date: str, *, event_missing_status: str = "BLOCK") -> pd.DataFrame:
    """Check that every current-day source needed for a new signal is present.

    Event feeds may validly have no rows, but only after a date-scoped refresh
    receipt proves the source was queried for T.  A missing receipt is a stale
    feed, not a legitimate zero-signal outcome.  Callers publishing a shared
    release may downgrade that condition to WARN; the paper runner keeps the
    default BLOCK and therefore fails closed only for the affected sleeve.
    """
    as_of = pd.Timestamp(date)
    codes = provider.universe("csi1000", date)
    rows: list[dict[str, object]] = []

    def event_receipt(dataset_id: str) -> dict[str, object] | None:
        lookup = getattr(provider, "publication_receipt", None)
        if lookup is None:
            return None
        try:
            receipt = lookup(dataset_id, trade_date=date)
        except TypeError:  # Compatibility with read-only third-party providers.
            receipt = lookup(dataset_id)
        return receipt if isinstance(receipt, dict) else None

    for card in cards:
        for item in card.data_sources:
            logical = str(item.get("logical_name", ""))
            dataset_id = canonical_dataset_id(logical)
            if not dataset_id:
                continue
            if dataset_id in _PIT_ASOF_DATASETS:
                # Quarterly/PIT sources do not publish a row on every trading
                # day. Read a bounded history and validate pub_date <= T.
                request_start = (as_of - pd.Timedelta(days=550)).strftime("%Y-%m-%d")
            else:
                request_start = date
            request = DataRequest.build(
                start=request_start,
                end=date,
                stock_codes=codes if dataset_id in {
                    "stock_daily", "daily_basic", "moneyflow", "stk_limit",
                    "industry_pit", "fina_indicator",
                } else None,
            )
            try:
                frame = provider.read(dataset_id, request)
                is_event = dataset_id in _EVENT_DATASETS
                is_static = dataset_id in _STATIC_DATASETS
                is_pit_asof = dataset_id in _PIT_ASOF_DATASETS
                if is_static:
                    status, reason = "PASS", "static_or_snapshot_source"
                elif is_event:
                    # An event table can contain legacy/backfilled rows for T.
                    # Those rows do not prove that today's vendor query ran.
                    # Always require a date-addressable receipt before trusting
                    # either a non-empty result or a confirmed empty tombstone.
                    receipt = event_receipt(dataset_id)
                    receipt_date = str(receipt.get("trade_date", ""))[:10] if receipt else None
                    receipt_status = str(receipt.get("status", "")) if receipt else ""
                    if receipt_date != date or receipt_status not in {"PASS", "WARN"}:
                        status, reason = event_missing_status, "event_source_unconfirmed_or_stale"
                    elif frame.empty:
                        status, reason = "PASS", "event_source_checked_no_rows"
                    else:
                        max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                        status = "PASS" if pd.notna(max_date) and max_date >= as_of else event_missing_status
                        reason = "event_source_current_receipt_and_rows" if status == "PASS" else "event_source_receipt_but_rows_stale"
                elif is_pit_asof:
                    date_column = _PIT_ASOF_DATASETS[dataset_id]
                    if frame.empty or date_column not in frame.columns:
                        available = frame
                    else:
                        publish_dates = pd.to_datetime(frame[date_column], errors="coerce")
                        available = frame.loc[publish_dates.le(as_of)].copy()
                        if dataset_id == "universe_csi1000_pit" and not available.empty:
                            latest_snapshot = pd.to_datetime(
                                available[date_column], errors="coerce"
                            ).max()
                            available = available.loc[
                                pd.to_datetime(available[date_column], errors="coerce").eq(latest_snapshot)
                            ]
                    covered = available["stock_code"].nunique() if "stock_code" in available else 0
                    coverage = covered / len(codes) if codes else 0.0
                    if not len(available):
                        status, reason = "BLOCK", "no_pit_rows_as_of_trade_date"
                    elif coverage < 0.95:
                        status, reason = "BLOCK", f"pit_coverage_below_95pct:{coverage:.3f}"
                    else:
                        status, reason = "PASS", f"pit_asof_coverage:{coverage:.3f}"
                elif frame.empty:
                    status, reason = "BLOCK", "no_rows_for_trade_date"
                else:
                    max_date = pd.to_datetime(frame["trade_date"], errors="coerce").max()
                    status = "PASS" if pd.notna(max_date) and max_date >= as_of else "BLOCK"
                    reason = "current_trade_date_present" if status == "PASS" else "source_stale"
                rows.append({"strategy_id": card.strategy_id, "dataset_id": dataset_id,
                             "logical_name": logical, "trade_date": date, "status": status,
                             "reason": reason, "row_count": int(len(frame))})
            except Exception as exc:
                rows.append({"strategy_id": card.strategy_id, "dataset_id": dataset_id,
                             "logical_name": logical, "trade_date": date, "status": "BLOCK",
                             "reason": f"read_error:{type(exc).__name__}", "row_count": 0})
    return pd.DataFrame(rows)


def _pending_orders_for_date(book: Path, date: str) -> pd.DataFrame:
    """Read immutable orders created by earlier sessions for today's entry."""
    frames = []
    for session in sorted((book / "sessions").glob("trade_date=*")):
        path = session / "planned_orders.parquet"
        if not path.exists():
            continue
        orders = pd.read_parquet(path)
        if "planned_entry_date" not in orders:
            continue
        planned = pd.to_datetime(orders["planned_entry_date"], errors="coerce")
        matched = orders[planned.eq(pd.Timestamp(date))].copy()
        if not matched.empty:
            frames.append(matched)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _pending_state_from_session(session: Path, *, config_sha256: str | None = None) -> dict[str, object]:
    """Reconstruct the minimal mutable state from an immutable session."""
    manifest_path = session / "manifest.json"
    manifest: dict[str, object] = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            manifest = {}
    orders_path = session / "planned_orders.parquet"
    pending: list[dict[str, str]] = []
    if orders_path.exists():
        orders = pd.read_parquet(orders_path)
        for _, row in orders.iterrows():
            pending.append({
                "strategy_id": str(row.get("strategy_id", "")),
                "stock_code": str(row.get("stock_code", "")),
                "planned_entry_date": str(row.get("planned_entry_date", ""))[:10],
                "tranche_id": str(row.get("tranche_id", row.get("stock_code", ""))),
            })
    trade_date = str(manifest.get("trade_date") or session.name.removeprefix("trade_date="))[:10]
    return {
        "schema_version": "paper_state/1.2",
        "last_trade_date": trade_date,
        "last_session": str(session),
        "config_sha256": config_sha256 or manifest.get("config_sha256"),
        "pending_t_plus_1": pending,
    }


def _latest_committed_session(book: Path) -> Path | None:
    """Return the latest immutable session, never an interrupted directory."""
    sessions_root = book / "sessions"
    if not sessions_root.exists():
        return None
    committed: list[Path] = []
    for candidate in sessions_root.glob("trade_date=*"):
        manifest_path = candidate / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(manifest.get("trade_date", ""))[:10] == candidate.name.removeprefix("trade_date=")[:10]:
            committed.append(candidate)
    return max(committed, default=None, key=lambda path: path.name)


def _ensure_state_from_session(book: Path, session: Path, *, config_sha256: str | None = None) -> None:
    """Repair a state file left behind by an interrupted post-commit write."""
    state_path = book / "state.json"
    current: dict[str, object] = {}
    if state_path.exists():
        try:
            current = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            current = {}
    latest = _latest_committed_session(book) or session
    expected_hash = config_sha256 if latest == session else None
    if current.get("last_session") == str(latest) and (expected_hash is None or current.get("config_sha256") == expected_hash):
        return
    write_json(state_path, _pending_state_from_session(latest, config_sha256=expected_hash))


def _missing_open_sessions(provider, previous_date: str, current_date: str) -> list[str]:
    """Return exchange sessions skipped between two forward-paper dates."""
    previous = pd.Timestamp(previous_date).normalize()
    current = pd.Timestamp(current_date).normalize()
    if current <= previous:
        return []
    calendar = provider.read(
        "trade_calendar",
        DataRequest.build(start=previous.strftime("%Y-%m-%d"), end=current.strftime("%Y-%m-%d")),
    )
    if calendar.empty or not {"trade_date", "is_open"}.issubset(calendar.columns):
        raise RuntimeError("paper continuity requires an exchange trade calendar")
    dates = pd.to_datetime(calendar["trade_date"], errors="coerce").dt.normalize()
    opens = dates.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)]
    return [
        value.strftime("%Y-%m-%d")
        for value in sorted(opens.loc[opens.gt(previous) & opens.lt(current)].dropna().drop_duplicates())
    ]


def _paper_execution_config(
    config,
    *,
    cost: float,
    capital_base_cny: float,
    min_amount_cny: float,
    max_open_gap: float,
    participation_rate: float,
    entry_model: str,
    paper_slippage_bps: float,
) -> ExecutionConfig:
    """Build the forward-paper execution contract from the frozen profile.

    Forward paper must use the same eligibility and exit controls as the
    profile used to initialise its book.  Keeping this in one constructor
    prevents settlement from silently falling back to ExecutionConfig defaults.
    """
    return ExecutionConfig(
        one_way_cost=cost,
        capital_base_cny=capital_base_cny,
        min_amount_cny=min_amount_cny,
        max_open_gap=max_open_gap,
        participation_rate=participation_rate,
        entry_model=entry_model,
        block_static_st=config.block_st,
        block_entry_suspended=config.block_suspended,
        block_entry_limit_locked=config.block_limit_locked,
        block_b_share=config.block_b_share,
        block_star_board=config.block_star_board,
        scenario_id=config.primary.scenario_id,
        slippage_mode="fixed",
        fixed_slippage_bps=paper_slippage_bps,
        stop_loss_pct=config.primary.stop_loss_pct,
        trailing_stop_pct=config.primary.trailing_stop_pct,
    )


def _prior_fills(book: Path) -> pd.DataFrame:
    frames = []
    for session in sorted((book / "sessions").glob("trade_date=*")):
        path = session / "fills.parquet"
        if path.exists():
            frame = pd.read_parquet(path)
            if not frame.empty:
                frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _settle_pending_orders(
    provider,
    pending: pd.DataFrame,
    specs,
    weights: dict[str, float],
    states: dict[str, str],
    config,
    *,
    date: str,
    cost: float,
    paper_slippage_bps: float,
    capital_base_cny: float,
    min_amount_cny: float,
    max_open_gap: float,
    participation_rate: float,
) -> pd.DataFrame:
    """Turn yesterday's persisted orders into today's simulated fills."""
    if pending.empty:
        return pd.DataFrame()
    fills = []
    for spec in specs:
        orders = pending[pending["strategy_id"].eq(spec.strategy_id)].copy()
        if orders.empty:
            continue
        entry_model = str(orders.get("entry_model", pd.Series([spec.entry_model])).iloc[0])
        prices = _prices(provider, orders, str(pd.to_datetime(orders["signal_date"]).min().date()), date)
        capital_weight = weights[spec.strategy_id] if states.get(spec.strategy_id, "ACTIVE") == "ACTIVE" else 1.0
        executions = apply_execution(orders, prices, _paper_execution_config(
            config, cost=cost, capital_base_cny=capital_base_cny * capital_weight,
            min_amount_cny=min_amount_cny, max_open_gap=max_open_gap,
            participation_rate=participation_rate, entry_model=entry_model,
            paper_slippage_bps=paper_slippage_bps,
        ))
        executions = _apply_paper_fill_price(executions, paper_slippage_bps)
        # ``pending`` was selected by planned_entry_date.  Do not discard a
        # due order merely because today's bar is absent: its PRICE_MISSING
        # rejection is required evidence for planned-to-settled reconciliation.
        executions["scheduled_entry_date"] = pd.Timestamp(date)
        executions["paper_status"] = executions["can_enter"].map({True: "SIMULATED", False: "REJECTED"})
        executions["paper_slippage_bps"] = paper_slippage_bps
        fills.append(executions)
    return pd.concat(fills, ignore_index=True) if fills else pd.DataFrame()


def _write_rollup(book: Path, *, run_id: str, strategies: list[str]) -> None:
    """Rebuild book-level logs only from immutable session artifacts."""
    sessions = [
        session for session in sorted((book / "sessions").glob("trade_date=*"))
        if (session / "manifest.json").is_file()
    ]
    mapping = {
        "signals.parquet": "paper_signal_log.parquet",
        "planned_orders.parquet": "paper_order_log.parquet",
        "fills.parquet": "paper_fill_log.parquet",
        "holdings.parquet": "paper_holdings.parquet",
        "daily_pnl.parquet": "paper_daily_pnl.parquet",
        "portfolio_daily_pnl.parquet": "paper_portfolio_daily_pnl.parquet",
        "data_health.parquet": "paper_data_health.parquet",
    }
    for source, target in mapping.items():
        frames = []
        for session in sessions:
            path = session / source
            if path.exists():
                frame = pd.read_parquet(path)
                if not frame.empty:
                    frames.append(frame)
        output = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
        output.to_parquet(book / target, index=False)
    health_path = book / "paper_data_health.parquet"
    health = pd.read_parquet(health_path) if health_path.exists() else pd.DataFrame()

    # ── Paper vs model deviation attribution ──
    try:
        pnl_path = book / "paper_daily_pnl.parquet"
        fills_path = book / "paper_fill_log.parquet"
        if pnl_path.exists() and fills_path.exists():
            paper_pnl_agg = pd.read_parquet(pnl_path)
            fills_agg = pd.read_parquet(fills_path)
            if not paper_pnl_agg.empty:
                from .paper_ext import paper_deviation_attribution
                attribution = paper_deviation_attribution(paper_pnl_agg, paper_fills=fills_agg)
                if not attribution.empty:
                    attribution.to_csv(book / "paper_vs_backtest_attribution.csv", index=False)
    except Exception:
        pass

    summary = {
        "session_count": len(sessions),
        "last_trade_date": sessions[-1].name.removeprefix("trade_date=") if sessions else None,
        "blocked_rows": int(health.status.eq("BLOCK").sum()) if not health.empty and "status" in health else 0,
    }
    pd.DataFrame([summary]).to_csv(book / "paper_rollup_summary.csv", index=False)
    write_json(book / "manifest.json", {
        "schema_version": "paper_book/1.0",
        "run_id": run_id,
        "mode": "forward_shadow_paper",
        "strategies": [{"strategy_id": strategy_id} for strategy_id in strategies],
        "live_order_routing": False,
        "summary": summary,
        "artifacts": _artifact_hashes(book),
    })


def paper_preflight(
    root: Path,
    project_root: Path,
    strategy_ids: list[str] | None,
    trade_date: str,
    weights_text: str | None = None,
    profile_path: Path | None = None,
    require_release: bool = False,
) -> pd.DataFrame:
    """Return the per-strategy current-day data gate without writing a book."""
    specs = resolve_registry(project_root, strategy_ids)
    config, _, cards, _, _, effective_profile = _paper_context(project_root, specs, weights_text, profile_path)
    provider = local_provider_from_config(root, project_root, config.data)
    date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
    health = _source_health(provider, cards, date)
    if require_release:
        release_hash, release = release_manifest(
            data_release_root(project_root), date, file_sha256(effective_profile),
        )
        health = health.copy()
        health["release_id"] = release_hash
        profile_match = bool(release and release.get("profile_sha256") == file_sha256(effective_profile))
        if not release_hash or not release or release.get("status") != "DATA_READY" or not profile_match:
            health.loc[:, "status"] = "BLOCK"
            health.loc[:, "reason"] = "data_release_missing_not_ready_or_profile_mismatch"
    return health


def run_paper_session(
    root: Path,
    project_root: Path,
    strategy_ids: list[str] | None,
    start: str,
    end: str,
    output_root: Path,
    run_id: str,
    weights_text: str | None = None,
    cost: float = 0.0015,
    paper_slippage_bps: float = 5.0,
    capital_base_cny: float = 10_000_000.0,
    min_amount_cny: float = 10_000_000.0,
    max_open_gap: float = 0.07,
    participation_rate: float = 0.02,
    profile_path: Path | None = None,
) -> Path:
    specs = resolve_registry(project_root, strategy_ids)
    config, weights, cards, configured_entry_model, states, _ = _paper_context(project_root, specs, weights_text, profile_path)
    provider = local_provider_from_config(root, project_root, config.data)
    out = output_root / run_id
    if out.exists():
        raise FileExistsError(f"paper run directory already exists: {out}")
    out.mkdir(parents=True)
    signal_frames: list[pd.DataFrame] = []
    order_frames: list[pd.DataFrame] = []
    fill_frames: list[pd.DataFrame] = []
    pnl_frames: list[pd.DataFrame] = []
    for spec in specs:
        signals, observations = spec.builder(root, start, end, data_provider=provider)
        if signals.empty:
            continue
        if signals["strategy_id"].nunique() != 1 or signals["strategy_id"].iloc[0] != spec.strategy_id:
            raise ValueError(f"{spec.strategy_id} builder returned an unexpected strategy id")
        if signals["strategy_version"].nunique() != 1 or signals["strategy_version"].iloc[0] != spec.version:
            raise ValueError(f"{spec.strategy_id} builder returned an unexpected strategy version")
        if set(signals["hold_days"].unique()) != {spec.hold_days}:
            raise ValueError(f"{spec.strategy_id}/{spec.version} signal hold_days differ from registry")
        entry_model = configured_entry_model or spec.entry_model
        signals = signals.copy()
        signals["entry_model"] = entry_model
        validate_signals(signals)
        state = states.get(spec.strategy_id, "ACTIVE")
        effective_weight = weights[spec.strategy_id] if state == "ACTIVE" else 1.0
        signals["portfolio_weight"] = weights[spec.strategy_id] if state == "ACTIVE" else 0.0
        signals["run_state"] = state
        prices = _prices(provider, signals, start, end)
        executions = apply_execution(signals, prices, ExecutionConfig(
            one_way_cost=cost, capital_base_cny=capital_base_cny * effective_weight,
            min_amount_cny=min_amount_cny, max_open_gap=max_open_gap,
            participation_rate=participation_rate, entry_model=entry_model,
            slippage_mode="fixed", fixed_slippage_bps=paper_slippage_bps,
        ))
        executions = _apply_paper_fill_price(executions, paper_slippage_bps)
        orders = executions.copy()
        orders["paper_status"] = orders["can_enter"].map({True: "SIMULATED", False: "REJECTED"})
        orders["reference_open"] = orders["entry_open"]
        orders["reference_vwap"] = orders["entry_vwap"]
        orders["model_vs_open_bps"] = (orders["model_entry_price"] / orders["reference_open"] - 1.0) * 10000.0
        orders["model_vs_vwap_bps"] = (orders["model_entry_price"] / orders["reference_vwap"] - 1.0) * 10000.0
        orders["paper_fill_weight"] = orders["filled_weight"]
        fills = orders[orders["can_enter"]].copy()
        fills["paper_slippage_bps"] = paper_slippage_bps
        daily, _ = daily_pnl(executions, prices, cost=None, max_exit_delay=5)
        daily["paper_run_id"] = run_id
        daily["run_state"] = state
        daily["measurement_scope"] = "portfolio" if state == "ACTIVE" else "standalone_shadow"
        daily["portfolio_contribution"] = daily["net_return"] * (weights[spec.strategy_id] if state == "ACTIVE" else 0.0)
        signal_frames.append(signals)
        order_frames.append(orders)
        fill_frames.append(fills)
        pnl_frames.append(daily)

    if not signal_frames:
        raise RuntimeError("paper session generated no signals")
    signals = pd.concat(signal_frames, ignore_index=True)
    orders = pd.concat(order_frames, ignore_index=True)
    fills = pd.concat(fill_frames, ignore_index=True) if fill_frames else pd.DataFrame()
    pnl = pd.concat(pnl_frames, ignore_index=True) if pnl_frames else pd.DataFrame()
    signals.to_parquet(out / "paper_signal_log.parquet", index=False)
    orders.to_parquet(out / "paper_order_log.parquet", index=False)
    fills.to_parquet(out / "paper_fill_log.parquet", index=False)
    pnl.to_parquet(out / "paper_daily_pnl.parquet", index=False)
    summary = orders.groupby(["strategy_id", "strategy_version"], as_index=False).agg(
        signals=("stock_code", "size"),
        simulated_orders=("can_enter", "sum"),
        rejected_orders=("can_enter", lambda s: int((~s).sum())),
        mean_model_vs_open_bps=("model_vs_open_bps", "mean"),
        mean_model_vs_vwap_bps=("model_vs_vwap_bps", "mean"),
        mean_fill_ratio=("fill_ratio", "mean"),
    )
    summary.to_csv(out / "paper_deviation_summary.csv", index=False)
    manifest = {
        "schema_version": "paper_manifest/1.0",
        "run_id": run_id,
        "mode": "paper_only",
        "created_at": datetime.now().isoformat(),
        "start": start,
        "end": end,
        "strategies": [{"strategy_id": s.strategy_id, "strategy_version": s.version,
                        "card_sha256": card.sha256}
                       for s, card in zip(specs, cards)],
        "profile_path": str(Path(profile_path or _default_profile(project_root)).resolve()),
        "profile_sha256": file_sha256(Path(profile_path or _default_profile(project_root)).resolve()),
        "runtime_source_sha256": source_tree_hash(project_root / "src"),
        "data_snapshot_sha256": provider.snapshot().get("snapshot_sha256"),
        "weights": weights,
        "execution": {"one_way_cost": cost, "paper_slippage_bps": paper_slippage_bps,
                       "participation_rate": participation_rate, "capital_base_cny": capital_base_cny},
        "live_order_routing": False,
        "artifacts": _artifact_hashes(out),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    try:
        generate_paper_book_report(out, run_id=run_id)
    except Exception as exc:
        print(f"[paper] WARNING: book HTML report failed: {exc}", file=__import__("sys").stderr)
    return out


def run_paper_daily(
    root: Path,
    project_root: Path,
    strategy_ids: list[str] | None,
    trade_date: str,
    history_start: str,
    output_root: Path,
    run_id: str,
    weights_text: str | None = None,
    cost: float = 0.0015,
    paper_slippage_bps: float = 5.0,
    capital_base_cny: float = 10_000_000.0,
    min_amount_cny: float = 10_000_000.0,
    max_open_gap: float = 0.07,
    participation_rate: float = 0.02,
    profile_path: Path | None = None,
    book_kind: str = "REHEARSAL",
    regime_check_dir: Path | None = None,
    activation_policy_path: Path | None = None,
) -> Path:
    """Append one deterministic paper session.

    Signal construction is replayed from a fixed history start so rolling
    features do not depend on how many times the command has been called.
    The persisted session is immutable and duplicate date/config hashes are
    idempotent.
    """
    specs = resolve_registry(project_root, strategy_ids)
    config, weights, cards, configured_entry_model, states, resolved_profile = _paper_context(project_root, specs, weights_text, profile_path)
    provider = local_provider_from_config(root, project_root, config.data)
    date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
    root_out = output_root / run_id
    book_contract = require_book(
        root_out, project_root=project_root, profile_path=resolved_profile, strategy_ids=[spec.strategy_id for spec in specs],
        require_forward=book_kind.upper() == "FORWARD", activation_policy_path=activation_policy_path,
    )
    frozen_history_start = book_contract.get("history_start") if book_contract else None
    if book_kind.upper() == "FORWARD":
        if not frozen_history_start:
            raise RuntimeError("forward paper book does not freeze history_start; start a new book")
        if str(frozen_history_start)[:10] != str(history_start)[:10]:
            raise RuntimeError("paper history_start changed after book freeze; start a new book")
        execution_contract = {
            "one_way_cost": cost,
            "paper_slippage_bps": paper_slippage_bps,
            "capital_base_cny": capital_base_cny,
            "min_amount_cny": min_amount_cny,
            "max_open_gap": max_open_gap,
            "participation_rate": participation_rate,
        }
        if book_contract.get("execution_contract") != execution_contract:
            raise RuntimeError("paper execution contract changed after book freeze; start a new book")
    session_final = root_out / "sessions" / f"trade_date={date}"
    root_out.mkdir(parents=True, exist_ok=True)
    state = root_out / "state.json"
    if state.exists():
        try:
            previous_state_payload = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            latest = _latest_committed_session(root_out)
            if latest is None:
                raise RuntimeError("paper state is invalid and no committed session can repair it")
            _ensure_state_from_session(root_out, latest)
            previous_state_payload = json.loads(state.read_text(encoding="utf-8"))
        previous_date_text = previous_state_payload.get("last_trade_date")
        previous_date = pd.Timestamp(previous_date_text)
        if previous_date > pd.Timestamp(date):
            raise ValueError(f"paper trade_date moves backwards: {date} < {previous_date.date()}")
        missing_sessions = _missing_open_sessions(provider, str(previous_date_text), date)
        if missing_sessions:
            raise ValueError(
                "paper trade_date skips required exchange sessions: " + ",".join(missing_sessions)
            )
    release_hash, release = release_manifest(
        data_release_root(project_root), date, file_sha256(resolved_profile),
    )
    regime_check_dir = regime_check_dir.expanduser().resolve() if regime_check_dir else None
    regime_manifest = regime_check_dir / "manifest.json" if regime_check_dir else None
    regime_payload = {}
    if regime_check_dir and not regime_manifest.exists():
        raise RuntimeError(f"regime check manifest is missing: {regime_manifest}")
    if regime_manifest:
        try:
            regime_payload = json.loads(regime_manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"regime check manifest is invalid: {regime_manifest}") from exc
    regime_manifest_hash = _hash(regime_manifest) if regime_manifest else None
    if book_kind.upper() == "FORWARD":
        if regime_payload.get("status") == "BLOCK":
            raise RuntimeError("forward paper refuses a BLOCK regime data-health result")
        if not release_hash or not release or release.get("status") != "DATA_READY":
            raise RuntimeError("forward paper requires a DATA_READY release for the signal date")
        read_set_mismatches = _release_read_set_mismatches(
            project_root, file_sha256(resolved_profile), date, provider, release,
        )
        if read_set_mismatches:
            raise RuntimeError("forward paper data release content lock failed: " + ";".join(read_set_mismatches[:10]))
        first_eligible = book_contract.get("first_eligible_trade_date")
        if first_eligible and date < str(first_eligible)[:10]:
            raise RuntimeError("forward session predates the frozen book cutover")
    config_payload = {
        "trade_date": date, "history_start": history_start, "strategies": [{"strategy_id": s.strategy_id} for s in specs],
        "weights": weights, "one_way_cost": cost, "paper_slippage_bps": paper_slippage_bps,
        "slippage_mode": "fixed", "accounting_schema_version": "chronological_capital_v2",
        "participation_rate": participation_rate, "capital_base_cny": capital_base_cny,
        "min_amount_cny": min_amount_cny, "max_open_gap": max_open_gap,
        "block_st": config.block_st, "block_suspended": config.block_suspended,
        "block_limit_locked": config.block_limit_locked,
        "block_b_share": config.block_b_share, "block_star_board": config.block_star_board,
        "stop_loss_pct": config.primary.stop_loss_pct,
        "trailing_stop_pct": config.primary.trailing_stop_pct,
        "entry_model": configured_entry_model, "strategy_versions": {s.strategy_id: s.version for s in specs},
        "card_sha256": {s.strategy_id: c.sha256 for s, c in zip(specs, cards)},
        "profile_sha256": book_contract.get("profile_sha256"), "book_kind": book_kind.upper(),
        "data_release_id": release_hash,
        "regime_check_manifest_sha256": regime_manifest_hash,
        "regime_health_status": regime_payload.get("status"),
        "activation_application": "OBSERVE_ONLY",
        "activation_policy_sha256": file_sha256(activation_policy_path.resolve()) if activation_policy_path else None,
    }
    config_hash = hashlib.sha256(json.dumps(config_payload, sort_keys=True).encode()).hexdigest()
    computation_contract = {
        "profile_sha256": book_contract.get("profile_sha256"),
        "computation_source_sha256": book_contract.get("computation_source_sha256"),
        "history_start": history_start,
        "book_kind": book_kind.upper(),
        "data_release_id": release_hash,
        "accounting_schema_version": "chronological_capital_v2",
        "execution": {
            "one_way_cost": cost, "paper_slippage_bps": paper_slippage_bps,
            "capital_base_cny": capital_base_cny, "min_amount_cny": min_amount_cny,
            "max_open_gap": max_open_gap, "participation_rate": participation_rate,
            "block_st": config.block_st, "block_suspended": config.block_suspended,
            "block_limit_locked": config.block_limit_locked, "block_b_share": config.block_b_share,
            "block_star_board": config.block_star_board,
        },
    }
    computation_contract_hash = hashlib.sha256(
        json.dumps(computation_contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    existing_manifest = session_final / "manifest.json"
    if existing_manifest.exists():
        existing = json.loads(existing_manifest.read_text(encoding="utf-8"))
        if existing.get("config_sha256") == config_hash:
            _ensure_state_from_session(root_out, session_final, config_sha256=config_hash)
            _write_rollup(root_out, run_id=run_id, strategies=[spec.strategy_id for spec in specs])
            return session_final
        raise FileExistsError(f"paper session already exists with another config: {session_final}")
    if session_final.exists():
        # A session becomes immutable only after its manifest is written.  A
        # directory without one can only be a pre-commit interruption (for
        # example, a crashed strategy builder) and must not prevent the
        # documented same-day retry path.
        interrupted = root_out / "sessions" / ".interrupted"
        interrupted.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%dT%H%M%S%f")
        session_final.replace(interrupted / f"{session_final.name}.{stamp}")
    staging_root = root_out / "sessions" / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%dT%H%M%S%f")
    session = staging_root / f"{session_final.name}.{stamp}"
    session.mkdir(parents=True, exist_ok=False)
    if regime_check_dir:
        # Keep the observation beside the session. Candidate multipliers are
        # recorded for review but do not alter neutral paper PnL.
        for source_name, target_name in (
            ("regime_snapshot.json", "regime_snapshot.json"),
            ("activation_candidate_plan.csv", "activation_candidate_plan.csv"),
            ("manifest.json", "regime_check_manifest.json"),
        ):
            source = regime_check_dir / source_name
            if source.exists():
                shutil.copy2(source, session / target_name)
    signal_frames: list[pd.DataFrame] = []
    order_frames: list[pd.DataFrame] = []
    fill_frames: list[pd.DataFrame] = []
    pnl_frames: list[pd.DataFrame] = []
    holding_frames: list[pd.DataFrame] = []
    research_signal_frames: list[pd.DataFrame] = []
    research_observation_frames: list[pd.DataFrame] = []
    health = _source_health(provider, cards, date)
    health.to_parquet(session / "data_health.parquet", index=False)
    blocked = set(health.loc[health.status.eq("BLOCK"), "strategy_id"].unique()) if not health.empty else set()
    strategy_status: list[dict[str, object]] = []
    for spec in specs:
        run_state = states.get(spec.strategy_id, "ACTIVE")
        if run_state not in {"ACTIVE", "SHADOW"}:
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state,
                                    "status": "NOT_RUN", "reason": f"inventory_state:{run_state}",
                                    "history_signal_count": 0, "current_signal_count": 0,
                                    "planned_order_count": 0, "zero_signal_reason_code": "inventory_only"})
            continue
        if spec.strategy_id in blocked:
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "DATA_BLOCKED",
                                    "reason": ";".join(health.loc[(health.strategy_id.eq(spec.strategy_id)) & health.status.eq("BLOCK"), "reason"].tolist()),
                                    "history_signal_count": 0, "current_signal_count": 0,
                                    "planned_order_count": 0, "zero_signal_reason_code": "data_blocked"})
            continue
        try:
            signals_all, observations = spec.builder(root, history_start, date, data_provider=provider)
        except Exception as exc:
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "FAILED",
                                    "reason": f"builder_error:{type(exc).__name__}",
                                    "history_signal_count": 0, "current_signal_count": 0,
                                    "planned_order_count": 0, "zero_signal_reason_code": "builder_error"})
            continue
        evaluation_mode = str(spec.metadata.get("evaluation_mode", "portfolio_candidate"))
        if evaluation_mode == "factor_research":
            if not signals_all.empty:
                signals_all = signals_all.copy()
                validate_signals(signals_all)
                current_research = signals_all[signals_all["signal_date"].eq(pd.Timestamp(date))].copy()
                if not current_research.empty:
                    current_research["evaluation_mode"] = evaluation_mode
                    research_signal_frames.append(current_research)
            if observations is not None and not observations.empty:
                current_observations = observations.copy()
                if "trade_date" in current_observations:
                    current_observations = current_observations[
                        pd.to_datetime(current_observations["trade_date"], errors="coerce").eq(pd.Timestamp(date))
                    ]
                if not current_observations.empty:
                    current_observations["evaluation_mode"] = evaluation_mode
                    research_observation_frames.append(current_observations)
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state,
                                    "status": "RESEARCH_ONLY", "reason": "factor_research_no_paper_orders",
                                    "history_signal_count": int(len(signals_all)),
                                    "current_signal_count": int(len(current_research)) if not signals_all.empty else 0,
                                    "planned_order_count": 0, "zero_signal_reason_code": "research_only"})
            continue
        if signals_all.empty:
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "NO_SIGNAL",
                                    "reason": "builder_generated_no_signals", "history_signal_count": 0,
                                    "current_signal_count": 0, "planned_order_count": 0,
                                    "zero_signal_reason_code": "builder_generated_no_signals"})
            continue
        entry_model = configured_entry_model or spec.entry_model
        signals_all = signals_all.copy()
        signals_all["entry_model"] = entry_model
        signals_all["run_state"] = run_state
        validate_signals(signals_all)
        current_signals = signals_all[signals_all["signal_date"].eq(pd.Timestamp(date))].copy()
        history_signal_count = int(len(signals_all))
        current_signal_count = int(len(current_signals))
        if current_signals.empty:
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "NO_SIGNAL",
                                    "reason": "no_current_trade_date_signal", "history_signal_count": history_signal_count,
                                    "current_signal_count": 0, "planned_order_count": 0,
                                    "zero_signal_reason_code": "no_current_trade_date_signal"})
            continue
        current_signals["portfolio_weight"] = weights[spec.strategy_id] if run_state == "ACTIVE" else 0.0
        current_signals["paper_status"] = "PENDING_T_PLUS_1"
        current_signals["planned_entry_date"] = _next_trade_date(provider, pd.Timestamp(date))
        strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "READY", "reason": "",
                                "history_signal_count": history_signal_count,
                                "current_signal_count": current_signal_count,
                                "planned_order_count": current_signal_count,
                                "zero_signal_reason_code": ""})
        signal_frames.append(current_signals)
        order_frames.append(current_signals.copy())
    # Settlement deliberately reads yesterday's persisted orders.  It never
    # rebuilds historical signals with today's code or data.
    current_fills = _settle_pending_orders(
        provider, _pending_orders_for_date(root_out, date), specs, weights, states, config,
        date=date, cost=cost, paper_slippage_bps=paper_slippage_bps,
        capital_base_cny=capital_base_cny, min_amount_cny=min_amount_cny,
        max_open_gap=max_open_gap, participation_rate=participation_rate,
    )
    if not current_fills.empty:
        fill_frames.append(current_fills)
    prior_fills = _prior_fills(root_out)
    fill_history = [frame for frame in [prior_fills, current_fills] if not frame.empty]
    all_fills = pd.concat(fill_history, ignore_index=True) if fill_history else pd.DataFrame()
    if not all_fills.empty:
        prices = _prices(provider, all_fills, str(pd.to_datetime(all_fills["signal_date"]).min().date()), date)
        daily, holdings = daily_pnl(all_fills[all_fills["can_enter"]].copy(), prices, cost=None, max_exit_delay=5)
        daily = daily[daily["trade_date"].eq(pd.Timestamp(date))].copy()
        holdings = holdings[holdings["trade_date"].eq(pd.Timestamp(date))].copy()
        for spec in specs:
            state_value = states.get(spec.strategy_id, "ACTIVE")
            mask = daily["strategy_id"].eq(spec.strategy_id) if "strategy_id" in daily else pd.Series(False, index=daily.index)
            daily.loc[mask, "run_state"] = state_value
            daily.loc[mask, "measurement_scope"] = "portfolio" if state_value == "ACTIVE" else "standalone_shadow"
            daily.loc[mask, "portfolio_contribution"] = daily.loc[mask, "net_return"] * (weights[spec.strategy_id] if state_value == "ACTIVE" else 0.0)
        if not holdings.empty:
            holdings["run_state"] = holdings["strategy_id"].map(states).fillna("ACTIVE")
        if not daily.empty:
            pnl_frames.append(daily)
        if not holdings.empty:
            holding_frames.append(holdings)
    if signal_frames:
        pd.concat(signal_frames, ignore_index=True).to_parquet(session / "signals.parquet", index=False)
        pd.concat(order_frames, ignore_index=True).to_parquet(session / "planned_orders.parquet", index=False)
    else:
        pd.DataFrame().to_parquet(session / "signals.parquet", index=False)
        pd.DataFrame().to_parquet(session / "planned_orders.parquet", index=False)
    expectations = {
        spec.strategy_id: str(spec.metadata.get(
            "signal_expectation",
            "event" if any(canonical_dataset_id(str(item.get("logical_name", ""))) in _EVENT_DATASETS for item in load_card(spec.card_path).data_sources) else "daily",
        ))
        for spec in specs
    }
    for row in strategy_status:
        row["signal_expectation"] = expectations.get(str(row.get("strategy_id")), "daily")
    (pd.concat(research_signal_frames, ignore_index=True) if research_signal_frames else pd.DataFrame()).to_parquet(
        session / "research_signals.parquet", index=False
    )
    (pd.concat(research_observation_frames, ignore_index=True) if research_observation_frames else pd.DataFrame()).to_parquet(
        session / "research_observations.parquet", index=False
    )
    pd.concat(fill_frames, ignore_index=True).to_parquet(session / "fills.parquet", index=False) if fill_frames else pd.DataFrame().to_parquet(session / "fills.parquet", index=False)
    # Enhance daily PnL with dual-book fields
    if pnl_frames and fill_frames:
        pnl_all = pd.concat(pnl_frames, ignore_index=True)
        fills_all = pd.concat(fill_frames, ignore_index=True)
        pnl_all = enhance_daily_pnl(pnl_all, fills_all, capital_base_cny)
        pnl_frames = [pnl_all]
    pnl_session = pd.concat(pnl_frames, ignore_index=True) if pnl_frames else pd.DataFrame()
    pnl_session.to_parquet(session / "daily_pnl.parquet", index=False)
    if not pnl_session.empty:
        active_pnl = pnl_session[pnl_session["run_state"].eq("ACTIVE")].copy()
        portfolio_pnl = active_pnl.groupby("trade_date", as_index=False).agg(
            net_return=("portfolio_contribution", "sum"),
            active_strategy_count=("strategy_id", "nunique"),
        )
    else:
        portfolio_pnl = pd.DataFrame(columns=["trade_date", "net_return", "active_strategy_count"])
    portfolio_pnl.to_parquet(session / "portfolio_daily_pnl.parquet", index=False)
    pd.concat(holding_frames, ignore_index=True).to_parquet(session / "holdings.parquet", index=False) if holding_frames else pd.DataFrame().to_parquet(session / "holdings.parquet", index=False)
    summary = pd.DataFrame([{
        "trade_date": date,
        "strategy_count": len(specs),
        "signal_count": sum(len(frame) for frame in signal_frames),
        "simulated_order_count": sum(len(frame) for frame in fill_frames),
        "fill_ratio": float(pd.concat(fill_frames, ignore_index=True)["fill_ratio"].mean()) if fill_frames else 0.0,
    }])
    summary.to_csv(session / "deviation_summary.csv", index=False)
    pd.DataFrame(strategy_status).to_csv(session / "strategy_status.csv", index=False)
    has_runnable = any(
        row.get("run_state") in {"ACTIVE", "SHADOW"} and row.get("status") != "RESEARCH_ONLY"
        for row in strategy_status
    )
    has_active = any(
        row.get("run_state") == "ACTIVE" and row.get("status") != "RESEARCH_ONLY"
        for row in strategy_status
    )
    completed_strategy = any(
        row.get("run_state") == "ACTIVE" and row.get("status") in {"READY", "NO_SIGNAL"}
        for row in strategy_status
    ) if has_active else any(
        row.get("run_state") == "SHADOW" and row.get("status") in {"READY", "NO_SIGNAL"}
        for row in strategy_status
    )
    # A candidate SHADOW sleeve is an observation, not a dependency of the
    # portfolio.  Its stale feed or builder error is recorded per strategy but
    # must not poison an otherwise valid daily session.  Formal ACTIVE errors
    # remain fail-closed and make the session PARTIAL.
    active_errors = any(
        row.get("run_state") == "ACTIVE" and row.get("status") in {"DATA_BLOCKED", "FAILED"}
        for row in strategy_status
    )
    session_status = "PARTIAL" if active_errors else "COMPLETE"
    if has_runnable and not completed_strategy:
        session_status = "FAILED"
    created_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    previous_state: dict[str, object] = {}
    if state.exists():
        try:
            previous_state = json.loads(state.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous_state = {}
    # Reconcile the prior session before replacing the state with the orders
    # created today.  The reconciliation artifact is part of this session and
    # is therefore covered by the final manifest hash set.
    from .paper_ext import reconcile_pending
    pending_list = previous_state.get("pending_t_plus_1", [])
    if isinstance(pending_list, list) and pending_list:
        pending_df = pd.DataFrame(pending_list)
        fills_today = pd.concat(fill_frames, ignore_index=True) if fill_frames else pd.DataFrame()
        broken = reconcile_pending(pending_df, fills_today, date)
        if not broken.empty:
            broken.to_csv(session / "broken_pending_orders.csv", index=False)
    pending_t_plus_1: list[dict[str, str]] = []
    if order_frames:
        newly_planned = pd.concat(order_frames, ignore_index=True)
        for _, frow in newly_planned.iterrows():
            pending_t_plus_1.append({
                "strategy_id": str(frow.get("strategy_id", "")),
                "stock_code": str(frow.get("stock_code", "")),
                "planned_entry_date": str(frow.get("planned_entry_date", ""))[:10],
                "tranche_id": str(frow.get("tranche_id", frow.get("stock_code", ""))),
            })
    # The session manifest is written in a private staging directory and then
    # atomically moved into the immutable sessions tree.  State and rollups
    # are strictly post-commit caches and can be reconstructed on retry.
    state_dict = {"schema_version": "paper_state/1.2", "last_trade_date": date,
                  "last_session": str(session_final), "config_sha256": config_hash,
                  "pending_t_plus_1": pending_t_plus_1}
    write_json(session / "manifest.json", {
        "schema_version": "paper_session/1.2", "run_id": run_id, "mode": "paper_daily",
        "trade_date": date, "history_start": history_start, "config_sha256": config_hash,
        "book_kind": book_kind.upper(), "data_release_id": release_hash,
        "computation_contract_hash": computation_contract_hash,
        "previous_session": previous_state.get("last_session"),
        "live_order_routing": False, "created_at": created_at,
        "evidence_class": evidence_class_for_timestamp(date, created_at, book_kind=book_kind),
        "accounting_schema_version": "chronological_capital_v2",
        "execution_contract": {"slippage_mode": "fixed", "fixed_one_way_slippage_bps": paper_slippage_bps,
                               "total_capital_base_cny": capital_base_cny,
                               "min_amount_cny": min_amount_cny, "participation_rate": participation_rate},
        "regime_check": {
            "manifest_sha256": regime_manifest_hash,
            "health_status": regime_payload.get("status"),
            "application": "OBSERVE_ONLY",
            "path": str(regime_check_dir) if regime_check_dir else None,
        },
        "strategy_status": strategy_status,
        "status": session_status,
        "data_health": {"block_count": int(health.status.eq("BLOCK").sum()) if not health.empty else 0,
                        "warn_count": int(health.status.eq("WARN").sum()) if not health.empty else 0},
        "shadow_failures": sum(
            row.get("run_state") == "SHADOW" and row.get("status") in {"DATA_BLOCKED", "FAILED"}
            for row in strategy_status
        ),
        "data_snapshot": provider.snapshot(),
        "artifacts": _artifact_hashes(session),
    })
    session.replace(session_final)
    write_json(state, state_dict)
    _write_rollup(root_out, run_id=run_id, strategies=[spec.strategy_id for spec in specs])
    try:
        generate_paper_session_report(session_final, run_id=run_id)
    except Exception as exc:
        print(f"[paper] WARNING: session HTML report failed: {exc}", file=__import__("sys").stderr)
    try:
        generate_paper_book_report(root_out, run_id=run_id)
    except Exception as exc:
        print(f"[paper] WARNING: book HTML report failed: {exc}", file=__import__("sys").stderr)
    return session_final


# ── Paper extensions: dual-book PnL, deviation attribution, pending reconciliation ──

def enhance_daily_pnl(pnl: pd.DataFrame, executions: pd.DataFrame, capital_base: float) -> pd.DataFrame:
    """Add model_entry_price, paper_entry_price, paper_slippage_pnl_impact to daily PnL."""
    if pnl.empty or executions.empty:
        return pnl
    pnl = pnl.copy()
    fills = executions[executions.get("can_enter", True).astype(bool)].copy() if "can_enter" in executions else executions.copy()
    if fills.empty or "strategy_id" not in fills or "entry_date" not in fills:
        return pnl
    fills["_shares"] = pd.to_numeric(fills.get("filled_shares", 0.0), errors="coerce").fillna(0.0)
    fills["_model"] = pd.to_numeric(fills.get("model_entry_price", fills.get("entry_price", np.nan)), errors="coerce")
    fills["_paper"] = pd.to_numeric(fills.get("paper_fill_price", fills.get("entry_price", np.nan)), errors="coerce")
    fills["_notional"] = fills["_shares"] * fills["_paper"]
    fills["_model_notional"] = fills["_shares"] * fills["_model"]
    grouped = fills.groupby(["strategy_id", "entry_date"], as_index=False).agg(
        _shares=("_shares", "sum"), _notional=("_notional", "sum"), _model_notional=("_model_notional", "sum"),
    )
    grouped["model_entry_price"] = grouped["_model_notional"] / grouped["_shares"].replace(0, np.nan)
    grouped["paper_entry_price"] = grouped["_notional"] / grouped["_shares"].replace(0, np.nan)
    grouped["paper_slippage_pnl_impact"] = (
        (grouped["paper_entry_price"] - grouped["model_entry_price"]) * grouped["_shares"] / capital_base
        if capital_base > 0 else 0.0
    )
    grouped = grouped.rename(columns={"entry_date": "trade_date"})
    pnl = pnl.merge(grouped[["strategy_id", "trade_date", "model_entry_price", "paper_entry_price", "paper_slippage_pnl_impact"]],
                    on=["strategy_id", "trade_date"], how="left")
    return pnl


def estimate_model_return(paper_return: float, model_price: float, paper_price: float) -> float:
    """Estimate model return from paper return and entry price ratio."""
    if pd.isna(paper_return) or pd.isna(model_price) or pd.isna(paper_price) or model_price == 0:
        return paper_return
    price_ratio = paper_price / model_price - 1.0
    return paper_return / (1.0 + price_ratio) if not np.isnan(paper_return) else paper_return


def reconcile_and_write(
    state_path: str,
    pending: pd.DataFrame,
    fills: pd.DataFrame,
    today_str: str,
    session: Path,
) -> None:
    """Run pending reconciliation and write state updates."""
    from .paper_ext import reconcile_pending, clear_matched_pending
    state = Path(state_path)
    state_dict = {}
    if state.exists():
        import json
        try:
            state_dict = json.loads(state.read_text(encoding="utf-8"))
        except Exception:
            state_dict = {}
    # Reconcile
    if not pending.empty:
        broken = reconcile_pending(pending, fills, today_str)
        if not broken.empty:
            broken.to_csv(session / "broken_pending_orders.csv", index=False)
    # Build fill key set for clearing
    fill_keys = set()
    if not fills.empty:
        for _, frow in fills.iterrows():
            fill_keys.add((str(frow.get("strategy_id", "")), str(frow.get("stock_code", ""))))
    if fill_keys:
        state_dict = clear_matched_pending(state_dict, fill_keys)
    # Write
    import json
    state.write_text(json.dumps(state_dict, indent=2, ensure_ascii=False), encoding="utf-8")
