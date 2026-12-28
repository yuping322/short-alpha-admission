"""Load verified three-file exports as observation-only SAA strategies."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import partial
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.dates import normalize_trade_date_series

from short_alpha_admission.contracts.signals import normalise_signals, validate_signals
from short_alpha_admission.contracts.strategy import StrategySpec
from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.infrastructure.files import read_json_dict, sha256_file
from short_alpha_admission.market_data import DataRequest

from .profile_registry import registered_profile_ids, resolve_registered_profile
from short_alpha_admission.config.card_loader import resolve_observation_card
from short_alpha_admission.market_data.contracts import latest_feed_policy, policy_known_at
from short_alpha_admission.market_data.provider import MarketDataProvider


def _verified_card(path: Path, profile: dict) -> dict:
    if sha256_file(path) != profile["evidence_sha256"]:
        raise ValueError("Exported admission evidence changed")
    card = read_json_dict(path)
    passport = card["upstream_passport"]
    if (card["admission_status"] != "ADMITTED" or passport["verdict"] != "PASS"
            or passport["mode"] != "entrypoint" or passport["schema_version"] != "strategy_passport/1.0"
            or not passport.get("expires_at") or card["strategy_id"] != profile["strategy_id"]
            or card["preset"] != profile["preset"]):
        raise ValueError("Invalid exported strategy admission")
    card = resolve_observation_card(card)
    default_entry = profile.get("execution", {}).get("default_entry")
    if (card["admission"]["requested_role"] != "Window"
            or (card.get("handover_schema") and not default_entry)
            or (default_entry and card["execution"]["entry_model"] != default_entry)):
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


def _build(root, start, end, *, data_provider, path, profile):
    card = _verified_card(path, profile)
    expires = datetime.fromisoformat(card["upstream_passport"]["expires_at"].replace("Z", "+00:00"))
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        raise ValueError("Exported strategy passport expired")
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
    request = DataRequest.build(start=start, end=end)
    panel = data_provider.read("stock_daily", request).copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel["date"] = normalize_trade_date_series(panel["trade_date"])
    if panel["date"].isna().any():
        raise ValueError("Invalid market data trade_date")
    panel = panel.loc[panel.date >= pd.Timestamp(start)].copy()
    if end is not None:
        panel = panel.loc[panel.date <= pd.Timestamp(end)].copy()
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
    strategy = SimpleNamespace(**card["strategy_card"])
    preset = next(p for p in strategy.presets if p["name"] == card["preset"])
    ctx = SimpleNamespace(market_data=panel, as_of=panel.date.max(), card=strategy,
                          preset_params=preset["params"], seed=0, extra_feeds=feeds)
    weights = module.build_weights(ctx)
    if not isinstance(weights, pd.DataFrame) or not {"date", "symbol", "weight"} <= set(weights):
        raise ValueError("Exported strategy must return date, symbol, weight")
    if weights.empty:
        return pd.DataFrame(), pd.DataFrame()
    frame = weights[["date", "symbol", "weight"]].copy()
    frame["date"] = normalize_trade_date_series(frame["date"])
    if frame["date"].isna().any():
        raise ValueError("Invalid exported strategy signal date")
    sig_keys = pd.MultiIndex.from_frame(frame[["date", "symbol"]])
    if not sig_keys.is_unique:
        raise ValueError("Duplicate exported strategy signals for same date/symbol")
    if not sig_keys.isin(keys).all():
        raise ValueError("Exported signals outside supplied market data")
    frame["stock_code"] = frame.pop("symbol").map(normalize_stock_code)
    frame["target_weight"] = pd.to_numeric(frame.pop("weight"), errors="raise")
    if (frame.target_weight.isna().any() or (~np.isfinite(frame.target_weight)).any()
            or (frame.target_weight < 0).any()
            or (frame.groupby("date").target_weight.sum() > 1.000001).any()):
        raise ValueError("Invalid exported strategy weights")
    frame = frame.rename(columns={"date": "trade_date"})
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
