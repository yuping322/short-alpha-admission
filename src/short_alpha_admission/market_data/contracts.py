from __future__ import annotations

import numpy as np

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
        "stock_daily", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "open", "high", "low", "close", "volume_shares", "amount_cny", "vwap"),
        "T_CLOSE", "prices=CNY/share; volume_shares=shares; amount_cny=CNY; vwap=CNY/share", "PASS",
    ),
    "daily_basic": DatasetContract(
        "daily_basic", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "pb", "circ_mv_cny", "turnover_rate_f_pct"),
        "T_AFTER_CLOSE_POLICY", "circ_mv_cny=CNY; turnover_rate_f_pct=percentage points", "PASS",
    ),
    "moneyflow": DatasetContract(
        "moneyflow", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares"),
        "T_AFTER_CLOSE_POLICY", "net_mf_amount_cny=CNY; net_mf_volume_shares=shares", "PASS",
    ),
    "stk_limit": DatasetContract(
        "stk_limit", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "up_limit", "down_limit"),
        "T_PREOPEN", "prices=CNY/share", "PASS",
    ),
    "stock_basic": DatasetContract(
        "stock_basic", "market_data/1.0", ("stock_code",),
        ("stock_code", "is_st_static"),
        "STATIC_SNAPSHOT", "static security metadata", "WARN",
    ),
    "trade_calendar": DatasetContract(
        "trade_calendar", "market_data/1.0", ("exchange", "trade_date"),
        ("exchange", "trade_date", "is_open"),
        "T_PREOPEN", "calendar flags", "PASS",
    ),
    "benchmark_csi1000": DatasetContract(
        "benchmark_csi1000", "market_data/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "benchmark_zz500": DatasetContract(
        "benchmark_zz500", "market_data/1.0", ("trade_date",),
        ("trade_date", "close", "daily_return"),
        "T_CLOSE", "prices=CNY/index point; daily_return=decimal", "PASS",
    ),
    "industry_l1_pit": DatasetContract(
        "industry_l1_pit", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "industry_l1", "known_at"),
        "T_AFTER_CLOSE_POLICY", "SW2021 level 1 as observed", "PASS",
    ),
    "admitted_factor_pit": DatasetContract(
        "admitted_factor_pit", "market_data/1.0", ("stock_code", "trade_date", "factor_id"),
        ("stock_code", "trade_date", "factor_id", "factor_value", "eligible", "adj_scale", "known_at"),
        "T_AFTER_CLOSE_POLICY", "admitted factor and continuous price scale", "PASS",
    ),
    "industry_pit": DatasetContract(
        "industry_pit", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "industry_l2"), "T_CLOSE", "SW2021 industry membership", "PASS",
    ),
    "option_pcr": DatasetContract(
        "option_pcr", "market_data/1.0", ("trade_date",),
        ("trade_date", "pcr_volume"), "T_AFTER_CLOSE_POLICY", "PCR ratio", "WARN",
    ),
    "lhb_detail_summary": DatasetContract(
        "lhb_detail_summary", "market_data/1.0", ("stock_code", "trade_date", "event_id"),
        ("stock_code", "trade_date", "event_id", "net_buy_cny", "float_mv_cny", "inst_hint"),
        "T_AFTER_CLOSE_POLICY", "event amounts=CNY", "WARN",
    ),
    "universe_csi1000": DatasetContract(
        "universe_csi1000", "market_data/1.0", ("stock_code",),
        ("stock_code",),
        "T_AFTER_CLOSE_POLICY", "PIT constituent snapshot", "PASS",
    ),
    "universe_csi1000_pit": DatasetContract(
        "universe_csi1000_pit", "market_data/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi500_pit": DatasetContract(
        "universe_csi500_pit", "market_data/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "universe_csi300_pit": DatasetContract(
        "universe_csi300_pit", "market_data/1.0", ("snapshot_date", "stock_code"),
        ("snapshot_date", "stock_code", "weight"),
        "T_AFTER_CLOSE_POLICY", "weight=percentage points", "PASS",
    ),
    "rfscore7_financials": DatasetContract(
        "rfscore7_financials", "market_data/1.0", ("stock_code", "stat_date", "pub_date"),
        ("stock_code", "stat_date", "pub_date", "roa_pct", "operating_cashflow_cny",
         "total_assets_cny", "non_current_liabilities_cny", "gross_margin_pct", "revenue_cny"),
        "T_AFTER_CLOSE_POLICY", "financial amounts=CNY; ratios=percentage points; flows=single quarter", "WARN",
    ),
    "fund_position_disclosures": DatasetContract(
        "fund_position_disclosures", "market_data/1.0", ("fund_id", "stock_code", "report_date", "pub_date"),
        ("fund_id", "stock_code", "report_date", "pub_date", "float_pct"),
        "T_AFTER_CLOSE_POLICY", "float_pct=percent of stock free float; fund_id=deduplicated active portfolio", "WARN",
    ),
    "rfscore7_csi300": DatasetContract(
        "rfscore7_csi300", "market_data/1.0", ("trade_date",), ("trade_date",),
        "T_CLOSE", "index high/low=points; PE=ratio", "WARN",
    ),
    "rfscore7_pmi": DatasetContract(
        "rfscore7_pmi", "market_data/1.0", ("pub_date",), ("pub_date", "pmi"),
        "T_AFTER_CLOSE_POLICY", "PMI=0–100", "WARN",
    ),
    "gdhs_daily": DatasetContract(
       "gdhs_daily", "market_data/1.1", ("stock_code", "trade_date"),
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
        "fina_indicator", "market_data/1.0", ("stock_code", "stat_date"),
        ("stock_code", "pub_date", "stat_date", "roe_waa", "netprofit_yoy", "ocf_to_profit"),
        "T_AFTER_CLOSE_POLICY",
        "roe_waa=percentage_points; netprofit_yoy=percentage_points; "
        "grossprofit_margin=percentage_points; ocf_to_profit=dimensionless_ratio; "
        "pub_date=datetime when report became available; stat_date=quarterly-end date",
        "WARN",
    ),
    "ah_share_comparison": DatasetContract(
        "ah_share_comparison", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "hk_code", "trade_date", "a_close", "h_close", "ah_ratio"),
        "T_AFTER_CLOSE_POLICY", "ah_ratio=A price divided by converted H price",
        "PASS",
    ),
   "st_flags_pit": DatasetContract(
        "st_flags_pit", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "is_st_pit"),
        "T_AFTER_CLOSE_POLICY",
        "is_st_pit=boolean PIT ST flag from namechange history",
        "PASS",
    ),
    "etf_daily": DatasetContract(
        "etf_daily", "market_data/1.0", ("trade_date",),
        ("trade_date",),
        "T_AFTER_CLOSE_POLICY",
        "close/open=CNY ETF price per share for orthogonal ETF sleeves",
        "PASS",
    ),
    "us_spy_daily_pit": DatasetContract(
        "us_spy_daily_pit", "market_data/1.0", ("trade_date",),
        ("trade_date", "SPY"),
        "T_AFTER_CLOSE_POLICY",
        "SPY=USD prior-day US close strictly before A-share open",
        "PASS",
    ),
    "cboe_vix_daily_pit": DatasetContract(
        "cboe_vix_daily_pit", "market_data/1.0", ("trade_date",),
        ("trade_date", "VIX"),
        "T_AFTER_CLOSE_POLICY",
        "VIX=CBOE VIX prior-day US close strictly before A-share open",
        "PASS",
    ),
    "index_rebalance_announcements_pit": DatasetContract(
        "index_rebalance_announcements_pit", "market_data/1.0", ("trade_date", "index_code", "stock_code"),
        ("trade_date", "index_code", "stock_code"),
        "T_AFTER_CLOSE_POLICY",
        "CSI 1000 / CSI 300 semi-annual rebalance announcement PIT events",
        "PASS",
    ),
    "repurchase": DatasetContract(
        "repurchase", "market_data/1.0", ("stock_code", "trade_date"),
        ("stock_code", "trade_date", "repurchase_amount"),
        "T_AFTER_CLOSE_POLICY",
        "repurchase_amount=CNY yuan; trade_date=Tushare ann_date (strict PIT announcement date)",
        "WARN",
    ),
    "financial_balance": DatasetContract(
        "financial_balance", "market_data/1.0", ("stock_code", "stat_date"),
        ("stock_code", "pub_date", "stat_date", "inventory", "accounts_receivable"),
        "T_AFTER_CLOSE_POLICY",
        "inventory=CNY yuan; accounts_receivable=CNY yuan; "
        "pub_date=datetime when balance sheet became available; stat_date=fiscal period end date",
        "WARN",
    ),
    "financial_income": DatasetContract(
        "financial_income", "market_data/1.0", ("stock_code", "stat_date"),
        ("stock_code", "pub_date", "stat_date", "operating_revenue"),
        "T_AFTER_CLOSE_POLICY",
        "operating_revenue=CNY yuan; "
        "pub_date=datetime when income statement became available; stat_date=fiscal period end date",
        "WARN",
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
    "index.csi500_daily": "benchmark_zz500",
    "universe.csi1000": "universe_csi1000",
    "universe.csi1000_pit": "universe_csi1000_pit",
    "universe.csi500_pit": "universe_csi500_pit",
   "equity.st_flags_pit": "st_flags_pit",
   "gdhs.daily": "gdhs_daily",
    "fina.indicator": "fina_indicator",
   "daily_basic.turnover_rate_f": "daily_basic",
    "industry_pit.sw2021_membership_daily": "industry_pit",
    "event.lhb": "lhb_detail_summary",
    "event.repurchase": "repurchase",
    "pit.financial_balance": "financial_balance",
    "pit.financial_income": "financial_income",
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


def validate_moneyflow_units(frame: pd.DataFrame) -> list[str]:
    """Validate MONEYFLOW_UNIT_CONTRACT invariants at runtime."""
    issues: list[str] = []
    if frame is None or frame.empty:
        return issues
    for col, spec in MONEYFLOW_UNIT_CONTRACT.items():
        if col not in frame.columns:
            continue
        vals = pd.to_numeric(frame[col], errors="coerce")
        if np.isinf(vals).any():
            issues.append(f"{col}:non_finite")
        unit = str(spec.get("unit", ""))
        if unit in {"shares", "lots"} and not col.startswith("net_") and (vals.dropna() < 0).any():
            issues.append(f"{col}:negative_volume")
        if unit == "cny" and not col.startswith("net_") and (vals.dropna() < 0).any():
            issues.append(f"{col}:negative_amount")
    return issues


POLICY_HOURS = {
    "T_PREOPEN": 8,
    "T_CLOSE": 16,
    "T_AFTER_CLOSE_POLICY": 20,
    "STATIC_SNAPSHOT": 20,
    "SNAPSHOT_ASOF_APPROXIMATE": 20,
}


def latest_feed_policy(dataset_ids: list[str]) -> str:
    """Resolve the most conservative availability policy across required feeds."""
    return max((contract_for(name).known_at_policy for name in dataset_ids), key=POLICY_HOURS.__getitem__)


def policy_known_at(dataset_ids: list[str], dates: pd.Series) -> pd.Series:
    hour = POLICY_HOURS[latest_feed_policy(dataset_ids)]
    base = pd.to_datetime(dates, errors="raise").dt.normalize()
    return base.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=hour)
