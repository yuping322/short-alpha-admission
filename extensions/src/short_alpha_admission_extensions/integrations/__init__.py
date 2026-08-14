from .analysis_v2_bridge import (
    AnalysisV2Info,
    calculate_metrics,
    contract_info,
    optional_calculate_metrics,
    optional_contract_info,
)


class IntegrationCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions"
    version = "0.1.1"

    optional_contract_info = staticmethod(optional_contract_info)
    optional_calculate_metrics = staticmethod(optional_calculate_metrics)


plugin = IntegrationCatalog()

__all__ = [
    "AnalysisV2Info", "calculate_metrics", "contract_info",
    "optional_calculate_metrics", "optional_contract_info", "plugin",
]
