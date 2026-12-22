from __future__ import annotations

from importlib import resources

import pandas as pd

from short_alpha_admission_extensions.data_sources import plugin as data_sources
from short_alpha_admission_extensions.config import plugin as configs
from short_alpha_admission_extensions.registry import plugin as strategies


def test_catalogs_publish_the_core_plugin_api() -> None:
    assert strategies.plugin_api_version == "1"
    assert data_sources.plugin_api_version == "1"
    assert callable(strategies.resolve_registry)
    assert callable(data_sources.provider_factory)


def test_vendor_normalization_is_owned_by_extension() -> None:
    result = data_sources.normalize("stock_daily", pd.DataFrame({
        "ts_code": ["000001.SZ"],
        "trade_date": ["2026-08-04"],
        "open": [10.0],
        "high": [11.0],
        "low": [9.0],
        "close": [10.5],
        "vol": [100.0],
        "amount": [1000.0],
        "pct_chg": [1.0],
    }))
    assert result.loc[0, "stock_code"] == "sz.000001"
    assert "pct_change" in result


def test_extension_resources_are_package_owned() -> None:
    root = resources.files("short_alpha_admission_extensions") / "resources"
    assert set(configs.profile_ids()) == {
        "paper_roster_v1", "unified_portfolio_v1",
        "forward_paper_daily_v9", "live_low_turnover_v1", "live_low_turnover_50w_v1", "live_pure_equity_v0140", "live_pure_equity_v0141_capwt_cand", "live_pure_equity_v0141_e8", "live_ortho_hybrid_v0141", "live_pure_equity_v0142", "live_pure_equity_v0143", "live_ortho_hybrid_v0143", "live_attack_v0100", "live_attack_v0200_cand", "live_attack_v0201", "live_spear_v0100", "live_spear_v0200", "live_spear_v0300",
        "v3_plus_csi300_research", "ind_neutral_quality_cashflow_admission", "rfscore7_pb10_research",
        "independent_alpha_research", "fund_disclosure_research", "standalone_str_research", "open_flush_research",
        "joinquant_daily_research_v1", "joinquant_ah_research_v1", "csi300_ortho4_alpha_research", "ortho_multifactor_tracks_research", "l3a_div_roe_trend_research", "jq_complement_v1",
        "rfscore7_pb10_all_research", "rfscore7_pb10_pmi_research",
        "rfscore7_pb10_pe_research", "rfscore7_pb10_rsrs_research", "rfscore7_pb10_entry_research",
    }
    assert not (root / "config" / "paper_roster_v1.yaml").is_file()
    assert not (root / "profiles" / "forward_paper_daily_v9.yaml").is_file()
    assert (root / "strategy_cards").is_dir()
