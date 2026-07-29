from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable

import pandas as pd


class DataContractError(RuntimeError):
    """Raised when a required local dataset cannot satisfy its runtime contract."""


# ---------------------------------------------------------------------------
# Local moneyflow unit contract — documents the post-conversion output units
# of the read_moneyflow() method.
#
# The local cache stores raw amounts in 万元 (10,000 CNY).  The provider
# converts amount → CNY (multiply by 10_000) and volume → shares (multiply
# by 100) before exposing them through the API.  This contract documents
# the expected post-conversion units so the data-health pipeline can detect
# accidental scaling regressions (e.g. a source-parquet change that skips
# the conversion factor).
# ---------------------------------------------------------------------------
MONEYFLOW_UNIT_CONTRACT: dict[str, dict[str, object]] = {
    "net_mf_amount_cny": {"unit": "yuan", "scale_factor": 1.0, "source_field": "net_mf_amount", "required": True},
    "net_mf_volume_shares": {"unit": "shares", "scale_factor": 1.0, "source_field": "net_mf_vol", "required": True},
    "buy_lg_vol": {"unit": "shares", "scale_factor": 1.0, "source_field": "buy_lg_vol", "required": False},
    "sell_lg_vol": {"unit": "shares", "scale_factor": 1.0, "source_field": "sell_lg_vol", "required": False},
    "trade_count": {"unit": "count", "scale_factor": 1.0, "source_field": "trade_count", "required": False},
}




@dataclass(frozen=True)
class DataRequest:
    start: str | None = None
    end: str | None = None
    stock_codes: tuple[str, ...] = ()
    columns: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        start: str | None = None,
        end: str | None = None,
        stock_codes: Iterable[str] | None = None,
        columns: Iterable[str] | None = None,
    ) -> "DataRequest":
        return cls(start, end, tuple(stock_codes or ()), tuple(columns or ()))


@dataclass(frozen=True)
class DatasetContract:
    dataset_id: str
    schema_version: str
    primary_key: tuple[str, ...]
    required_columns: tuple[str, ...]
    known_at_policy: str
    unit_contract: str
    pit_quality: str


@dataclass(frozen=True)
class ReadRecord:
    dataset_id: str
    request: dict[str, object]
    paths: tuple[str, ...]
    row_count: int
    date_min: str | None
    date_max: str | None
    status: str
    issues: tuple[str, ...]
    unit_contract: str = ""

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


CONTRACTS: dict[str, DatasetContract] = {
    "stock_daily": DatasetContract(
        "stock_daily", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "open", "high", "low", "close", "volume_shares", "amount_cny", "vwap"),
        "T_CLOSE", "prices=CNY/share; volume_shares=shares; amount_cny=CNY; vwap=CNY/share", "PASS",
    ),
    "daily_basic": DatasetContract(
        "daily_basic", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "pb", "circ_mv_cny", "turnover_rate_f_pct"),
        "T_AFTER_CLOSE_POLICY", "circ_mv_cny=CNY; turnover_rate_f_pct=percentage points", "PASS",
    ),
    "moneyflow": DatasetContract(
        "moneyflow", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares"),
        "T_AFTER_CLOSE_POLICY", "net_mf_amount_cny=CNY; net_mf_volume_shares=shares", "PASS",
    ),
    "stk_limit": DatasetContract(
        "stk_limit", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "up_limit", "down_limit"),
        "T_PREOPEN", "prices=CNY/share", "PASS",
    ),
    "stock_basic": DatasetContract(
        "stock_basic", "local_tushare/1.0", ("stock_code",),
        ("stock_code", "is_st_static"),
        "STATIC_SNAPSHOT", "static security metadata", "WARN",
    ),
    "trade_calendar": DatasetContract(
        "trade_calendar", "local_tushare/1.0", ("exchange", "trade_date"),
        ("exchange", "trade_date", "is_open"),
        "T_PREOPEN", "calendar flags", "PASS",
    ),
    "benchmark_csi300": DatasetContract(
        "benchmark_csi300", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "benchmark_csi500": DatasetContract(
        "benchmark_csi500", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "benchmark_csi800": DatasetContract(
        "benchmark_csi800", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "benchmark_csi2000": DatasetContract(
        "benchmark_csi2000", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "benchmark_csi1000": DatasetContract(
        "benchmark_csi1000", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "industry_pit": DatasetContract(
        "industry_pit", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "industry_l2"), "T_CLOSE", "SW2021 industry membership", "PASS",
    ),
    "option_pcr": DatasetContract(
        "option_pcr", "local_tushare/1.0", ("trade_date",),
        ("trade_date", "pcr_volume"), "T_AFTER_CLOSE_POLICY", "PCR ratio", "WARN",
    ),
    "lhb_detail_summary": DatasetContract(
        "lhb_detail_summary", "local_tushare/1.0", ("stock_code", "trade_date", "event_id"),
        ("stock_code", "trade_date", "event_id", "net_buy_cny", "float_mv_cny", "inst_hint"),
        "T_AFTER_CLOSE_POLICY", "event amounts=CNY", "WARN",
    ),
    "e5c_factor_cache": DatasetContract(
        "e5c_factor_cache", "local_artifact/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20"),
        "T_AFTER_CLOSE_POLICY", "factor scores", "WARN",
    ),
    "universe_csi300": DatasetContract(
        "universe_csi300", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi300_pit": DatasetContract(
        "universe_csi300_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi500": DatasetContract(
        "universe_csi500", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi500_pit": DatasetContract(
        "universe_csi500_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi800": DatasetContract(
        "universe_csi800", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi800_pit": DatasetContract(
        "universe_csi800_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi2000": DatasetContract(
        "universe_csi2000", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi2000_pit": DatasetContract(
        "universe_csi2000_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi1000": DatasetContract(
        "universe_csi1000", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi1000_pit": DatasetContract(
        "universe_csi1000_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi_all": DatasetContract(
        "universe_csi_all", "local_tushare/1.0", ("stock_code",),
        ("stock_code",),
        "SNAPSHOT_ASOF_APPROXIMATE", "constituent snapshot", "WARN",
    ),
    "universe_csi_all_pit": DatasetContract(
        "universe_csi_all_pit", "local_tushare/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "approximate all-A from stock_basic", "WARN",
    ),
    "gdhs_daily": DatasetContract(
       "gdhs_daily", "local_tushare/1.1", ("stock_code", "trade_date"),
       ("stock_code", "trade_date", "source_ann_date", "source_end_date",
        "gdhs_count_current", "gdhs_change_pct", "holder_number_1q", "gdhs_age_days",
        "top10_source_ann_date", "top10_source_end_date",
        "top10_total_ratio", "top10_herfindahl", "top10_top1_ratio"),
       "T_AFTER_CLOSE_POLICY",
       "gdhs_count_current=count; holder_number_1q=count; gdhs_change_pct=percentage_points; "
       "gdhs_age_days=calendar_days; top10_*_ratio=percentage_points",
       "PASS",
   ),
    "fina_indicator": DatasetContract(
        "fina_indicator", "local_tushare/1.0", ("stock_code", "stat_date"),
        ("stock_code", "pub_date", "stat_date", "roe_waa", "netprofit_yoy", "ocf_to_profit"),
        "T_AFTER_CLOSE_POLICY",
        "financial indicator ratios as decimal; pub_date=datetime when report became available; stat_date=quarterly-end date",
        "WARN",
    ),
   "st_flags_pit": DatasetContract(
        "st_flags_pit", "local_tushare/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "is_st_pit"),
        "T_AFTER_CLOSE_POLICY",
        "is_st_pit=boolean PIT ST flag from namechange history",
        "PASS",
    ),
}


ALIASES = {
    "equity.daily_price": "stock_daily",
    "equity.daily_basic": "daily_basic",
    "equity.moneyflow": "moneyflow",
    "equity.price_limit": "stk_limit",
    "equity.security_snapshot": "stock_basic",
    "market.trade_calendar": "trade_calendar",
    "index.csi1000_daily": "benchmark_csi1000",
    "universe.csi1000": "universe_csi1000",
    "universe.csi1000_pit": "universe_csi1000_pit",
   "equity.st_flags_pit": "st_flags_pit",
   "gdhs.daily": "gdhs_daily",
    "fina.indicator": "fina_indicator",
   "daily_basic.turnover_rate_f": "daily_basic",
    "industry_pit.sw2021_membership_daily": "industry_pit",
    "event.lhb": "lhb_detail_summary",
    "factor.e5c": "e5c_factor_cache",
}


def canonical_dataset_id(dataset_id: str) -> str:
    return ALIASES.get(dataset_id, dataset_id)


def contract_for(dataset_id: str) -> DatasetContract:
    canonical = canonical_dataset_id(dataset_id)
    try:
        return CONTRACTS[canonical]
    except KeyError as exc:
        raise DataContractError(f"unsupported local dataset: {dataset_id}") from exc


def validate_contract(frame: pd.DataFrame, contract: DatasetContract, source: str) -> None:
    missing = sorted(set(contract.required_columns) - set(frame.columns))
    if missing:
        raise DataContractError(f"{source} missing required canonical columns: {missing}")
    if frame.empty:
        return
    if frame[list(contract.primary_key)].isna().any().any():
        raise DataContractError(f"{source} has null primary-key values: {contract.primary_key}")
    duplicate_count = int(frame.duplicated(list(contract.primary_key)).sum())
    if duplicate_count:
        raise DataContractError(f"{source} has {duplicate_count} duplicate rows on {contract.primary_key}")
