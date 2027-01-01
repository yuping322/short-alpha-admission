from __future__ import annotations

import logging

import hashlib
import contextlib
import fcntl
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

import numpy as np
import pandas as pd

from short_alpha_admission.execution.accounting import daily_pnl
from short_alpha_admission.control.allocation import resolve_base_allocations
from short_alpha_admission.artifacts.store import validate_run_id, write_json
from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.config.runtime import (
    RunConfig, config_payload as runtime_config_payload,
    config_sha256 as runtime_config_sha256, load_config,
)
from short_alpha_admission.execution.simulator import ExecutionConfig, apply_execution
from short_alpha_admission.execution.small_cap_adapter import SmallCapConfig
from short_alpha_admission.market_data import DataRequest, local_provider_from_config
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission.infrastructure.paths import data_release_root
from short_alpha_admission.plugins.configs import run_config as preset_run_config
from short_alpha_admission.infrastructure.files import safe_float, atomic_write_csv, atomic_write_parquet, sha256_file
from short_alpha_admission.paper import spear
from short_alpha_admission.paper.account import plan_account, settle_account
from short_alpha_admission.paper.book import release_manifest, require_book
from short_alpha_admission.paper.evidence import evidence_class_for_timestamp, session_artifact_issues
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.data.pit import validate_known_at
from short_alpha_admission.contracts.portfolio_release import (
    PortfolioApproval,
    PortfolioRelease,
    apply_strategy_budget_release,
    load_portfolio_release,
    load_portfolio_approval,
)
from short_alpha_admission.execution.risk import (
    attach_pit_industry,
    attach_pit_style_metrics,
    project_account_intents,
)
from short_alpha_admission.paper.report import generate_paper_session_report, generate_paper_book_report
from short_alpha_admission.data.health import source_health as _source_health
from short_alpha_admission.paper.rebalance import (
    cap_sparse_sleeve_weights,
    card_top_n,
    concentrate_signals_for_capital,
    plan_netted_delta_orders,
    plan_small_cap_paper_orders,
    settle_netted_delta_orders,
)
from short_alpha_admission.contracts.status import (
    PreflightStatus,
    RunStatus,
    derive_overall_status,
    validate_stage_state,
)


def _artifact_hashes(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): sha256_file(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and path.name not in {"manifest.json", "paper_report.html", "evidence_classification.json"}
    }


def _release_read_set_mismatches(project_root: Path, identity_sha256: str, date: str, provider, release: dict | None) -> list[str]:
    """Verify that the shared cache still matches the immutable release lock."""
    if not release or release.get("schema_version") not in {"data_release/1.2", "data_release/2.0"}:
        return ["release_read_set_missing_or_invalid"]
    name = str(release.get("read_set_file", "read_set_manifest.json"))
    namespace = "config" if release.get("schema_version") == "data_release/2.0" else "profile"
    path = data_release_root(project_root) / f"trade_date={date}" / f"{namespace}={identity_sha256}" / name
    if not path.exists():
        return ["release_read_set_file_missing"]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ["release_read_set_file_invalid"]
    expected = payload.get("source_files", [])
    if not isinstance(expected, list):
        return ["release_read_set_invalid"]
    serialized = json.dumps(expected, ensure_ascii=False, sort_keys=True, allow_nan=False)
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
        elif sha256_file(file_path) != str(item["sha256"]):
            mismatches.append(f"hash_changed:{item['path']}")
    return mismatches


_STATIC_DATASETS = {"stock_basic", "universe_csi1000"}
_PIT_ASOF_DATASETS = {
    "fina_indicator": "pub_date",
    "universe_csi1000_pit": "snapshot_date",
    "universe_csi500_pit": "snapshot_date",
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
    st_pit = provider.read("st_flags_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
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


def _execution_calendar(provider, start: str, end: str | None) -> pd.DataFrame:
    calendar = provider.read("trade_calendar", DataRequest.build(start=start, end=end))
    if calendar.empty or not {"trade_date", "is_open"}.issubset(calendar.columns):
        raise RuntimeError("execution requires a populated exchange trade calendar")
    result = calendar.loc[
        pd.to_numeric(calendar["is_open"], errors="coerce").eq(1), ["trade_date"]
    ].copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce")
    result = result.dropna().drop_duplicates().sort_values("trade_date")
    if result.empty:
        raise RuntimeError("execution calendar contains no open sessions")
    return result


def _validate_builder_contract(signals: pd.DataFrame, spec) -> None:
    if signals.empty:
        return
    if signals["strategy_id"].nunique(dropna=False) != 1 or signals["strategy_id"].iloc[0] != spec.strategy_id:
        raise ValueError(f"{spec.strategy_id} builder returned an unexpected strategy id")
    if signals["strategy_version"].nunique(dropna=False) != 1 or signals["strategy_version"].iloc[0] != spec.version:
        raise ValueError(f"{spec.strategy_id} builder returned an unexpected strategy version")
    holds = pd.to_numeric(signals["hold_days"], errors="coerce")
    if holds.isna().any() or set(holds.astype(int).unique()) != {spec.hold_days}:
        raise ValueError(f"{spec.strategy_id}/{spec.version} signal hold_days differ from registry")


def _attach_tranche_ids(signals: pd.DataFrame) -> pd.DataFrame:
    if signals.empty:
        return signals.copy()
    out = signals.copy()
    date = pd.to_datetime(out["signal_date"], errors="coerce").dt.strftime("%Y%m%d")
    instance = out.get("signal_instance", pd.Series("close", index=out.index)).astype(str)
    out["tranche_id"] = (
        out["strategy_id"].astype(str) + ":" + out["strategy_version"].astype(str)
        + ":" + date + ":" + out["stock_code"].astype(str) + ":" + instance
    )
    return out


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
    # apply_execution stores a round-trip slippage column and charges each leg
    # separately.  Remove only the entry synthetic leg because entry_price now
    # carries entry slippage while exits still settle at unadjusted close.
    slip_leg = old_weight * bps / 10000.0
    if "entry_cost" in out:
        out["entry_cost"] = (pd.to_numeric(out["entry_cost"], errors="coerce").fillna(0.0) - slip_leg).clip(lower=0.0)
    return out


def _paper_context(
    project_root: Path,
    specs,
    weights_text: str | None,
    profile_path: Path | None = None,
    config: RunConfig | None = None,
    portfolio_release_path: Path | None = None,
    as_of: str | None = None,
    *,
    spear_rehearsal: bool = False,
):
    if config is not None and profile_path is not None:
        raise ValueError("paper config must be a Python preset or a legacy profile, not both")
    config_path = None if config is not None or profile_path is None else profile_path.resolve()
    if config_path is not None and not config_path.exists():
        raise FileNotFoundError(f"paper profile is required: {config_path}")
    if weights_text:
        raise ValueError("paper weights are frozen by the profile; create a new profile instead of --weights")
    base_config = config or (
        load_config(config_path, project_root=project_root)
        if config_path is not None
        else preset_run_config("paper_roster_v1", project_root=project_root)
    )
    config = base_config
    portfolio_release: PortfolioRelease | None = None
    if portfolio_release_path is not None:
        portfolio_release = load_portfolio_release(portfolio_release_path, as_of=as_of)
        config = apply_strategy_budget_release(base_config, portfolio_release)
    states = {
        item.strategy_id: (
            "ACTIVE" if item.participation_role == "ALLOCATED"
            else "SHADOW" if item.participation_role == "OBSERVATION"
            else "DISABLED"
        )
        for item in config.allocations
    }
    cards = [load_card(spec.card_path) for spec in specs]
    if spear_rehearsal:
        active = {sid for sid, state in states.items() if state == "ACTIVE"}
        if (config.run_id != spear.PROFILE or portfolio_release is not None
                or active != set(spear.CAPS) or config.portfolio_risk.max_total_weight != 1.0):
            raise ValueError("Unexpected SPEAR rehearsal contract")
        cards = [spear.rehearsal_card(card) for card in cards]
    base = resolve_base_allocations(config, specs, cards)
    weights = {sid: allocation.base_weight for sid, allocation in base.items()}
    for spec, card in zip(specs, cards):
        if states.get(spec.strategy_id) == "ACTIVE" and weights[spec.strategy_id] <= 0:
            raise ValueError(f"paper weight must be positive for {spec.strategy_id}")
        if states.get(spec.strategy_id) == "ACTIVE" and card.max_portfolio_weight is not None and weights[spec.strategy_id] > card.max_portfolio_weight + 1e-9:
            raise ValueError(f"paper weight exceeds card max for {spec.strategy_id}")
    return base_config, config, weights, cards, config.primary.entry_model, states, config_path, portfolio_release


def _runtime_identity(config: RunConfig, profile_path: Path | None) -> str:
    return runtime_config_sha256(config) if profile_path is None else sha256_file(profile_path)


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


def _pending_orders_for_date(book: Path, date: str, filename: str = "planned_orders.parquet") -> pd.DataFrame:
    """Read immutable orders created by earlier sessions for today's entry."""
    frames = []
    for session in _verified_committed_sessions(book):
        path = session / filename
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
            loaded_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest = loaded_manifest if isinstance(loaded_manifest, dict) else {}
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
    """Return the latest verified immutable COMPLETE session."""
    committed = _verified_committed_sessions(book)
    return committed[-1] if committed else None


def _verified_committed_sessions(book: Path) -> list[Path]:
    """Validate every committed session before it can affect book state.

    A directory without a manifest is an interrupted/staging artifact and is
    ignored.  Once a manifest exists, corruption, partial status, a mismatched
    date, or an artifact hash failure is a hard book-integrity error.
    """
    sessions_root = book / "sessions"
    if not sessions_root.exists():
        return []
    committed: list[Path] = []
    for candidate in sorted(sessions_root.glob("trade_date=*")):
        manifest_path = candidate / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"paper session manifest is invalid: {candidate}") from exc
        if not isinstance(manifest, dict):
            raise RuntimeError(f"paper session manifest is invalid: {candidate}")
        expected_date = candidate.name.removeprefix("trade_date=")[:10]
        if str(manifest.get("trade_date", ""))[:10] != expected_date:
            raise RuntimeError(f"paper session date does not match directory: {candidate}")
        if manifest.get("status") != "COMPLETE":
            raise RuntimeError(f"paper book contains non-COMPLETE committed session: {candidate}")
        issues = session_artifact_issues(
            candidate,
            manifest,
            require_forward_context=str(manifest.get("book_kind", "REHEARSAL")).upper() == "FORWARD",
        )
        if issues:
            raise RuntimeError(f"paper session integrity check failed: {candidate}: {issues}")
        committed.append(candidate)
    return committed


def _ensure_state_from_session(book: Path, session: Path, *, config_sha256: str | None = None) -> None:
    """Repair a state file left behind by an interrupted post-commit write."""
    state_path = book / "state.json"
    current: dict[str, object] = {}
    if state_path.exists():
        try:
            loaded_state = json.loads(state_path.read_text(encoding="utf-8"))
            current = loaded_state if isinstance(loaded_state, dict) else {}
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
        max_exit_delay=config.max_exit_delay,
        block_exit_limit_down=config.block_limit_locked,
        block_exit_suspended=config.block_suspended,
        scenario_id=config.primary.scenario_id,
        slippage_mode="fixed",
        fixed_slippage_bps=paper_slippage_bps,
        stop_loss_pct=config.primary.stop_loss_pct,
        trailing_stop_pct=config.primary.trailing_stop_pct,
        min_commission_cny=config.primary.min_commission_cny,
    )


def _prior_account_context(
    book: Path,
    *,
    cooldown_sessions: int = 5,
) -> tuple[dict[str, set[str]], set[tuple[str, str]], set[tuple[str, str]]]:
    """Read prior incumbents, recent stop-loss cooldown pairs, and already-recorded shadow signal dates."""
    sessions = _verified_committed_sessions(book)
    incumbents: dict[str, set[str]] = {}
    stopped_pairs: set[tuple[str, str]] = set()
    recorded_shadow: set[tuple[str, str]] = set()
    if not sessions:
        return incumbents, stopped_pairs, recorded_shadow

    latest_h = sessions[-1] / "holdings.parquet"
    if latest_h.is_file():
        try:
            hdf = pd.read_parquet(latest_h)
            if not hdf.empty and {"strategy_id", "stock_code"}.issubset(hdf.columns):
                if "shares" in hdf.columns:
                    hdf = hdf[pd.to_numeric(hdf["shares"], errors="coerce").fillna(0).gt(0)]
                if "exit_reason" in hdf.columns:
                    hdf = hdf[~hdf["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"})]
                for sid, grp in hdf.groupby("strategy_id", sort=False):
                    incumbents[str(sid)] = set(grp["stock_code"].dropna().astype(str))
        except Exception as exc:
            raise RuntimeError(f"failed to read prior session artifact {latest_h}: {exc}") from exc

    for sess in sessions[-max(int(cooldown_sessions), 1):]:
        hp = sess / "holdings.parquet"
        if not hp.is_file():
            continue
        try:
            hdf = pd.read_parquet(hp)
            if not hdf.empty and {"strategy_id", "stock_code", "exit_reason"}.issubset(hdf.columns):
                stopped = hdf[hdf["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"})]
                for sid, code in zip(stopped["strategy_id"].astype(str), stopped["stock_code"].astype(str)):
                    stopped_pairs.add((sid, code))
        except Exception as exc:
            raise RuntimeError(f"failed to read prior session artifact {hp}: {exc}") from exc

    for sess in sessions:
        rp = sess / "research_signals.parquet"
        if not rp.is_file():
            continue
        try:
            rdf = pd.read_parquet(rp)
            if not rdf.empty and {"strategy_id", "signal_date"}.issubset(rdf.columns):
                dts = pd.to_datetime(rdf["signal_date"], errors="coerce").dt.strftime("%Y-%m-%d")
                for sid, dt in zip(rdf["strategy_id"].astype(str), dts):
                    if pd.notna(dt):
                        recorded_shadow.add((sid, str(dt)))
        except Exception as exc:
            raise RuntimeError(f"failed to read prior session artifact {rp}: {exc}") from exc

    return incumbents, stopped_pairs, recorded_shadow


def _prior_fills(book: Path) -> pd.DataFrame:
    frames = []
    for session in _verified_committed_sessions(book):
        path = session / "fills.parquet"
        if path.exists():
            frame = pd.read_parquet(path)
            if not frame.empty:
                frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _chain_session_nav(book: Path, daily: pd.DataFrame, trade_date: str) -> pd.DataFrame:
    """Chain today's NAV from the last immutable session for each sleeve.

    ``daily_pnl`` rebuilds accounting from the available fill history.  As new
    fills arrive, capital scaling can legitimately change that reconstruction,
    so its in-memory cumulative NAV is not an immutable book ledger.  A paper
    book must instead carry yesterday's recorded closing NAV forward and apply
    only today's recorded return.
    """
    if daily.empty:
        return daily
    out = daily.copy()
    key_columns = ["strategy_id", "strategy_version"]
    if "scenario_id" in out.columns:
        key_columns.append("scenario_id")
    previous: dict[tuple[object, ...], float] = {}
    target = pd.Timestamp(trade_date)
    sessions = list(reversed(_verified_committed_sessions(book)))
    for session in sessions:
        try:
            session_date = pd.Timestamp(session.name.removeprefix("trade_date="))
        except ValueError:
            continue
        if session_date >= target:
            continue
        path = session / "daily_pnl.parquet"
        if not path.is_file():
            continue
        frame = pd.read_parquet(path)
        if frame.empty or not set([*key_columns, "nav"]).issubset(frame.columns):
            continue
        frame = frame.sort_values("trade_date")
        for _, row in frame.groupby(key_columns, dropna=False).tail(1).iterrows():
            key = tuple(row[column] for column in key_columns)
            previous.setdefault(key, float(row["nav"]))

    def chained(row: pd.Series) -> float:
        key = tuple(row[column] for column in key_columns)
        prior_nav = previous.get(key, 1.0)
        return prior_nav * (1.0 + float(row["net_return"]))

    out["nav"] = out.apply(chained, axis=1)
    return out


def _annotate_daily_run_state(
    daily: pd.DataFrame,
    specs: list[Any],
    states: dict[str, str],
    weights: dict[str, float],
    *,
    effective_weights: dict[str, float] | None = None,
) -> pd.DataFrame:
    """Attach paper-state attribution without mutating an indexless empty frame."""
    if daily.empty:
        return daily
    for spec in specs:
        sid = spec.strategy_id
        state_value = states.get(sid, "ACTIVE")
        mask = daily["strategy_id"].eq(sid) if "strategy_id" in daily else pd.Series(False, index=daily.index)
        held_weight = float(effective_weights.get(sid, 0.0)) if effective_weights else 0.0
        daily.loc[mask, "run_state"] = state_value
        if state_value == "ACTIVE":
            contrib_weight = held_weight if held_weight > 1e-12 else float(weights.get(sid, 0.0))
            daily.loc[mask, "measurement_scope"] = "portfolio"
            daily.loc[mask, "portfolio_contribution"] = daily.loc[mask, "net_return"] * contrib_weight
        elif state_value == "DISABLED" and held_weight > 1e-12:
            # A strategy de-allocated by a newer FPE release still contributes
            # realized/mark-to-market PnL from live tranches until they exit.
            daily.loc[mask, "measurement_scope"] = "portfolio"
            daily.loc[mask, "portfolio_contribution"] = daily.loc[mask, "net_return"] * held_weight
        else:
            daily.loc[mask, "measurement_scope"] = "standalone_shadow"
            daily.loc[mask, "portfolio_contribution"] = 0.0
    return daily


def _signal_expectation(spec, card) -> str:
    """Normalize the card's rebalance contract for status/alert consumers."""
    explicit = spec.metadata.get("signal_expectation")
    if explicit:
        return str(explicit)
    raw = str((card.raw.get("signal_definition") or {}).get("rebalance", "daily")).lower()
    if "weekly" in raw:
        return "weekly"
    if "event" in raw:
        return "event"
    if "20d" in raw or "20-day" in raw or "20 day" in raw:
        return "20d"
    if "30d" in raw or "30-day" in raw or "30 day" in raw:
        return "30d"
    if "monthly" in raw:
        return "monthly"
    return "daily"


def _sizing_trace(before: pd.DataFrame, after: pd.DataFrame, blocked: set[str], allocation: float) -> pd.DataFrame:
    """Keep validated same-day intents separate from observations and risk-projected orders."""
    keys = ["strategy_id", "strategy_version", "signal_date", "stock_code", "signal_instance"]
    columns = [*keys, "side", "score_raw", "score", "rank_pct", "target_weight", "hold_days",
               "entry_model", "known_at", "decision_at"]
    trace = before[columns].copy()
    trace["builder_order"] = range(len(trace))
    trace["sleeve_allocation"] = allocation
    sized = after[[*keys, "target_weight"]].rename(columns={"target_weight": "sized_target_weight"})
    trace = trace.merge(sized, on=keys, how="left", validate="one_to_one")
    trace["sizing_status"] = np.where(trace["sized_target_weight"].notna(), "kept", "removed_by_sizing")
    trace.loc[trace["stock_code"].astype(str).isin(blocked), "sizing_status"] = "recent_stop"
    return trace


def _zero_signal_diagnostic(
    observations: pd.DataFrame | None,
    trade_date: str,
    signal_expectation: str = "daily",
) -> str:
    """Explain an empty current-date result when a builder emits gate diagnostics."""
    expectation = str(signal_expectation).lower()
    current_date = pd.Timestamp(trade_date)
    if expectation == "weekly" and current_date.weekday() != 0:
        return "rebalance_not_due:weekly"
    # Day-of-month and period length cannot establish the actual calendar anchor.
    if observations is None or observations.empty or "trade_date" not in observations:
        return "no_current_trade_date_signal"
    current = observations.loc[
        pd.to_datetime(observations["trade_date"], errors="coerce").eq(pd.Timestamp(trade_date))
    ]
    if current.empty:
        return "no_current_trade_date_signal"
    row = current.iloc[-1]
    if pd.notna(row.get("rebalance_due")) and isinstance(row["rebalance_due"], (bool, np.bool_)):
        if not row["rebalance_due"]:
            return f"rebalance_not_due:{expectation}"
    if "gate_open" not in row or pd.isna(row["gate_open"]):
        return "no_current_trade_date_signal"
    failed_gates = [
        name for name, column in (
            ("limit_hot", "gate_limit_hot"),
            ("trend_recovery", "gate_trend_recovery"),
            ("pcr_below_mean", "gate_pcr_below_mean"),
        )
        if column in row and not bool(row[column])
    ]
    return (
        "industry_gate_closed:" + ",".join(failed_gates)
        if failed_gates else "industry_gate_open_no_executable_candidates"
    )


def _prior_open_holdings(
    book: Path,
    date: str,
    states: dict[str, str],
    capital_base_cny: float,
) -> pd.DataFrame:
    """Load live active holdings carried into ``date`` from the latest prior session."""
    target = pd.Timestamp(date)
    sessions = list(reversed(_verified_committed_sessions(book)))
    for session in sessions:
        try:
            session_date = pd.Timestamp(session.name.removeprefix("trade_date="))
        except ValueError:
            continue
        if session_date >= target:
            continue
        path = session / "holdings.parquet"
        if not path.is_file():
            continue
        frame = pd.read_parquet(path)
        if frame.empty or "stock_code" not in frame.columns or "weight" not in frame.columns:
            return pd.DataFrame()
        out = frame.copy()
        if "run_state" not in out.columns and "strategy_id" in out.columns:
            out["run_state"] = out["strategy_id"].map(states).fillna("ACTIVE")
        if "run_state" in out.columns:
            out = out[out["run_state"].ne("SHADOW")].copy()
        if "exit_date" in out.columns:
            exit_ts = pd.to_datetime(out["exit_date"], errors="coerce")
            out = out[exit_ts.isna() | exit_ts.gt(target)].copy()
        if out.empty:
            return pd.DataFrame()
        sleeve_ratio = (
            pd.to_numeric(out.get("capital_base_cny", capital_base_cny), errors="coerce").fillna(0.0)
            / float(capital_base_cny)
            if capital_base_cny > 0 else 0.0
        )
        out["portfolio_weight"] = pd.to_numeric(out["weight"], errors="coerce").fillna(0.0) * sleeve_ratio
        return out[out["portfolio_weight"] > 1e-12].copy()
    return pd.DataFrame()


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
    history_start: str | None = None,
    prior_open_holdings: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Turn yesterday's persisted orders into today's simulated fills via netted delta sizing."""
    if pending.empty:
        return pd.DataFrame()
    spec_by_id = {spec.strategy_id: spec for spec in specs}
    scoped = pending[pending["strategy_id"].isin(spec_by_id)].copy()
    if scoped.empty:
        return pd.DataFrame()

    # Separate active portfolio orders (netted at account level) from any
    # standalone SHADOW orders (which never share capital with the live book).
    is_shadow = scoped["strategy_id"].map(lambda sid: states.get(str(sid), "ACTIVE") == "SHADOW")
    if "portfolio_weight" in scoped.columns:
        pw_num = pd.to_numeric(scoped["portfolio_weight"], errors="coerce").fillna(0.0)
        action_is_sell = (
            scoped["action"].astype(str).str.strip().str.upper().eq("SELL")
            if "action" in scoped.columns
            else pd.Series(False, index=scoped.index)
        )
        liq_flag = (
            scoped["liquidate"].map(lambda v: bool(v) if pd.notna(v) else False).astype(bool)
            if "liquidate" in scoped.columns
            else pd.Series(False, index=scoped.index)
        )
        is_cutover_liq = action_is_sell | liq_flag
        is_shadow = is_shadow & (~is_cutover_liq | pw_num.le(1e-12))
    active_orders = scoped[~is_shadow].copy()
    shadow_orders = scoped[is_shadow].copy()

    fills: list[pd.DataFrame] = []
    if not active_orders.empty:
        if "entry_model" not in active_orders.columns:
            active_orders["entry_model"] = active_orders["strategy_id"].map(
                lambda sid: spec_by_id[str(sid)].entry_model
            )
        else:
            active_orders["entry_model"] = active_orders["entry_model"].fillna(
                active_orders["strategy_id"].map(lambda sid: spec_by_id[str(sid)].entry_model)
            )
        min_signal = pd.to_datetime(active_orders["signal_date"]).min()
        price_start_ts = min_signal - pd.Timedelta(days=45)
        if history_start:
            price_start_ts = max(price_start_ts, pd.Timestamp(history_start))
        prices = _prices(provider, active_orders, str(price_start_ts.date()), date)
        calendar = _execution_calendar(provider, str(min_signal.date()), date)
        for entry_model, model_orders in active_orders.groupby("entry_model", sort=True):
            exec_cfg = _paper_execution_config(
                config, cost=cost, capital_base_cny=capital_base_cny,
                min_amount_cny=min_amount_cny, max_open_gap=max_open_gap,
                participation_rate=participation_rate, entry_model=str(entry_model),
                paper_slippage_bps=paper_slippage_bps,
            )
            settled = settle_netted_delta_orders(
                model_orders,
                prices,
                calendar,
                exec_cfg,
                sleeve_weights=weights,
                states=states,
                prior_open_holdings=prior_open_holdings,
                total_capital_base_cny=capital_base_cny,
                paper_slippage_bps=paper_slippage_bps,
                settle_date=date,
                apply_paper_fill_price_fn=_apply_paper_fill_price,
            )
            if not settled.empty:
                fills.append(settled)

    if not shadow_orders.empty:
        for spec in specs:
            orders = shadow_orders[shadow_orders["strategy_id"].eq(spec.strategy_id)].copy()
            if orders.empty:
                continue
            entry_model = str(orders.get("entry_model", pd.Series([spec.entry_model])).iloc[0])
            min_signal = pd.to_datetime(orders["signal_date"]).min()
            price_start_ts = min_signal - pd.Timedelta(days=45)
            if history_start:
                price_start_ts = max(price_start_ts, pd.Timestamp(history_start))
            prices = _prices(provider, orders, str(price_start_ts.date()), date)
            calendar = _execution_calendar(provider, str(min_signal.date()), date)
            executions = apply_execution(orders, prices, _paper_execution_config(
                config, cost=cost, capital_base_cny=capital_base_cny,
                min_amount_cny=min_amount_cny, max_open_gap=max_open_gap,
                participation_rate=participation_rate, entry_model=entry_model,
                paper_slippage_bps=paper_slippage_bps,
            ), calendar=calendar)
            executions = _apply_paper_fill_price(executions, paper_slippage_bps)
            executions["scheduled_entry_date"] = pd.Timestamp(date)
            executions["paper_status"] = executions["can_enter"].map({True: "SIMULATED", False: "REJECTED"})
            executions["paper_slippage_bps"] = paper_slippage_bps
            fills.append(executions)
    return pd.concat(fills, ignore_index=True) if fills else pd.DataFrame()


def _write_rollup(book: Path, *, run_id: str, strategies: list[str]) -> None:
    """Rebuild book-level logs only from immutable session artifacts."""
    from .evidence import session_receipt

    sessions = _verified_committed_sessions(book)
    write_json(book / "forward_eligibility.json", {
        "schema": "forward-eligibility/v1",
        "sessions": [session_receipt(s) for s in sessions],
    })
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
        atomic_write_parquet(output, book / target)
    health_path = book / "paper_data_health.parquet"
    health = pd.read_parquet(health_path) if health_path.exists() else pd.DataFrame()

    # ── Paper vs model deviation attribution ──
    pnl_path = book / "paper_daily_pnl.parquet"
    fills_path = book / "paper_fill_log.parquet"
    if pnl_path.exists() and fills_path.exists():
        paper_pnl_agg = pd.read_parquet(pnl_path)
        fills_agg = pd.read_parquet(fills_path)
        if not paper_pnl_agg.empty:
            from .reconcile import paper_deviation_attribution
            attribution = paper_deviation_attribution(paper_pnl_agg, paper_fills=fills_agg)
            if not attribution.empty:
                atomic_write_csv(attribution, book / "paper_vs_backtest_attribution.csv")

    summary = {
        "session_count": len(sessions),
        "last_trade_date": sessions[-1].name.removeprefix("trade_date=") if sessions else None,
        "blocked_rows": int(health.status.eq("BLOCK").sum()) if not health.empty and "status" in health else 0,
    }
    atomic_write_csv(pd.DataFrame([summary]), book / "paper_rollup_summary.csv")
    manifest = {
        "schema_version": "paper_book/1.0",
        "run_id": run_id,
        "mode": "forward_shadow_paper",
        "strategies": [{"strategy_id": strategy_id} for strategy_id in strategies],
        "summary": summary,
        "artifacts": {},
    }
    # The HTML reads this manifest. Seal it in two passes so the final
    # artifact index covers the report bytes generated from the same payload.
    write_json(book / "manifest.json", manifest)
    generate_paper_book_report(book, run_id=run_id)
    manifest["artifacts"] = _artifact_hashes(book)
    write_json(book / "manifest.json", manifest)


def paper_preflight(
    root: Path,
    project_root: Path,
    strategy_ids: list[str] | None,
    trade_date: str,
    weights_text: str | None = None,
    profile_path: Path | None = None,
    config: RunConfig | None = None,
    require_release: bool = False,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
) -> pd.DataFrame:
    """Return the per-strategy current-day data gate without writing a book."""
    specs = resolve_registry(project_root, strategy_ids)
    base_config, config, preflight_weights, cards, _, _, effective_profile, preflight_release = _paper_context(
        project_root, specs, weights_text, profile_path, config,
        portfolio_release_path=portfolio_release_path, as_of=trade_date,
    )
    provider = local_provider_from_config(root, project_root, config.data)
    date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
    health = _source_health(provider, cards, date)
    if health.empty and preflight_release is not None:
        health = pd.DataFrame([{
            "strategy_id": "__portfolio_cash__",
            "status": "READY",
            "reason": "cash_only_release",
        }])
    health = health.copy()
    required_ids = {sid for sid, weight in preflight_weights.items() if weight > 1e-9} | {
        "__universe__", "__daily_release__",
    }
    health["portfolio_required"] = health["strategy_id"].isin(required_ids)
    if preflight_release is not None and not any(weight > 1e-9 for weight in preflight_weights.values()):
        health.loc[:, "portfolio_required"] = True
    approval_error = None
    if require_release and preflight_release is not None:
        if portfolio_approval_path is None:
            approval_error = "portfolio_release_approval_missing"
        else:
            try:
                load_portfolio_approval(portfolio_approval_path, preflight_release)
            except ValueError as exc:
                approval_error = f"portfolio_release_approval_invalid:{exc}"
    if approval_error:
        health.loc[health["portfolio_required"], "status"] = "BLOCK"
        health.loc[health["portfolio_required"], "reason"] = approval_error
    if require_release:
        identity_sha = _runtime_identity(base_config, effective_profile)
        release_hash, release = release_manifest(
            data_release_root(project_root), date, identity_sha,
        )
        health = health.copy()
        health["release_id"] = release_hash
        identity_match = bool(
            release and release.get("config_sha256", release.get("profile_sha256")) == identity_sha
        )
        if not release_hash or not release or release.get("status") != "DATA_READY" or not identity_match:
            health.loc[:, "status"] = "BLOCK"
            health.loc[:, "reason"] = "data_release_missing_not_ready_or_profile_mismatch"
    return health


def _small_cap_config_payload(cfg: SmallCapConfig) -> dict[str, object]:
    return {
        "capital_cny": cfg.capital_cny,
        "max_positions": cfg.max_positions,
        "max_price_cny": cfg.max_price_cny,
        "min_adv_cny": cfg.min_adv_cny,
        "max_industry_weight": cfg.max_industry_weight,
        "buffer_multiplier": cfg.buffer_multiplier,
        "no_trade_band_pct": cfg.no_trade_band_pct,
        "lot_size": cfg.lot_size,
        "commission_rate": cfg.commission_rate,
        "min_commission_cny": cfg.min_commission_cny,
        "sell_stamp_duty_rate": cfg.sell_stamp_duty_rate,
        "cash_sweep_symbol": cfg.cash_sweep_symbol,
        "cash_sweep_min_cny": cfg.cash_sweep_min_cny,
    }


def _prior_small_cap_holdings(book: Path, date: str) -> dict[str, int]:
    """Load target shares from the latest committed session's small-cap plan before ``date``."""
    target = pd.Timestamp(date)
    for session in reversed(_verified_committed_sessions(book)):
        try:
            session_date = pd.Timestamp(session.name.removeprefix("trade_date="))
        except ValueError:
            continue
        if session_date >= target:
            continue
        path = session / "small_cap_targets.parquet"
        if not path.is_file():
            continue
        frame = pd.read_parquet(path)
        if frame.empty or not {"stock_code", "target_shares"}.issubset(frame.columns):
            return {}
        shares = pd.to_numeric(frame["target_shares"], errors="coerce").replace([np.inf, -np.inf], np.nan).fillna(0)
        return {
            str(code): int(round(sh))
            for code, sh in zip(frame["stock_code"].astype(str), shares)
            if np.isfinite(sh) and sh > 0
        }
    return {}


@contextlib.contextmanager
def _paper_book_lock(output_root: Path):
    """Exclusive non-blocking process lock per paper book to prevent concurrent ledger races."""
    output_root.mkdir(parents=True, exist_ok=True)
    lock_path = output_root / ".paper.lock"
    fh = lock_path.open("a+", encoding="utf-8")
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"paper book is already locked by another process: {output_root}") from exc
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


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
    config: RunConfig | None = None,
    config_id: str | None = None,
    book_kind: str = "REHEARSAL",
    regime_check_dir: Path | None = None,
    activation_policy_path: Path | None = None,
    activation_policy: dict | None = None,
    portfolio_release_path: Path | None = None,
    portfolio_approval_path: Path | None = None,
    account_execution: bool = False,
    require_data_release: bool = False,
    code_revision: str | None = None,
    min_active_fill_ratio: float | None = None,
    max_active_lot_too_small_ratio: float | None = None,
    small_cap_config: SmallCapConfig | None = None,
) -> Path:
    """Append one deterministic paper session.

    Signal construction is replayed from a fixed history start so rolling
    features do not depend on how many times the command has been called.
    The persisted session is immutable and duplicate date/config hashes are
    idempotent.
    """
    run_id = validate_run_id(run_id)
    with _paper_book_lock(output_root):
        effective_strategy_ids = (
            [row.strategy_id for row in config.allocations if row.enabled]
            if strategy_ids is None and config is not None
            else strategy_ids
        )
        specs = resolve_registry(project_root, effective_strategy_ids)
        spear_rehearsal = (
            book_kind.upper() == "REHEARSAL" and account_execution
            and config is not None and config.run_id == config_id == run_id == spear.PROFILE
            and portfolio_release_path is None
        )
        base_config, config, weights, cards, configured_entry_model, states, resolved_profile, portfolio_release = _paper_context(
            project_root, specs, weights_text, profile_path, config, portfolio_release_path, trade_date,
            spear_rehearsal=spear_rehearsal,
        )
        portfolio_approval: PortfolioApproval | None = None
        if portfolio_approval_path is not None:
            if portfolio_release is None:
                raise ValueError("Portfolio approval requires a Portfolio Release")
            portfolio_approval = load_portfolio_approval(portfolio_approval_path, portfolio_release)
        if portfolio_release is not None and portfolio_approval is None:
            raise RuntimeError("Portfolio Release execution requires a human approval receipt")
        provider = local_provider_from_config(root, project_root, config.data)
        date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
        root_out = output_root / run_id
        frozen_roster_ids = [row.strategy_id for row in base_config.allocations if row.enabled]
        book_contract = require_book(
            root_out, project_root=project_root, profile_path=resolved_profile,
            config=base_config if resolved_profile is None else None,
            strategy_ids=frozen_roster_ids, require_forward=book_kind.upper() == "FORWARD",
            activation_policy_path=activation_policy_path, activation_policy=activation_policy,
            portfolio_release_path=portfolio_release_path,
            portfolio_approval_path=portfolio_approval_path,
            as_of=date,
        )
        # Do this before state repair, pending settlement, NAV chaining, or
        # rollups.  No prior session may influence a new day until its complete
        # artifact set has been verified against its immutable manifest.
        _verified_committed_sessions(root_out)
        frozen_history_start = book_contract.get("history_start") if book_contract else None
        if book_kind.upper() == "FORWARD":
            if not frozen_history_start:
                raise RuntimeError("forward paper book does not freeze history_start; start a new book")
            if str(frozen_history_start)[:10] != str(history_start)[:10]:
                raise RuntimeError("paper history_start changed after book freeze; start a new book")
            execution_contract: dict[str, Any] = {
                "one_way_cost": cost,
                "paper_slippage_bps": paper_slippage_bps,
                "capital_base_cny": capital_base_cny,
                "min_amount_cny": min_amount_cny,
                "max_open_gap": max_open_gap,
                "participation_rate": participation_rate,
            }
            frozen_contract = book_contract.get("execution_contract") or {}
            if (
                min_active_fill_ratio is not None
                or max_active_lot_too_small_ratio is not None
                or "min_active_fill_ratio" in frozen_contract
                or "max_active_lot_too_small_ratio" in frozen_contract
            ):
                execution_contract["min_active_fill_ratio"] = min_active_fill_ratio
                execution_contract["max_active_lot_too_small_ratio"] = max_active_lot_too_small_ratio
            if book_contract.get("execution_contract") != execution_contract:
                raise RuntimeError("paper execution contract changed after book freeze; start a new book")
        session_final = root_out / "sessions" / f"trade_date={date}"
        root_out.mkdir(parents=True, exist_ok=True)
        state = root_out / "state.json"
        if state.exists():
            try:
                previous_state_payload = json.loads(state.read_text(encoding="utf-8"))
                if not isinstance(previous_state_payload, dict):
                    raise ValueError("paper state payload must be a JSON object")
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                latest = _latest_committed_session(root_out)
                if latest is None:
                    raise RuntimeError("paper state is invalid and no committed session can repair it") from exc
                _ensure_state_from_session(root_out, latest)
                repaired_state = json.loads(state.read_text(encoding="utf-8"))
                if not isinstance(repaired_state, dict):
                    raise RuntimeError("repaired paper state payload is invalid") from exc
                previous_state_payload = repaired_state
            previous_date_text = previous_state_payload.get("last_trade_date")
            previous_date = pd.Timestamp(previous_date_text)
            if previous_date > pd.Timestamp(date):
                raise ValueError(f"paper trade_date moves backwards: {date} < {previous_date.date()}")
            missing_sessions = _missing_open_sessions(provider, str(previous_date_text), date)
            if missing_sessions:
                raise ValueError(
                    "paper trade_date skips required exchange sessions: " + ",".join(missing_sessions)
                )
        runtime_identity = _runtime_identity(base_config, resolved_profile)
        release_hash, release = release_manifest(data_release_root(project_root), date, runtime_identity)
        regime_check_dir = regime_check_dir.expanduser().resolve() if regime_check_dir else None
        regime_manifest = regime_check_dir / "manifest.json" if regime_check_dir else None
        regime_payload = {}
        if regime_manifest is not None and not regime_manifest.exists():
            raise RuntimeError(f"regime check manifest is missing: {regime_manifest}")
        if regime_manifest:
            try:
                regime_payload = json.loads(regime_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"regime check manifest is invalid: {regime_manifest}") from exc
            if not isinstance(regime_payload, dict):
                raise RuntimeError(f"regime check manifest is invalid: {regime_manifest}")
        regime_manifest_hash = sha256_file(regime_manifest) if regime_manifest else None
        if account_execution and (
            book_kind.upper() not in {"REHEARSAL", "FORWARD"} or not configured_entry_model or config.portfolio_risk.style_bucket_limits
        ):
            raise ValueError("net account execution requires a rehearsal book with one execution model and standard risk limits")
        if require_data_release:
            if not release or release.get("status") != "DATA_READY":
                raise RuntimeError(f"historical paper recovery requires the frozen DATA_READY release for {date}")
            created = pd.Timestamp(release.get("created_at"))
            if pd.isna(created) or created.tzinfo is None or created.tz_convert("Asia/Shanghai").date().isoformat() != date:
                raise RuntimeError(f"historical paper recovery requires same-day data evidence for {date}")
            mismatches = _release_read_set_mismatches(project_root, runtime_identity, date, provider, release)
            if mismatches:
                raise RuntimeError(f"historical paper recovery cannot verify source files for {date}: {mismatches[:5]}")
        if book_kind.upper() == "FORWARD":
            if regime_payload.get("status") == "BLOCK":
                raise RuntimeError("forward paper refuses a BLOCK regime data-health result")
            if not release_hash or not release or release.get("status") != "DATA_READY":
                raise RuntimeError("forward paper requires a DATA_READY release for the signal date")
            read_set_mismatches = _release_read_set_mismatches(
                project_root, runtime_identity, date, provider, release,
            )
            if read_set_mismatches:
                raise RuntimeError("forward paper data release content lock failed: " + ";".join(read_set_mismatches[:10]))
            first_eligible = book_contract.get("first_eligible_trade_date")
            if first_eligible and date < str(first_eligible)[:10]:
                raise RuntimeError("forward session predates the frozen book cutover")
        # Preflight is a hard gate.  Do not create a session staging directory,
        # build signals, or write paper artifacts when any required source is
        # blocked.  The caller can use ``paper_preflight`` to persist the
        # diagnostic health board separately.
        health = _source_health(provider, cards, date)
        allocated_ids = {sid for sid, weight in weights.items() if weight > 1e-9}
        required_health_ids = allocated_ids | {"__universe__", "__daily_release__"}
        blocking_health = health[
            health["strategy_id"].isin(required_health_ids) & health["status"].eq("BLOCK")
        ] if not health.empty else health
        if not blocking_health.empty:
            reasons = ";".join(
                blocking_health["reason"].astype(str).drop_duplicates().tolist()
            )
            raise RuntimeError(f"allocated strategy preflight BLOCKED: {reasons or 'required source is blocked'}")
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
            "runtime_config_sha256": book_contract.get("config_sha256", book_contract.get("profile_sha256")),
            "profile_sha256": book_contract.get("profile_sha256"), "book_kind": book_kind.upper(),
            "data_release_id": release_hash,
            "regime_check_manifest_sha256": regime_manifest_hash,
            "regime_health_status": regime_payload.get("status"),
            "activation_application": "OBSERVE_ONLY",
            **({"account_execution": "netted_shares_v1"} if account_execution else {}),
            **({"small_cap_adapter": _small_cap_config_payload(small_cap_config)} if small_cap_config is not None else {}),
            "activation_policy_sha256": (
                hashlib.sha256(json.dumps(activation_policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                if activation_policy is not None else sha256_file(activation_policy_path.resolve()) if activation_policy_path else None
            ),
            "portfolio_release_id": portfolio_release.portfolio_release_id if portfolio_release else None,
            "portfolio_release_sha256": portfolio_release.file_sha256 if portfolio_release else None,
            "portfolio_decision_sha256": portfolio_release.decision_sha256 if portfolio_release else None,
            "portfolio_policy_sha256": portfolio_release.policy_sha256 if portfolio_release else None,
            "portfolio_approval_sha256": portfolio_approval.file_sha256 if portfolio_approval else None,
            "portfolio_risk": {
                "max_total_weight": config.portfolio_risk.max_total_weight,
                "max_single_name_weight": config.portfolio_risk.max_single_name_weight,
                "max_industry_weight": config.portfolio_risk.max_industry_weight,
                **(
                    {
                        "style_bucket_limits": [
                            {
                                "bucket_id": item.bucket_id,
                                "metric": item.metric,
                                "operator": item.operator,
                                "threshold": item.threshold,
                                "max_weight": item.max_weight,
                            }
                            for item in config.portfolio_risk.style_bucket_limits
                        ]
                    }
                    if config.portfolio_risk.style_bucket_limits
                    else {}
                ),
            },
        }
        if spear_rehearsal:
            config_payload["rehearsal_sleeve_caps"] = spear.CAPS
        config_hash = hashlib.sha256(json.dumps(config_payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
        computation_contract = {
            "runtime_config_sha256": book_contract.get("config_sha256", book_contract.get("profile_sha256")),
            "profile_sha256": book_contract.get("profile_sha256"),
            "computation_source_sha256": book_contract.get("computation_source_sha256"),
            "history_start": history_start,
            "book_kind": book_kind.upper(),
            "data_release_id": release_hash,
            "portfolio_release_id": portfolio_release.portfolio_release_id if portfolio_release else None,
            "portfolio_decision_sha256": portfolio_release.decision_sha256 if portfolio_release else None,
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
            json.dumps(computation_contract, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        existing_manifest = session_final / "manifest.json"
        if existing_manifest.exists():
            try:
                existing = json.loads(existing_manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"paper session manifest is invalid: {session_final}") from exc
            if not isinstance(existing, dict):
                raise RuntimeError(f"paper session manifest is invalid: {session_final}")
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
            stamp = datetime.now(SHANGHAI_TZ).strftime("%Y%m%dT%H%M%S%f")
            session_final.replace(interrupted / f"{session_final.name}.{stamp}")
        staging_root = root_out / "sessions" / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(SHANGHAI_TZ).strftime("%Y%m%dT%H%M%S%f")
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
                    from short_alpha_admission.infrastructure.files import atomic_copy_file
                    atomic_copy_file(source, session / target_name)
        signal_frames: list[pd.DataFrame] = []
        sizing_frames: list[pd.DataFrame] = []
        order_frames: list[pd.DataFrame] = []
        fill_frames: list[pd.DataFrame] = []
        pnl_frames: list[pd.DataFrame] = []
        holding_frames: list[pd.DataFrame] = []
        research_signal_frames: list[pd.DataFrame] = []
        research_observation_frames: list[pd.DataFrame] = []
        atomic_write_parquet(health, session / "data_health.parquet")
        blocked = set(health.loc[health.status.eq("BLOCK"), "strategy_id"].unique()) if not health.empty else set()
        card_by_strategy = {spec.strategy_id: card for spec, card in zip(specs, cards)}
        prior_incumbents, recent_stopped_pairs, recorded_shadow_dates = _prior_account_context(root_out)
        strategy_status: list[dict[str, object]] = []
        # Size the base after the pulse targets have passed sparse and lot filters.
        # Keep the original profile weights unchanged in the configuration hash.
        build_order = specs
        if spear_rehearsal:
            weights = {**weights, **spear.PULSES}
            build_order = sorted(specs, key=lambda spec: spec.strategy_id == spear.BASE)
        for spec in build_order:
            if spear_rehearsal and spec.strategy_id == spear.BASE:
                weights[spear.BASE] = spear.base_budget(signal_frames)
            run_state = states.get(spec.strategy_id, "ACTIVE")
            card = card_by_strategy[spec.strategy_id]
            signal_expectation = _signal_expectation(spec, card)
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
            except ModuleNotFoundError:
                raise
            except Exception as exc:
                detail = " ".join(str(exc).split())
                if len(detail) > 500:
                    detail = detail[:497] + "..."
                strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "FAILED",
                                        "reason": f"builder_error:{type(exc).__name__}:{detail}",
                                        "history_signal_count": 0, "current_signal_count": 0,
                                        "planned_order_count": 0, "zero_signal_reason_code": "builder_error"})
                continue
            evaluation_mode = str(spec.metadata.get("evaluation_mode", "portfolio_candidate"))
            rehearsal_profiles = spec.metadata.get("rehearsal_profiles", ())
            if (
                evaluation_mode == "factor_research"
                and book_kind.upper() == "REHEARSAL"
                and account_execution and run_state == "ACTIVE"
                and portfolio_release is None
                and config.run_id == config_id
                and isinstance(rehearsal_profiles, (list, tuple, set, frozenset))
                and config_id in rehearsal_profiles
            ):
                evaluation_mode = "portfolio_candidate"
            if not signals_all.empty:
                _validate_builder_contract(signals_all, spec)
            if observations is not None and not observations.empty:
                current_observations = observations.copy()
                if "trade_date" in current_observations:
                    current_observations = current_observations[
                        pd.to_datetime(current_observations["trade_date"], errors="coerce").eq(pd.Timestamp(date))
                    ]
                if not current_observations.empty:
                    current_observations["evaluation_mode"] = evaluation_mode
                    research_observation_frames.append(current_observations)
            card_zero_weight = card.max_portfolio_weight is not None and card.max_portfolio_weight <= 1e-9
            observation_only = (
                run_state == "SHADOW"
                or evaluation_mode == "factor_research"
                or card_zero_weight
            )
            if observation_only:
                current_research = pd.DataFrame()
                if not signals_all.empty:
                    signals_all = signals_all.copy()
                    validate_signals(signals_all)
                    pit_violations = validate_known_at(signals_all)
                    if not pit_violations.empty and (pit_violations["severity"] == "ERROR").any():
                        rules = ",".join(sorted(pit_violations["rule_id"].astype(str).unique()))
                        raise RuntimeError(f"PIT violation in paper signals for {spec.strategy_id}: {rules}")
                    current_research = signals_all[signals_all["signal_date"].eq(pd.Timestamp(date))].copy()
                    if not current_research.empty:
                        current_research["evaluation_mode"] = evaluation_mode
                        research_signal_frames.append(current_research)
                    else:
                        # For periodic (weekly/monthly) SHADOW strategies on a mid-cycle start,
                        # persist the latest active in-window rebalance batch once so the virtual
                        # shadow ledger immediately tracks its live holding period.
                        eligible_hist = signals_all[signals_all["signal_date"].le(pd.Timestamp(date))]
                        if not eligible_hist.empty:
                            latest_sig_dt = pd.Timestamp(eligible_hist["signal_date"].max())
                            lookback_lim = pd.Timedelta(days=max(int(spec.hold_days) * 2, 35))
                            latest_iso = latest_sig_dt.date().isoformat()
                            if (
                                (pd.Timestamp(date) - latest_sig_dt) <= lookback_lim
                                and (spec.strategy_id, latest_iso) not in recorded_shadow_dates
                            ):
                                carried = eligible_hist[eligible_hist["signal_date"].eq(latest_sig_dt)].copy()
                                carried["evaluation_mode"] = evaluation_mode
                                research_signal_frames.append(carried)
                reason = (
                    "zero_allocation_observation"
                    if run_state == "SHADOW"
                    else "card_max_portfolio_weight_zero"
                    if card_zero_weight
                    else "observation_mode_no_paper_orders"
                )
                strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state,
                                        "status": "OBSERVATION_ONLY", "reason": reason,
                                        "history_signal_count": int(len(signals_all)),
                                        "current_signal_count": int(len(current_research)),
                                        "planned_order_count": 0, "zero_signal_reason_code": "observation_only"})
                continue
            if signals_all.empty:
                diagnostic_reason = _zero_signal_diagnostic(observations, date, signal_expectation)
                if diagnostic_reason == "no_current_trade_date_signal":
                    diagnostic_reason = "builder_generated_no_signals"
                strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "NO_SIGNAL",
                                        "reason": diagnostic_reason, "history_signal_count": 0,
                                        "current_signal_count": 0, "planned_order_count": 0,
                                        "zero_signal_reason_code": diagnostic_reason})
                continue
            entry_model = configured_entry_model or spec.entry_model
            signals_all = signals_all.copy()
            signals_all["entry_model"] = entry_model
            signals_all["run_state"] = run_state
            validate_signals(signals_all)
            pit_violations = validate_known_at(signals_all)
            if not pit_violations.empty and (pit_violations["severity"] == "ERROR").any():
                rules = ",".join(sorted(pit_violations["rule_id"].astype(str).unique()))
                raise RuntimeError(f"PIT violation in paper signals for {spec.strategy_id}: {rules}")
            current_signals = signals_all[signals_all["signal_date"].eq(pd.Timestamp(date))].copy()
            if account_execution and not current_signals["side"].eq("long").all():
                raise ValueError("net account execution requires long-only signals")
            history_signal_count = int(len(signals_all))
            before_sizing = current_signals.copy() if run_state == "ACTIVE" else None
            blocked_codes: set[str] = set()
            if run_state == "ACTIVE" and recent_stopped_pairs and not current_signals.empty:
                blocked_codes = {code for _, code in recent_stopped_pairs}
                if blocked_codes:
                    current_signals = current_signals[
                        ~current_signals["stock_code"].astype(str).isin(blocked_codes)
                    ].copy()
            if current_signals.empty:
                if before_sizing is not None and not before_sizing.empty:
                    sizing_frames.append(_sizing_trace(before_sizing, current_signals, blocked_codes, float(weights[spec.strategy_id])))
                    diagnostic_reason = "recent_stop"
                else:
                    diagnostic_reason = _zero_signal_diagnostic(observations, date, signal_expectation)
                strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "NO_SIGNAL",
                                        "reason": diagnostic_reason, "history_signal_count": history_signal_count,
                                        "current_signal_count": 0, "planned_order_count": 0,
                                        "zero_signal_reason_code": diagnostic_reason})
                continue
            if run_state == "SHADOW":
                sizing_frames.append(_sizing_trace(current_signals, current_signals, set(), 0.0))
            if run_state == "ACTIVE":
                current_signals = cap_sparse_sleeve_weights(
                    current_signals,
                    sleeve_allocation=float(weights[spec.strategy_id]),
                    top_n=card_top_n(card),
                    max_single_stock_weight=config.portfolio_risk.max_single_name_weight,
                )
                min_pos_cny = config.portfolio_risk.min_position_notional_cny
                if min_pos_cny is not None and float(min_pos_cny) > 0.0 and not current_signals.empty:
                    sleeve_budget_cny = float(capital_base_cny) * float(weights[spec.strategy_id])
                    max_single_cny = float(capital_base_cny) * float(config.portfolio_risk.max_single_name_weight)
                    try:
                        sig_prices = provider.read(
                            "stock_daily",
                            DataRequest.build(
                                start=date,
                                end=date,
                                stock_codes=sorted(current_signals["stock_code"].dropna().astype(str).unique().tolist()),
                            ),
                        )
                    except Exception as exc:
                        logging.getLogger(__name__).warning("paper sizing signal price read failed (%s): %s", type(exc).__name__, exc)
                        sig_prices = None
                    try:
                        if "industry" not in current_signals.columns:
                            ind_in = current_signals[["signal_date", "stock_code"]].rename(
                                columns={"signal_date": "trade_date"}
                            )
                            ind_out = attach_pit_industry(ind_in, provider)
                            if "industry" in ind_out.columns and len(ind_out) == len(current_signals):
                                current_signals = current_signals.copy()
                                current_signals["industry"] = ind_out["industry"].to_numpy()
                    except Exception as exc:
                        logging.getLogger(__name__).warning("paper sizing industry enrichment failed (%s): %s", type(exc).__name__, exc)
                    current_signals = concentrate_signals_for_capital(
                        current_signals,
                        sleeve_budget_cny=sleeve_budget_cny,
                        min_position_notional_cny=float(min_pos_cny),
                        reference_prices=sig_prices,
                        max_single_stock_notional_cny=max_single_cny,
                        incumbent_codes=prior_incumbents.get(spec.strategy_id, set()),
                    )
                sizing_frames.append(_sizing_trace(before_sizing, current_signals, blocked_codes, float(weights[spec.strategy_id])))
                if current_signals.empty:
                    strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "NO_SIGNAL",
                                            "reason": "removed_by_sizing", "history_signal_count": history_signal_count,
                                            "current_signal_count": 0, "planned_order_count": 0,
                                            "zero_signal_reason_code": "removed_by_sizing"})
                    continue
            card_exec = card.raw.get("execution", {}) or {}
            raw_sl = card_exec.get("stop_loss_pct")
            raw_ts = card_exec.get("trailing_stop_pct")
            current_signals["stop_loss_pct"] = (
                float(raw_sl) if raw_sl is not None else float(config.primary.stop_loss_pct)
            )
            current_signals["trailing_stop_pct"] = (
                float(raw_ts) if raw_ts is not None else float(config.primary.trailing_stop_pct)
            )
            current_signals["portfolio_weight"] = weights[spec.strategy_id] if run_state == "ACTIVE" else 0.0
            current_signals["paper_status"] = "PENDING_T_PLUS_1"
            current_signals["planned_entry_date"] = _next_trade_date(provider, pd.Timestamp(date))
            current_signals = _attach_tranche_ids(current_signals)
            strategy_status.append({"strategy_id": spec.strategy_id, "run_state": run_state, "status": "READY", "reason": "",
                                    "history_signal_count": history_signal_count,
                                    "current_signal_count": int(len(current_signals)),
                                    "planned_order_count": int(len(current_signals)),
                                    "zero_signal_reason_code": ""})
            signal_frames.append(current_signals)
            order_frames.append(current_signals.copy())

        # Settlement deliberately reads yesterday's persisted orders.  It never
        # rebuilds historical signals with today's code or data.  Run settlement
        # and mark-to-market accounting before account risk projection so live
        # carry-over positions are known before sizing today's netted delta book.
        account_snapshot: dict[str, Any] | None = None
        if account_execution:
            previous = _latest_committed_session(root_out)
            cash = capital_base_cny
            prior = pd.DataFrame()
            if previous is not None:
                previous_pnl = pd.read_parquet(previous / "portfolio_daily_pnl.parquet")
                if "cash_cny" not in previous_pnl or len(previous_pnl) != 1:
                    raise RuntimeError("net account execution requires a fresh rehearsal book")
                cash = float(previous_pnl.iloc[0]["cash_cny"])
                prior = pd.read_parquet(previous / "holdings.parquet")
            net_plan = _pending_orders_for_date(root_out, date, "netted_orders.parquet")
            pending = _pending_orders_for_date(root_out, date)
            symbol_frames = [frame[["stock_code"]] for frame in (prior, net_plan) if not frame.empty]
            prices = pd.DataFrame()
            calendar = pd.DataFrame()
            if symbol_frames:
                signal_day = str(pd.Timestamp(net_plan["signal_date"].min()).date()) if not net_plan.empty else date
                price_start = max(pd.Timestamp(history_start), pd.Timestamp(signal_day) - pd.Timedelta(days=45))
                prices = _prices(provider, pd.concat(symbol_frames), str(price_start.date()), date)
                calendar = _execution_calendar(provider, signal_day, date)
            account_config = _paper_execution_config(
                config, cost=cost, capital_base_cny=capital_base_cny, min_amount_cny=min_amount_cny,
                max_open_gap=max_open_gap, participation_rate=participation_rate,
                entry_model=configured_entry_model, paper_slippage_bps=paper_slippage_bps,
            )
            open_portfolio_holdings, daily, account_fills, account_snapshot = settle_account(
                net_plan, pending, prior, prices, calendar, account_config, date=date, cash=cash,
                risk=config.portfolio_risk,
                sleeve_budgets=spear.settlement_budgets(pending) if spear_rehearsal else weights,
            )
            if not open_portfolio_holdings.empty:
                open_portfolio_holdings["run_state"] = open_portfolio_holdings["strategy_id"].map(states).fillna("DISABLED")
                open_portfolio_holdings["portfolio_weight"] = (
                    open_portfolio_holdings["filled_notional"] / account_snapshot["equity_cny"]
                )
                if config.portfolio_risk.max_industry_weight is not None:
                    open_portfolio_holdings = attach_pit_industry(
                        open_portfolio_holdings.drop(columns=["industry"], errors="ignore"), provider,
                    )
                if config.portfolio_risk.style_bucket_limits:
                    open_portfolio_holdings = attach_pit_style_metrics(
                        open_portfolio_holdings, provider, config.portfolio_risk.style_bucket_limits,
                    )
                holding_frames.append(open_portfolio_holdings)
            if not daily.empty:
                daily["run_state"] = daily["strategy_id"].map(states).fillna("DISABLED")
                pnl_frames.append(_chain_session_nav(root_out, daily, date))
            if not account_fills.empty:
                fill_frames.append(account_fills)
        else:
            prior_open_holdings = _prior_open_holdings(root_out, date, states, capital_base_cny)
            current_fills = _settle_pending_orders(
                provider, _pending_orders_for_date(root_out, date), specs, weights, states, config,
                date=date, cost=cost, paper_slippage_bps=paper_slippage_bps,
                capital_base_cny=capital_base_cny, min_amount_cny=min_amount_cny,
                max_open_gap=max_open_gap, participation_rate=participation_rate,
                history_start=history_start,
                prior_open_holdings=prior_open_holdings if not prior_open_holdings.empty else None,
            )
            if not current_fills.empty:
                fill_frames.append(current_fills)
            prior_fills = _prior_fills(root_out)
            fill_history = [frame for frame in [prior_fills, current_fills] if not frame.empty]
            all_fills = pd.concat(fill_history, ignore_index=True) if fill_history else pd.DataFrame()
            open_portfolio_holdings = pd.DataFrame()
            if not all_fills.empty:
                accounting_start = str(pd.to_datetime(all_fills["signal_date"]).min().date())
                prices = _prices(provider, all_fills, accounting_start, date)
                calendar = _execution_calendar(provider, accounting_start, date)
                entered_fills = all_fills[all_fills["can_enter"]].copy() if "can_enter" in all_fills.columns else all_fills.copy()
                daily, holdings = daily_pnl(
                    entered_fills, prices, cost=None,
                    max_exit_delay=config.max_exit_delay,
                    block_exit_limit_down=config.block_limit_locked,
                    block_exit_suspended=config.block_suspended,
                    calendar=calendar,
                )
                if not daily.empty and "trade_date" in daily.columns:
                    daily = daily[daily["trade_date"].eq(pd.Timestamp(date))].copy()
                else:
                    daily = pd.DataFrame()
                if not holdings.empty and "trade_date" in holdings.columns:
                    holdings = holdings[holdings["trade_date"].eq(pd.Timestamp(date))].copy()
                else:
                    holdings = pd.DataFrame()
                effective_held_weights: dict[str, float] = {}
                if not holdings.empty:
                    holdings["run_state"] = holdings["strategy_id"].map(states).fillna("ACTIVE")
                    if capital_base_cny > 0 and "capital_base_cny" in holdings.columns:
                        held_ratio = (
                            pd.to_numeric(holdings["capital_base_cny"], errors="coerce").fillna(0.0) / float(capital_base_cny)
                        )
                        for sid, grp in holdings.assign(_ratio=held_ratio).groupby("strategy_id"):
                            if states.get(str(sid)) != "SHADOW":
                                effective_held_weights[str(sid)] = float(grp["_ratio"].mean())
                    is_open_next = (
                        holdings["exit_date"].isna()
                        | pd.to_datetime(holdings["exit_date"], errors="coerce").gt(pd.Timestamp(date))
                    )
                    open_rows = holdings.loc[is_open_next & holdings["run_state"].ne("SHADOW")].copy()
                    if not open_rows.empty:
                        sleeve_ratio = (
                            pd.to_numeric(open_rows.get("capital_base_cny", capital_base_cny), errors="coerce").fillna(0.0)
                            / float(capital_base_cny)
                            if capital_base_cny > 0 else 0.0
                        )
                        open_rows["portfolio_weight"] = (
                            pd.to_numeric(open_rows["weight"], errors="coerce").fillna(0.0) * sleeve_ratio
                        )
                        open_rows = open_rows[open_rows["portfolio_weight"] > 1e-12].copy()
                        if not open_rows.empty:
                            if config.portfolio_risk.max_industry_weight is not None:
                                open_rows = attach_pit_industry(open_rows, provider)
                            if config.portfolio_risk.style_bucket_limits:
                                open_rows = attach_pit_style_metrics(
                                    open_rows, provider, config.portfolio_risk.style_bucket_limits
                                )
                            open_portfolio_holdings = open_rows
                daily = _annotate_daily_run_state(
                    daily, specs, states, weights, effective_weights=effective_held_weights,
                )
                if not daily.empty:
                    daily = _chain_session_nav(root_out, daily, date)
                    pnl_frames.append(daily)
                if not holdings.empty:
                    holding_frames.append(holdings)

        risk_projection = pd.DataFrame()
        portfolio_targets = pd.DataFrame()
        sc_source_targets = pd.DataFrame()
        netted_orders = pd.DataFrame()
        locked_unsellable_codes: set[str] = set()
        if signal_frames:
            merged_signals = pd.concat(signal_frames, ignore_index=True)
            if config.portfolio_risk.max_industry_weight is not None:
                saved_trade_date = merged_signals["trade_date"].copy() if "trade_date" in merged_signals.columns else None
                risk_input = merged_signals.drop(columns=["trade_date", "industry"], errors="ignore").rename(
                    columns={"signal_date": "trade_date"}
                )
                risk_input = attach_pit_industry(risk_input, provider)
                merged_signals = risk_input.rename(columns={"trade_date": "signal_date"})
                if saved_trade_date is not None:
                    merged_signals["trade_date"] = saved_trade_date
            if config.portfolio_risk.style_bucket_limits:
                saved_trade_date = merged_signals["trade_date"].copy() if "trade_date" in merged_signals.columns else None
                style_input = merged_signals.drop(columns=["trade_date"], errors="ignore").rename(
                    columns={"signal_date": "trade_date"}
                )
                style_input = attach_pit_style_metrics(
                    style_input, provider, config.portfolio_risk.style_bucket_limits
                )
                merged_signals = style_input.rename(columns={"trade_date": "signal_date"})
                if saved_trade_date is not None:
                    merged_signals["trade_date"] = saved_trade_date
            # Holdings from sleeves that are NOT actively signaling today (e.g.
            # winding-down de-allocated sleeves) still occupy account risk budget.
            # Sleeves actively emitting today's target book are rebalanced via netted
            # delta rather than stacked additively on top of prior holdings.
            active_signaling_sids = set(merged_signals["strategy_id"].astype(str).unique())
            carry_only_holdings = (
                open_portfolio_holdings[
                    ~open_portfolio_holdings["strategy_id"].astype(str).isin(active_signaling_sids)
                ].copy()
                if not open_portfolio_holdings.empty and "strategy_id" in open_portfolio_holdings.columns
                else pd.DataFrame()
            )
            if account_snapshot is not None and not open_portfolio_holdings.empty:
                if not account_fills.empty and {"action", "stock_code", "reject_reason"}.issubset(account_fills.columns):
                    locked_fills = account_fills[
                        account_fills["action"].eq("SELL")
                        & account_fills["reject_reason"].fillna("").astype(str).isin({"LIMIT_DOWN_LOCKED", "SUSPENDED"})
                    ]
                    locked_unsellable_codes.update(locked_fills["stock_code"].dropna().astype(str))
                due_codes = set(
                    open_portfolio_holdings.loc[open_portfolio_holdings["exit_due"].eq(True), "stock_code"]
                    .dropna().astype(str)
                )
                if due_codes and not prices.empty and "trade_date" in prices.columns:
                    today_bars = prices[
                        prices["trade_date"].eq(pd.Timestamp(date))
                        & prices["stock_code"].astype(str).isin(due_codes)
                    ]
                    for bar in today_bars.itertuples(index=False):
                        vol = safe_float(getattr(bar, "volume", 0.0), 0.0)
                        cl = float(getattr(bar, "close", np.nan))
                        dl = float(getattr(bar, "down_limit", np.nan))
                        if vol <= 0.0 or (np.isfinite(cl) and np.isfinite(dl) and dl > 0.0 and cl <= dl * 1.001):
                            locked_unsellable_codes.add(str(bar.stock_code))
                # Never allow any strategy to silently re-buy / INTERNAL_TRANSFER a stock
                # that just triggered STOP_LOSS or TRAILING_STOP at today's close.
                if "exit_reason" in open_portfolio_holdings.columns:
                    stopped_today = open_portfolio_holdings[
                        open_portfolio_holdings["exit_due"].eq(True)
                        & open_portfolio_holdings["exit_reason"].fillna("").astype(str).isin({"STOP_LOSS", "TRAILING_STOP"})
                    ]
                    if not stopped_today.empty:
                        stopped_codes = set(stopped_today["stock_code"].astype(str))
                        merged_signals.loc[
                            merged_signals["stock_code"].astype(str).isin(stopped_codes), "target_weight"
                        ] = 0.0
                # Unexpired or locked-unsellable positions occupy risk budget even when
                # their strategy emits a new signal. Only request incremental shares beyond them.
                keep_in_budget = (
                    ~open_portfolio_holdings["exit_due"]
                    | open_portfolio_holdings["stock_code"].astype(str).isin(locked_unsellable_codes)
                )
                carry_only_holdings = open_portfolio_holdings[keep_in_budget].copy()
                already_held = carry_only_holdings.groupby(["strategy_id", "stock_code"])["portfolio_weight"].sum()
                existing = pd.MultiIndex.from_frame(merged_signals[["strategy_id", "stock_code"]]).map(already_held)
                budget = merged_signals["strategy_id"].map(weights).replace(0, np.nan)
                reduction = pd.Series(existing, index=merged_signals.index).fillna(0.0).div(budget).fillna(0.0)
                incremental = merged_signals["target_weight"].sub(reduction).clip(lower=0.0)
                used = merged_signals["strategy_id"].map(carry_only_holdings.groupby("strategy_id")["portfolio_weight"].sum())
                available = (1.0 - used.fillna(0.0).div(budget)).clip(lower=0.0).fillna(0.0)
                # Suppress Day 2+ dust top-ups when a sleeve already holds unexpired positions
                # and its remaining lot-rounding cash is too small for a meaningful position.
                min_topup_cny = max(
                    safe_float(config.portfolio_risk.min_order_notional_cny, 0.0),
                    safe_float(config.portfolio_risk.min_position_notional_cny, 0.0) * 0.6,
                )
                if min_topup_cny > 0.0 and account_snapshot["equity_cny"] > 0.0:
                    rem_cny = available * budget.fillna(0.0) * float(account_snapshot["equity_cny"])
                    has_unexpired = used.fillna(0.0).gt(1e-9)
                    available = available.where(~(has_unexpired & rem_cny.lt(min_topup_cny)), 0.0)
                requested = incremental.groupby(merged_signals["strategy_id"]).transform("sum").replace(0.0, np.nan)
                merged_signals["target_weight"] = incremental * available.div(requested).clip(upper=1.0).fillna(0.0)
            projected, risk_projection = project_account_intents(
                merged_signals,
                weights,
                max_total_weight=config.portfolio_risk.max_total_weight,
                max_single_name_weight=config.portfolio_risk.max_single_name_weight,
                max_industry_weight=config.portfolio_risk.max_industry_weight,
                style_bucket_limits=config.portfolio_risk.style_bucket_limits or None,
                existing_holdings=carry_only_holdings if not carry_only_holdings.empty else None,
            )
            signal_frames = [projected]
            executable = projected[projected["feasible_portfolio_weight"] > 1e-12].copy()
            order_frames = [executable] if not executable.empty else []
            target_group = ["signal_date", "stock_code"]
            if "industry" in projected.columns:
                target_group.append("industry")
            portfolio_targets = projected.groupby(target_group, as_index=False, dropna=False).agg(
                requested_weight=("requested_portfolio_weight", "sum"),
                feasible_weight=("feasible_portfolio_weight", "sum"),
                contributing_strategy_count=("strategy_id", "nunique"),
                risk_reason_codes=(
                    "risk_reason_codes",
                    lambda values: ";".join(sorted({code for value in values for code in str(value).split(";") if code})),
                ),
            )
            planned_counts = executable.groupby("strategy_id").size().to_dict() if not executable.empty else {}
            for row in strategy_status:
                if row.get("status") == "READY":
                    row["planned_order_count"] = int(planned_counts.get(str(row["strategy_id"]), 0))
                    if row["planned_order_count"] == 0:
                        if account_snapshot is not None:
                            row["reason"] = "no_incremental_position_after_account_projection"
                        else:
                            row["status"] = "NO_SIGNAL"
                            row["reason"] = "account_risk_projected_to_zero"
                            row["zero_signal_reason_code"] = "account_risk_projected_to_zero"

        if not portfolio_targets.empty or not open_portfolio_holdings.empty:
            net_codes = sorted(
                set(portfolio_targets.get("stock_code", pd.Series(dtype=str)).dropna().astype(str))
                | set(open_portfolio_holdings.get("stock_code", pd.Series(dtype=str)).dropna().astype(str))
            )
            ref_prices = None
            if net_codes:
                try:
                    ref_prices = provider.read(
                        "stock_daily",
                        DataRequest.build(start=date, end=date, stock_codes=net_codes),
                    )
                except Exception as exc:
                    logging.getLogger(__name__).warning("paper ref_prices read failed (%s): %s", type(exc).__name__, exc)
                    ref_prices = None
            if (ref_prices is None or ref_prices.empty) and signal_frames:
                sig_ref = pd.concat(signal_frames, ignore_index=True)
                if "close" in sig_ref.columns:
                    ref_prices = sig_ref[["stock_code", "close"]].dropna()
            planned_entry_ts = None
            if order_frames:
                pe_series = pd.to_datetime(order_frames[0].get("planned_entry_date"), errors="coerce").dropna()
                if not pe_series.empty:
                    planned_entry_ts = pe_series.iloc[0]
            sc_source_targets = portfolio_targets.copy()
            if account_snapshot is not None:
                netted_orders = plan_account(
                    portfolio_targets, open_portfolio_holdings, ref_prices, equity=account_snapshot["equity_cny"],
                    signal_date=date, entry_date=_next_trade_date(provider, pd.Timestamp(date)),
                    block_b_share=config.block_b_share, block_star_board=config.block_star_board,
                    min_order_notional_cny=config.portfolio_risk.min_order_notional_cny,
                    unsellable_codes=locked_unsellable_codes or None,
                )
                if order_frames:
                    order_frames[0] = order_frames[0].assign(
                        capital_base_cny=order_frames[0]["strategy_id"].map(weights) * capital_base_cny,
                    )
                portfolio_targets = netted_orders.rename(columns={
                    "target_weight": "feasible_weight",
                })[["signal_date", "stock_code", "industry", "feasible_weight", "contributing_strategy_count"]]
            else:
                netted_orders = plan_netted_delta_orders(
                    portfolio_targets,
                    open_portfolio_holdings if not open_portfolio_holdings.empty else None,
                    capital_base_cny=capital_base_cny,
                    reference_prices=ref_prices,
                    lot_size=100,
                    block_b_share=config.block_b_share,
                    block_star_board=config.block_star_board,
                    signal_date=date,
                    planned_entry_date=planned_entry_ts,
                    min_order_notional_cny=config.portfolio_risk.min_order_notional_cny,
                )

        small_cap_plan: dict[str, object] | None = None
        if small_cap_config is not None:
            sc_codes = sorted(
                set(portfolio_targets.get("stock_code", pd.Series(dtype=str)).dropna().astype(str))
                | set(open_portfolio_holdings.get("stock_code", pd.Series(dtype=str)).dropna().astype(str))
            )
            prior_sc_shares = _prior_small_cap_holdings(root_out, date)
            if prior_sc_shares:
                sc_codes = sorted(set(sc_codes) | set(prior_sc_shares))
            sc_ref_prices = None
            sc_adv20_bars = None
            if sc_codes:
                try:
                    adv_start = (pd.Timestamp(date) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
                    sc_adv20_bars = provider.read(
                        "stock_daily",
                        DataRequest.build(start=adv_start, end=date, stock_codes=sc_codes),
                    )
                    if sc_adv20_bars is not None and not sc_adv20_bars.empty:
                        sc_ref_prices = sc_adv20_bars
                except Exception as exc:
                    logging.getLogger(__name__).warning("paper small_cap adv20 read failed (%s): %s", type(exc).__name__, exc)
                    sc_adv20_bars = None
            if (sc_ref_prices is None or (isinstance(sc_ref_prices, pd.DataFrame) and sc_ref_prices.empty)) and signal_frames:
                sig_ref = pd.concat(signal_frames, ignore_index=True)
                if "close" in sig_ref.columns:
                    sc_ref_prices = sig_ref[["stock_code", "close"]].dropna()
            sc_entry_ts = None
            if order_frames:
                pe_series = pd.to_datetime(order_frames[0].get("planned_entry_date"), errors="coerce").dropna()
                if not pe_series.empty:
                    sc_entry_ts = pe_series.iloc[0]
            if sc_entry_ts is None:
                try:
                    sc_entry_ts = _next_trade_date(provider, pd.Timestamp(date))
                except Exception as exc:
                    logging.getLogger(__name__).warning("paper small_cap next_trade_date failed (%s): %s", type(exc).__name__, exc)
                    sc_entry_ts = None
            sc_full_targets = sc_source_targets if not sc_source_targets.empty else portfolio_targets
            if account_snapshot is not None and not open_portfolio_holdings.empty and "exit_due" in open_portfolio_holdings.columns:
                sc_keep = ~open_portfolio_holdings["exit_due"].astype(bool)
                sc_carry = open_portfolio_holdings.loc[sc_keep].copy()
                if not sc_carry.empty and "portfolio_weight" in sc_carry.columns:
                    sc_carry_cols = ["stock_code", "portfolio_weight"]
                    if "industry" in sc_carry.columns:
                        sc_carry_cols.append("industry")
                    sc_carry_df = sc_carry[sc_carry_cols].rename(columns={"portfolio_weight": "feasible_weight"})
                    sc_full_targets = (
                        pd.concat([sc_full_targets, sc_carry_df], ignore_index=True)
                        if not sc_full_targets.empty
                        else sc_carry_df
                    )
            small_cap_plan = plan_small_cap_paper_orders(
                sc_full_targets,
                prior_sc_shares if prior_sc_shares else (open_portfolio_holdings if not open_portfolio_holdings.empty else None),
                small_cap_config=small_cap_config,
                reference_prices=sc_ref_prices,
                adv20_map=sc_adv20_bars,
                signal_date=date,
                planned_entry_date=sc_entry_ts,
            )
            atomic_write_parquet(small_cap_plan["targets"], session / "small_cap_targets.parquet")
            atomic_write_parquet(small_cap_plan["orders"], session / "small_cap_orders.parquet")
            write_json(
                session / "small_cap_plan.json",
                {
                    "schema_version": "small_cap_plan/1.0",
                    "trade_date": date,
                    "config": _small_cap_config_payload(small_cap_config),
                    "cash_sweep": small_cap_plan["cash_sweep"],
                    "summary": small_cap_plan["summary"],
                },
            )

        atomic_write_parquet(
            pd.concat(sizing_frames, ignore_index=True) if sizing_frames else pd.DataFrame(),
            session / "pre_sizing_signals.parquet",
        )
        atomic_write_parquet(
            pd.concat(signal_frames, ignore_index=True) if signal_frames else pd.DataFrame(),
            session / "signals.parquet",
        )
        atomic_write_parquet(
            pd.concat(order_frames, ignore_index=True) if order_frames else pd.DataFrame(),
            session / "planned_orders.parquet",
        )
        atomic_write_parquet(portfolio_targets, session / "portfolio_targets.parquet")
        atomic_write_parquet(netted_orders, session / "netted_orders.parquet")
        atomic_write_parquet(risk_projection, session / "risk_projection.parquet")
        expectations = {
            spec.strategy_id: _signal_expectation(spec, card_by_strategy[spec.strategy_id])
            for spec in specs
        }
        versions = {spec.strategy_id: spec.version for spec in specs}
        for row in strategy_status:
            row["strategy_version"] = versions[row["strategy_id"]]
            row["signal_expectation"] = expectations.get(str(row.get("strategy_id")), "daily")
            row["participation_role"] = (
                "ALLOCATED" if row.get("run_state") == "ACTIVE"
                else "OBSERVATION" if row.get("run_state") == "SHADOW"
                else "DISABLED"
            )
            row["execution_status"] = {
                "READY": "SUCCEEDED",
                "NO_SIGNAL": "SUCCEEDED",
                "OBSERVATION_ONLY": "SUCCEEDED",
                "DATA_BLOCKED": "BLOCKED",
                "FAILED": "FAILED",
                "NOT_RUN": "SKIPPED",
            }.get(str(row.get("status")), "FAILED")
        atomic_write_parquet(
            pd.concat(research_signal_frames, ignore_index=True) if research_signal_frames else pd.DataFrame(),
            session / "research_signals.parquet",
        )
        atomic_write_parquet(
            pd.concat(research_observation_frames, ignore_index=True) if research_observation_frames else pd.DataFrame(),
            session / "research_observations.parquet",
        )
        atomic_write_parquet(pd.concat(fill_frames, ignore_index=True) if fill_frames else pd.DataFrame(), session / "fills.parquet")
        # Enhance daily PnL with dual-book fields
        if pnl_frames and fill_frames and account_snapshot is None:
            pnl_all = pd.concat(pnl_frames, ignore_index=True)
            fills_all = pd.concat(fill_frames, ignore_index=True)
            pnl_all = enhance_daily_pnl(pnl_all, fills_all, capital_base_cny)
            pnl_frames = [pnl_all]
        pnl_session = pd.concat(pnl_frames, ignore_index=True) if pnl_frames else pd.DataFrame()
        atomic_write_parquet(pnl_session, session / "daily_pnl.parquet")
        if not pnl_session.empty:
            scope_mask = (
                pnl_session["measurement_scope"].eq("portfolio")
                if "measurement_scope" in pnl_session.columns
                else pnl_session["run_state"].eq("ACTIVE")
            )
            active_pnl = pnl_session[scope_mask].copy()
            portfolio_pnl = active_pnl.groupby("trade_date", as_index=False).agg(
                net_return=("portfolio_contribution", "sum"),
                active_strategy_count=("strategy_id", "nunique"),
            )
        else:
            portfolio_pnl = pd.DataFrame(columns=["trade_date", "net_return", "active_strategy_count"])
        if account_snapshot is not None:
            active_count = int(pnl_session["strategy_id"].nunique()) if not pnl_session.empty else 0
            portfolio_pnl = pd.DataFrame([{
                "trade_date": pd.Timestamp(date), "active_strategy_count": active_count, **account_snapshot,
            }])
        atomic_write_parquet(portfolio_pnl, session / "portfolio_daily_pnl.parquet")
        atomic_write_parquet(pd.concat(holding_frames, ignore_index=True) if holding_frames else pd.DataFrame(), session / "holdings.parquet")
        summary = pd.DataFrame([{
            "trade_date": date,
            "strategy_count": len(specs),
            "signal_count": sum(len(frame) for frame in signal_frames),
            "simulated_order_count": sum(len(frame) for frame in fill_frames),
            "fill_ratio": float(pd.concat(fill_frames, ignore_index=True)["fill_ratio"].mean()) if fill_frames else 0.0,
        }])
        atomic_write_csv(summary, session / "deviation_summary.csv")
        atomic_write_csv(pd.DataFrame(strategy_status), session / "strategy_status.csv")
        has_runnable = any(
            row.get("run_state") in {"ACTIVE", "SHADOW"} and row.get("status") != "OBSERVATION_ONLY"
            for row in strategy_status
        )
        has_active = any(
            row.get("run_state") == "ACTIVE" and row.get("status") != "OBSERVATION_ONLY"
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
        session_preflight_status = (
            PreflightStatus.BLOCKED.value
            if not blocking_health.empty
            else PreflightStatus.READY.value
        )
        session_run_status = (
            None
            if session_preflight_status == PreflightStatus.BLOCKED.value
            else RunStatus.FAILED.value
            if session_status in {"FAILED", "PARTIAL"}
            else RunStatus.SUCCEEDED.value
        )
        # A paper session is a Run receipt.  Formal Review is a separate stage, so
        # absence of a review is ``null`` rather than the failed-review decision
        # ``NO_DECISION``.
        session_review_decision = None
        validate_stage_state(
            session_preflight_status, session_run_status, session_review_decision,
            allow_in_progress=True,
        )
        created_at = datetime.now(SHANGHAI_TZ).isoformat()
        previous_state: dict[str, object] = {}
        if state.exists():
            try:
                loaded_prev = json.loads(state.read_text(encoding="utf-8"))
                previous_state = loaded_prev if isinstance(loaded_prev, dict) else {}
            except (OSError, json.JSONDecodeError):
                previous_state = {}
        # Reconcile the prior session before replacing the state with the orders
        # created today.  The reconciliation artifact is part of this session and
        # is therefore covered by the final manifest hash set.
        from .reconcile import reconcile_pending
        pending_list = previous_state.get("pending_t_plus_1", [])
        if isinstance(pending_list, list) and pending_list and account_snapshot is None:
            pending_df = pd.DataFrame(pending_list)
            fills_today = pd.concat(fill_frames, ignore_index=True) if fill_frames else pd.DataFrame()
            broken = reconcile_pending(pending_df, fills_today, date)
            if not broken.empty:
                atomic_write_csv(broken, session / "broken_pending_orders.csv")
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
        session_manifest = {
            "schema_version": "paper_session/1.3", "run_id": run_id, "mode": "paper_daily",
            "trade_date": date, "created_at": created_at,
            "history_start": history_start, "config_sha256": config_hash,
            "runtime_config_id": config_id or config.extra.get("config_id"),
            **({"rehearsal_sleeve_caps": spear.CAPS, "signal_sizing_budgets": weights} if spear_rehearsal else {}),
            "runtime_config_schema_version": "runtime_config/2.0" if resolved_profile is None else config.schema_version,
            "runtime_config_sha256": runtime_identity,
            "resolved_config": runtime_config_payload(config) if resolved_profile is None else None,
            "book_kind": book_kind.upper(), "data_release_id": release_hash,
            "portfolio_release": {
                "portfolio_release_id": portfolio_release.portfolio_release_id,
                "decision_sha256": portfolio_release.decision_sha256,
                "policy_sha256": portfolio_release.policy_sha256,
                "file_sha256": portfolio_release.file_sha256,
                "status": portfolio_release.status,
                "cash_weight": portfolio_release.cash_weight,
            } if portfolio_release else None,
            "portfolio_approval": {
                "approval_sha256": portfolio_approval.file_sha256,
                "approved_by": portfolio_approval.approved_by,
                "approved_at": portfolio_approval.approved_at,
            } if portfolio_approval else None,
            "computation_contract_hash": computation_contract_hash,
            "previous_session": previous_state.get("last_session"),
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
            **({"account_execution": "netted_shares_v1"} if account_execution else {}),
            **({"code_revision": code_revision} if code_revision else {}),
            "risk_projection": {
                "max_total_weight": config.portfolio_risk.max_total_weight,
                "max_single_name_weight": config.portfolio_risk.max_single_name_weight,
                "max_industry_weight": config.portfolio_risk.max_industry_weight,
                "requested_weight": float(risk_projection["requested_weight"].sum()) if not risk_projection.empty else 0.0,
                "feasible_weight": float(risk_projection["feasible_weight"].sum()) if not risk_projection.empty else 0.0,
                "clipped_weight": float(
                    (risk_projection["requested_weight"] - risk_projection["feasible_weight"]).sum()
                ) if not risk_projection.empty else 0.0,
                "style_clipped_weight": (
                    float(risk_projection["style_clipped_weight"].sum())
                    if not risk_projection.empty and "style_clipped_weight" in risk_projection.columns
                    else 0.0
                ),
                "style_bucket_breach_count": (
                    int(risk_projection["style_bucket_breach_count"].sum())
                    if not risk_projection.empty and "style_bucket_breach_count" in risk_projection.columns
                    else 0
                ),
                "utilization_ratio": (
                    float(risk_projection["feasible_weight"].sum()) / float(risk_projection["requested_weight"].sum())
                    if not risk_projection.empty and float(risk_projection["requested_weight"].sum()) > 1e-12
                    else 1.0
                ),
                **(
                    {
                        "style_bucket_exposures": json.loads(
                            str(risk_projection["style_bucket_exposures_json"].iloc[-1])
                        )
                        if not risk_projection.empty and "style_bucket_exposures_json" in risk_projection.columns
                        else {}
                    }
                    if config.portfolio_risk.style_bucket_limits
                    else {}
                ),
            },
            "netted_order_plan": {
                "total_stocks": int(len(netted_orders)),
                "buy_count": int(netted_orders["action"].eq("BUY").sum()) if not netted_orders.empty else 0,
                "sell_count": int(netted_orders["action"].eq("SELL").sum()) if not netted_orders.empty else 0,
                "hold_count": int(netted_orders["action"].eq("HOLD").sum()) if not netted_orders.empty else 0,
                "lot_too_small_count": int(netted_orders["action"].eq("LOT_TOO_SMALL").sum()) if not netted_orders.empty else 0,
                "wash_trade_count": 0,
            },
            **(
                {
                    "small_cap_order_plan": {
                        **(small_cap_plan["summary"] if isinstance(small_cap_plan["summary"], dict) else {}),
                        "cash_sweep": small_cap_plan["cash_sweep"],
                    }
                }
                if small_cap_plan is not None
                else {}
            ),
            "status": session_status,
            "preflight_status": session_preflight_status,
            "run_status": session_run_status,
            "review_decision": session_review_decision,
            "overall_status": derive_overall_status(
                session_preflight_status, session_run_status, session_review_decision,
            ),
            "data_health": {"block_count": int(health.status.eq("BLOCK").sum()) if not health.empty else 0,
                            "warn_count": int(health.status.eq("WARN").sum()) if not health.empty else 0},
            "shadow_failures": sum(
                row.get("run_state") == "SHADOW" and row.get("status") in {"DATA_BLOCKED", "FAILED"}
                for row in strategy_status
            ),
            "data_snapshot": provider.snapshot(),
            "artifacts": {},
        }
        # The report reads the manifest, so write a provisional copy inside the
        # private staging directory, generate the report, then seal every artifact
        # hash before the single atomic directory move.
        write_json(session / "manifest.json", session_manifest)
        generate_paper_session_report(session, run_id=run_id)
        session_manifest["artifacts"] = _artifact_hashes(session)
        write_json(session / "manifest.json", session_manifest)
        integrity_issues = session_artifact_issues(
            session,
            session_manifest,
            require_forward_context=book_kind.upper() == "FORWARD",
        )
        if integrity_issues:
            raise RuntimeError(f"paper session cannot be committed: {integrity_issues}")
        if session_status == "COMPLETE":
            session.replace(session_final)
            write_json(state, state_dict)
            _write_rollup(root_out, run_id=run_id, strategies=[spec.strategy_id for spec in specs])
            return session_final
        failed_dir = root_out / "failed_sessions" / f"trade_date={date}"
        failed_dir.parent.mkdir(parents=True, exist_ok=True)
        if failed_dir.exists():
            shutil.rmtree(failed_dir)
        session.replace(failed_dir)
        return failed_dir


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
    grouped["_slip_cny"] = (grouped["paper_entry_price"] - grouped["model_entry_price"]) * grouped["_shares"]
    grouped = grouped.rename(columns={"entry_date": "trade_date"})
    pnl = pnl.merge(grouped[["strategy_id", "trade_date", "model_entry_price", "paper_entry_price", "_slip_cny"]],
                    on=["strategy_id", "trade_date"], how="left")
    denom = (
        pd.to_numeric(pnl["capital_base_cny"], errors="coerce")
        if "capital_base_cny" in pnl.columns else pd.Series(np.nan, index=pnl.index)
    )
    denom = denom.where(denom.gt(0), float(capital_base) if capital_base > 0 else np.nan)
    pnl["paper_slippage_pnl_impact"] = pnl["_slip_cny"] / denom
    pnl = pnl.drop(columns=["_slip_cny"])
    return pnl


def estimate_model_return(paper_return: float, model_price: float, paper_price: float) -> float:
    """Estimate model return from paper return and entry price ratio."""
    if pd.isna(paper_return) or pd.isna(model_price) or pd.isna(paper_price) or model_price == 0:
        return paper_return
    price_ratio = paper_price / model_price - 1.0
    return (1.0 + paper_return) * (1.0 + price_ratio) - 1.0 if not np.isnan(paper_return) else paper_return
