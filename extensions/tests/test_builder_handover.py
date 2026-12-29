"""Exercise discovery, the strategy card and SAA's signal contract together."""
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from short_alpha_admission.config.card_loader import load_card
from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission_extensions import builder_handover as bridge
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.profile_registry import register_profile, unregister_profile
from short_alpha_admission_extensions.registry import resolve_registry


@pytest.mark.parametrize("runtime_resolved", [False, True])
def test_builder_export_observation_and_integrity(tmp_path, monkeypatch, runtime_resolved):
    sid = "sample_handover"
    pid = sid + "_std"
    source = tmp_path / "strategies" / f"{sid}.py"
    source.parent.mkdir()
    source.write_text("# test source")
    monkeypatch.setattr(bridge, "__file__", str(tmp_path / "builder_handover.py"))
    path = tmp_path / "docs" / "evidence" / "admissions" / f"{sid}.json"
    path.parent.mkdir(parents=True)
    evidence = dict(
        schema_version="1.0", strategy_id=sid, version="v1", family_id="demo", preset="std", tranche_divisor=1,
        admission_status="ADMITTED", pit_contract_verified=True, pure_alpha_gate={"passed": True}, weights_sha256="w" * 64, admission={"requested_role": "Window"},
        execution={"entry_model": "next_vwap"}, signal_definition={"hold_days": 1},
        data={"sources": [{"logical_name": "stock_daily"}]},
        strategy_card={"hold_days": 1, "presets": [{"name": "std", "params": {"w": 0.05}}]},
        upstream_passport=dict(verdict="PASS", mode="entrypoint", schema_version="strategy_passport/1.0",
                               passport_sha256="p" * 64, issued_at="2026-12-01T00:00:00Z",
                               expires_at="2099-01-01T00:00:00Z"),
        module_sha256=sha256_file(source), logic_sha256="a" * 64,
    )
    if runtime_resolved:
        del evidence["admission"]
        evidence["handover_schema"] = "builder_observation/1.0"
        evidence["strategy_card"]["execution_timing"] = "t_close_to_t1_vwap"
    path.write_text(json.dumps(evidence))
    profile = dict(strategy_id=sid, preset="std", evidence_sha256=sha256_file(path),
                   strategies=[dict(strategy_id=sid, allocation=0, observe_when_zero=True)])

    if runtime_resolved:
        profile["execution"] = {"default_entry": "next_vwap"}

    def weights(ctx):
        assert len(ctx.market_data) == 1
        assert ctx.card.presets[0].params == ctx.preset_params
        assert ctx.card.presets[0]["name"] == "std"
        return ctx.market_data[["date", "symbol"]].assign(weight=ctx.preset_params["w"])

    module = SimpleNamespace(SAA_STRATEGY_ID=sid, SAA_APPROVED_PRESET="std",
                             SAA_LOGIC_SHA256="a" * 64, build_weights=weights)
    monkeypatch.setattr(bridge, "import_module", lambda name: module)
    provider = SimpleNamespace(read=lambda ds, req: pd.DataFrame({
        "trade_date": ["2026-12-21", "2026-12-22"], "stock_code": ["sh.600000"] * 2,
    }))
    register_profile(pid, lambda root: profile, source="strategy-builder")
    try:
        cfg = ConfigCatalog.run_config(pid, project_root=tmp_path)
        assert cfg.allocations[0].participation_role == "OBSERVATION"
        spec, = resolve_registry(tmp_path, [sid])
        assert load_card(spec.card_path).entry_model == spec.entry_model
        assert load_card(spec.card_path).role == spec.role == "Window"
        assert json.loads(path.read_text()) == evidence
        args = (tmp_path, "2026-12-21", "2026-12-21")
        signals, daily = spec.builder(*args, data_provider=provider)
        validate_signals(signals)
        assert signals.stock_code.tolist() == ["sh.600000"]
        assert daily.gross_weight.tolist() == [0.05]
        source.write_text("# changed")
        with pytest.raises(ValueError, match="source changed"):
            spec.builder(*args, data_provider=provider)
        path.write_text("{}")
        with pytest.raises(ValueError, match="evidence changed"):
            spec.builder(*args, data_provider=provider)
    finally:
        unregister_profile(pid)


@pytest.mark.parametrize("columns", [
    ("signal_date", "stock_code", "target_weight"),
    ("trade_date", "ts_code", "weight"),
    ("date", "symbol", "weight"),
])
def test_window_replay_preserves_evaluated_cadence_and_column_aliases(tmp_path, monkeypatch, columns):
    source = tmp_path / "strategies" / "periodic.py"
    source.parent.mkdir()
    source.write_text("# periodic test source")
    monkeypatch.setattr(bridge, "__file__", str(tmp_path / "builder_handover.py"))
    anchor = "2025-01-06"
    evidence = {
        "strategy_id": "periodic", "version": "v1", "preset": "std", "logic_sha256": "abc",
        "module_sha256": sha256_file(source), "tranche_divisor": 1,
        "data": {"sources": [{"logical_name": "stock_daily"}]},
        "execution": {"entry_model": "next_open"},
        "strategy_card": {
            "hold_days": 1, "family_id": "family", "factor_deps": [{"factor_id": "a"}],
            "presets": [{"name": "std", "params": {"period": 2}}],
        },
        "upstream_passport": {"history_start": anchor},
    }
    monkeypatch.setattr(bridge, "_verified_card", lambda path, profile: evidence)

    def weights(ctx):
        assert ctx.card.factor_deps[0].factor_id == "a"
        assert ctx.card.effective_family_id == "family"
        period = ctx.card.presets[0].params["period"]
        frame = ctx.market_data
        return pd.DataFrame({
            columns[0]: frame["date"], columns[1]: frame.stock_code,
            columns[2]: (frame.index % period + 1) * 0.05,
        })

    module = SimpleNamespace(SAA_STRATEGY_ID="periodic", SAA_APPROVED_PRESET="std",
                             SAA_LOGIC_SHA256="abc", build_weights=weights)
    monkeypatch.setattr(bridge, "import_module", lambda name: module)
    panel = pd.DataFrame({"trade_date": pd.bdate_range(anchor, periods=5),
                          "stock_code": ["sh.600000"] * 5})

    def read(ds, req):
        assert req.start == anchor and req.end == "2025-01-09"
        return panel

    def run(start):
        return bridge._build(tmp_path, start, "2025-01-09", data_provider=SimpleNamespace(read=read),
                             path=None, profile=None)

    full, _ = run(anchor)
    partial, daily = run("2025-01-07")
    assert len(full) == 4 and len(daily) == 3
    assert partial.target_weight.tolist() == full.target_weight.iloc[1:].tolist() == [0.1, 0.05, 0.1]
    assert partial.stock_code.tolist() == ["sh.600000"] * 3
    assert partial.signal_date.min() == pd.Timestamp("2025-01-07")
    panel = panel.iloc[1:]
    with pytest.raises(ValueError, match="history_start"):
        run("2025-01-07")


def test_exported_weights_require_unambiguous_columns_and_numeric_weights():
    frame = pd.DataFrame({"date": [20250106], "symbol": ["600000.SH"], "weight": [True]})
    with pytest.raises(ValueError, match="weights"):
        bridge._weight_frame(frame)
    with pytest.raises(ValueError, match="unique column names"):
        bridge._weight_frame(pd.concat([frame, frame[["weight"]]], axis=1))
