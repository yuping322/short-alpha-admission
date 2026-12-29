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
