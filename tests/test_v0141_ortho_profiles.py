"""Contract, card-cap, and isolation tests for v0.1.41 orthogonal profiles:
- live_pure_equity_v0141_e8 (41-A: Pure Equity + Engine 8, 6 active engines, 0 ETF)
- live_ortho_hybrid_v0141 (41-B: Orthogonal Hybrid + Engine 8 + C2_159915 GapGuard, 7 active engines)
"""
from __future__ import annotations

from pathlib import Path
import yaml

from short_alpha_admission.config import config_sha256
from short_alpha_admission_extensions.config import ConfigCatalog
from short_alpha_admission_extensions.registry import build_registry

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CARDS_DIR = PROJECT_ROOT / "extensions/src/short_alpha_admission_extensions/resources/strategy_cards"


def test_v0141_profiles_registered_and_budgeted() -> None:
    pids = set(ConfigCatalog.profile_ids())
    assert "live_pure_equity_v0141_e8" in pids
    assert "live_ortho_hybrid_v0141" in pids

    reg = build_registry(PROJECT_ROOT)

    cfg_a = ConfigCatalog.run_config("live_pure_equity_v0141_e8", project_root=PROJECT_ROOT)
    active_a = {a.strategy_id: float(a.allocation) for a in cfg_a.allocations if a.allocation > 0}
    assert len(active_a) == 6
    assert abs(sum(active_a.values()) - 0.90) < 1e-9
    assert active_a["idx_rebal_semiannual_v1"] == 0.10
    assert all("etf" not in sid.lower() for sid in active_a), "41-A must remain strictly 0-ETF pure equity"

    cfg_b = ConfigCatalog.run_config("live_ortho_hybrid_v0141", project_root=PROJECT_ROOT)
    active_b = {a.strategy_id: float(a.allocation) for a in cfg_b.allocations if a.allocation > 0}
    assert len(active_b) == 7
    assert abs(sum(active_b.values()) - 0.90) < 1e-9
    assert active_b["idx_rebal_semiannual_v1"] == 0.10
    assert active_b["etf_us_overnight_panic_c2_v1"] == 0.20

    # Registry & card-cap compliance
    for active in (active_a, active_b):
        for sid, w in active.items():
            assert sid in reg, f"{sid} missing from registry"
            card_path = CARDS_DIR / f"{sid}.yaml"
            assert card_path.is_file(), f"Missing strategy card for {sid}"
            card = yaml.safe_load(card_path.read_text(encoding="utf-8")) or {}
            max_w = float((card.get("allocation_limits") or card.get("limits") or {}).get("max_portfolio_weight", card.get("max_portfolio_weight", 0.25)))
            assert w <= max_w + 1e-9, f"{sid} weight {w} exceeds card cap {max_w}"


def test_v0141_does_not_mutate_38_39_40_profiles() -> None:
    c38 = ConfigCatalog.run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    c39 = ConfigCatalog.run_config("live_low_turnover_50w_v1", project_root=PROJECT_ROOT)
    c40 = ConfigCatalog.run_config("live_pure_equity_v0140", project_root=PROJECT_ROOT)
    c41a = ConfigCatalog.run_config("live_pure_equity_v0141_e8", project_root=PROJECT_ROOT)
    c41b = ConfigCatalog.run_config("live_ortho_hybrid_v0141", project_root=PROJECT_ROOT)

    assert len({config_sha256(c38), config_sha256(c39), config_sha256(c40), config_sha256(c41a), config_sha256(c41b)}) == 5
    assert sum(1 for a in c40.allocations if a.allocation > 0) == 5
    assert abs(sum(a.allocation for a in c40.allocations if a.allocation > 0) - 0.90) < 1e-9
