"""Load verified three-file exports as observation-only SAA strategies."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from functools import partial
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from short_alpha_admission.config.card_loader import SUPPORTED_HANDOVER_SCHEMAS, resolve_observation_card
from short_alpha_admission.infrastructure.dates import normalize_trade_date_series
from short_alpha_admission.contracts.signals import normalise_signals, validate_signals
from short_alpha_admission.contracts.strategy import StrategySpec
from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.infrastructure.files import read_json_dict, sha256_file
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.contracts import latest_feed_policy, policy_known_at
from short_alpha_admission.market_data.provider import MarketDataProvider

from .profile_registry import registered_profile_ids, resolve_registered_profile


def _parse_iso_utc(raw: object, *, field: str) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"Invalid exported strategy admission: missing or blank {field}")
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"Invalid exported strategy admission: malformed {field}={raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _verified_card(path: Path, profile: dict, *, now: datetime | None = None) -> dict:
    if sha256_file(path) != profile["evidence_sha256"]:
        raise ValueError("Exported admission evidence changed")
    card = read_json_dict(path)
    handover_schema = card.get("handover_schema")
    if handover_schema is not None and handover_schema not in SUPPORTED_HANDOVER_SCHEMAS:
        raise ValueError(f"Unsupported handover_schema: {handover_schema!r}")
    passport = card.get("upstream_passport")
    if not isinstance(passport, dict):
        raise ValueError("Invalid exported strategy admission: missing upstream_passport")
    if (
        card.get("admission_status") != "ADMITTED"
        or card.get("pit_contract_verified") is not True
        or passport.get("verdict") != "PASS"
        or passport.get("mode") != "entrypoint"
        or passport.get("schema_version") != "strategy_passport/1.0"
        or card.get("strategy_id") != profile["strategy_id"]
        or card.get("preset") != profile["preset"]
    ):
        raise ValueError("Invalid exported strategy admission")
    pure_alpha = card.get("pure_alpha_gate")
    if not isinstance(pure_alpha, dict) or pure_alpha.get("passed") is not True:
        raise ValueError("Invalid exported strategy admission: pure_alpha_gate.passed must be True")
    passport_sha = passport.get("passport_sha256")
    if not isinstance(passport_sha, str) or not passport_sha.strip():
        raise ValueError("Invalid exported strategy admission: missing upstream_passport.passport_sha256")
    weights_sha = card.get("weights_sha256")
    if not isinstance(weights_sha, str) or not weights_sha.strip():
        raise ValueError("Invalid exported strategy admission: missing weights_sha256")
    logic_sha = card.get("logic_sha256")
    if not isinstance(logic_sha, str) or not logic_sha.strip():
        raise ValueError("Invalid exported strategy admission: missing logic_sha256")
    if "strategy_id" in passport and passport["strategy_id"] != card["strategy_id"]:
        raise ValueError("Invalid exported strategy admission: upstream_passport.strategy_id mismatch")
    if "approved_presets" in passport:
        ap = passport["approved_presets"]
        if not isinstance(ap, list) or card["preset"] not in ap:
            raise ValueError("Invalid exported strategy admission: preset not in upstream_passport.approved_presets")
    if "preset_passed" in passport and passport["preset_passed"] is not True:
        raise ValueError("Invalid exported strategy admission: upstream_passport.preset_passed is not True")
    if "history_start" in passport:
        anchor = passport["history_start"]
        try:
            if not isinstance(anchor, str) or date.fromisoformat(anchor).isoformat() != anchor:
                raise ValueError
        except ValueError as exc:
            raise ValueError("Invalid upstream_passport.history_start, expected YYYY-MM-DD") from exc

    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    expires_dt = _parse_iso_utc(passport.get("expires_at"), field="upstream_passport.expires_at")
    if expires_dt < ref_now:
        raise ValueError("Exported strategy passport expired")
    issued_dt = _parse_iso_utc(passport.get("issued_at"), field="upstream_passport.issued_at")
    if issued_dt > ref_now + timedelta(days=1) or issued_dt > expires_dt:
        raise ValueError("Invalid exported strategy admission: inconsistent issued_at/expires_at")

    card = resolve_observation_card(card)
    default_entry = profile.get("execution", {}).get("default_entry")
    if (
        card["admission"]["requested_role"] != "Window"
        or (card.get("handover_schema") and not default_entry)
        or (default_entry and card["execution"]["entry_model"] != default_entry)
    ):
        raise ValueError("Invalid observation profile")
    return card


def exported_specs(project_root: Path):
    for profile_id in registered_profile_ids(source="strategy-builder"):
        profile = resolve_registered_profile(profile_id, project_root)
        if not profile or not profile["strategy_id"].isidentifier():
            raise ValueError(f"Invalid exported profile {profile_id}")
        sid = profile["strategy_id"]
        path = project_root / "docs" / "evidence" / "admissions" / f"{sid}.json"
        card = _verified_card(path, profile)
        yield StrategySpec(
            strategy_id=sid, version=card["version"], card_path=path,
            builder=partial(_build, path=path, profile=profile),
            role=card["admission"]["requested_role"], default_weight=0.0,
            hold_days=card["signal_definition"]["hold_days"],
            entry_model=card["execution"]["entry_model"], uses_market_data_provider=True,
            metadata={"family": card["family_id"], "source_quality": "local_contract_v1",
                      "known_at_policy": latest_feed_policy([row["logical_name"] for row in card["data"]["sources"]]), "logic_sha256": card["logic_sha256"]},
        )


def _known_at(provider, datasets, dates):
    earliest = policy_known_at(datasets, dates)
    implementation = getattr(type(provider), "known_at", None)
    if implementation is None or implementation is MarketDataProvider.known_at:
        if datasets != ["stock_daily"]:
            raise ValueError("Additional feeds require explicit known_at evidence")
        return earliest
    stamped = pd.Series(provider.known_at(datasets, dates))
    if len(stamped) != len(dates) or stamped.isna().any():
        raise ValueError("Incomplete known_at evidence")
    stamped.index = dates.index
    stamped = pd.to_datetime(stamped, errors="raise")
    if stamped.dt.tz is None:
        raise ValueError("Timezone required for feed known_at")
    stamped = stamped.dt.tz_convert("Asia/Shanghai")
    return stamped.where(stamped >= earliest, earliest)


class _CardRecord(dict):
    """Expose typed record fields while retaining legacy mapping access."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _strategy_card(raw):
    strategy = SimpleNamespace(**raw)
    strategy.presets = tuple(_CardRecord(p) for p in raw["presets"])
    strategy.factor_deps = tuple(_CardRecord(d) for d in raw.get("factor_deps", ()))
    strategy.effective_family_id = raw.get("family_id") or raw.get("strategy_id")
    for field in ("required_data_feeds", "qualified_functions", "style_groups", "approved_horizons"):
        if field in raw:
            setattr(strategy, field, tuple(raw[field]))
    return strategy


def _weight_frame(weights):
    """Use the same canonical-first column precedence and symbols as evaluation."""
    if not isinstance(weights, pd.DataFrame) or weights.columns.has_duplicates:
        raise ValueError("Exported strategy must return a DataFrame with unique column names")
    frame = pd.DataFrame(index=weights.index)
    for field, names in (
        ("date", ("date", "signal_date", "trade_date")),
        ("symbol", ("symbol", "stock_code", "ts_code")),
        ("weight", ("weight", "target_weight")),
    ):
        key = next((name for name in names if name in weights), None)
        if key is None:
            raise ValueError("Exported strategy must return date, symbol, weight or supported aliases")
        frame[field] = weights[key]
    frame["symbol"] = (
        frame["symbol"].astype("string").str.strip().str.upper()
        .str.replace(r"^(SH|SZ|BJ)\.(\d+)$", r"\2.\1", regex=True)
    )
    if frame["weight"].map(lambda value: isinstance(value, (bool, np.bool_))).any():
        raise ValueError("Invalid exported strategy weights")
    return frame


def _build(root, start, end, *, data_provider, path, profile):
    card = _verified_card(path, profile)
    sid = card["strategy_id"]
    source = Path(__file__).parent / "strategies" / f"{sid}.py"
    if sha256_file(source) != card["module_sha256"]:
        raise ValueError("Exported strategy source changed")
    module = import_module(f"{__package__}.strategies.{sid}")
    if (module.SAA_STRATEGY_ID, module.SAA_APPROVED_PRESET, module.SAA_LOGIC_SHA256) != (
            sid, card["preset"], card["logic_sha256"]):
        raise ValueError("Exported strategy identity mismatch")

    # Use the SAA data provider and preserve its point-in-time bounds. No direct
    # data source or research framework is imported by the exported strategy.
    # Warm up from the evaluated first session even when a new book starts
    # mid-cycle. Older passports without an anchor keep their original window.
    anchor = card["upstream_passport"].get("history_start")
    if anchor and end is not None and pd.Timestamp(end) < pd.Timestamp(anchor):
        return pd.DataFrame(), pd.DataFrame()
    history_start = anchor or start
    request = DataRequest.build(start=history_start, end=end)
    panel = data_provider.read("stock_daily", request).copy()
    if panel.empty:
        if anchor:
            raise ValueError("Missing market data for evaluated history_start")
        return pd.DataFrame(), pd.DataFrame()
    panel["date"] = normalize_trade_date_series(panel["trade_date"])
    if panel["date"].isna().any():
        raise ValueError("Invalid market data trade_date")
    panel = panel.loc[panel.date >= pd.Timestamp(history_start)].copy()
    if end is not None:
        panel = panel.loc[panel.date <= pd.Timestamp(end)].copy()
    if anchor and panel.date.min() != pd.Timestamp(anchor):
        raise ValueError("Missing market data for evaluated history_start")
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    codes = panel.stock_code.map(normalize_stock_code)
    if not codes.str.fullmatch(r"(sh|sz|bj)\.\d{6}").all():
        raise ValueError("Invalid market data symbol")
    panel["symbol"] = codes.str[3:] + "." + codes.str[:2].str.upper()
    panel = panel.sort_values(["date", "symbol"]).reset_index(drop=True)
    datasets = [src["logical_name"] for src in card["data"]["sources"]]
    feeds = {name: data_provider.read(name, request) for name in datasets if name != "stock_daily"}
    if any(frame.empty for frame in feeds.values()):
        raise ValueError("Required exported strategy feed is empty")
    keys = pd.MultiIndex.from_frame(panel[["date", "symbol"]])
    if not keys.is_unique:
        raise ValueError("Duplicate market data date/symbol")
    strategy = _strategy_card(card["strategy_card"])
    if {"admitted_factor_pit", "industry_l1_pit"}.intersection(feeds):
        from .admitted_panel import assemble

        panel = assemble(panel, feeds, strategy)
    preset = next(p for p in strategy.presets if p.name == card["preset"])
    ctx = SimpleNamespace(market_data=panel, as_of=panel.date.max(), card=strategy,
                          preset_params=dict(preset.params), seed=0, extra_feeds=feeds)
    frame = _weight_frame(module.build_weights(ctx))
    if frame.empty:
        return pd.DataFrame(), pd.DataFrame()
    frame["date"] = normalize_trade_date_series(frame["date"])
    if frame["date"].isna().any():
        raise ValueError("Invalid exported strategy signal date")
    sig_keys = pd.MultiIndex.from_frame(frame[["date", "symbol"]])
    if not sig_keys.is_unique:
        raise ValueError("Duplicate exported strategy signals for same date/symbol")
    if not sig_keys.isin(keys).all():
        raise ValueError("Exported signals outside supplied market data")
    if frame.duplicated(subset=["date", "symbol"]).any():
        raise ValueError("Duplicate exported strategy weights for (date, symbol)")
    frame["stock_code"] = frame.pop("symbol").map(normalize_stock_code)
    frame["target_weight"] = pd.to_numeric(frame.pop("weight"), errors="raise")
    if (
        frame.target_weight.isna().any()
        or not np.isfinite(frame.target_weight.to_numpy(dtype=float)).all()
        or (frame.target_weight < 0).any()
        or (frame.groupby("date").target_weight.sum() > 1.000001).any()
    ):
        raise ValueError("Invalid exported strategy weights")
    frame = frame.loc[frame["date"] >= pd.Timestamp(start)].rename(columns={"date": "trade_date"})
    if frame.empty:
        return pd.DataFrame(), pd.DataFrame()
    frame["known_at"] = _known_at(data_provider, datasets, frame["trade_date"])
    signals = normalise_signals(
        frame.rename(columns={"trade_date": "signal_date"}), sid, card["version"],
        strategy.hold_days, "window", "local_contract_v1", sid,
        entry_model=card["execution"]["entry_model"],
    )
    signals["tranche_divisor"] = card["tranche_divisor"]
    signals["source_fingerprint"] = card["module_sha256"]
    validate_signals(signals)
    daily = frame.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"), gross_weight=("target_weight", "sum"),
    ).reset_index()
    daily["strategy_id"], daily["strategy_version"] = sid, card["version"]
    return signals, daily
