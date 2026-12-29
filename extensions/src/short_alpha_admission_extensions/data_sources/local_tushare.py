from __future__ import annotations

import hashlib
import json
import time as _time_module
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from short_alpha_admission.market_data.contracts import (
    DataContractError,
    DataRequest,
    ReadRecord,
    canonical_dataset_id,
    contract_for,
    policy_known_at,
    validate_contract,
)
from short_alpha_admission.data import is_a_share_stock_code, normalize_stock_code
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.refresh.receipts import receipt_for


class FinancialHistoryRequest(DataRequest):
    """Opt-in announcement history for multi-day consumers, not an end-date snapshot."""


def request_contract(canonical, request):
    contract = contract_for(canonical)
    if isinstance(request, FinancialHistoryRequest):
        if canonical not in {"fina_indicator", "financial_balance", "financial_income"}:
            raise DataContractError("expected financial history dataset")
        return replace(contract, primary_key=("stock_code", "stat_date", "pub_date"))
    return contract


class LocalTushareProvider:
    """Read-only adapter over the canonical local Tushare-oriented cache.

    The source files are intentionally never rewritten.  All unit conversion and
    PIT labels are applied in memory and every actual source file is recorded.
    """

    provider_id = "local_tushare"
    api_version = "1.0"
    carry_forward_sources = {
        "industry_pit", "industry_pit.sw2021_membership_daily",
        "universe_csi1000_pit", "universe.csi1000_pit",
        "universe_csi500_pit", "universe.csi500_pit", "st_flags_pit",
        "universe_csi300_pit", "rfscore7_financials",
        "rfscore7_pmi",
        "fund_position_disclosures",
        "fina_indicator", "fina.indicator", "lhb_detail_summary", "repurchase",
        "financial_balance", "pit.financial_balance",
        "financial_income", "pit.financial_income",
        "us_spy_daily_pit", "cboe_vix_daily_pit", "index_rebalance_announcements_pit",
    }

    _SOURCE_LAYOUTS = {
        "stock_daily": ("stocks/stock_daily_full.parquet", "daily_refresh/stock_daily"),
        "benchmark_csi1000": ("benchmark/benchmark_csi1000.parquet",),
        "benchmark_zz500": ("benchmark/benchmark_zz500.parquet",),
        "daily_basic": ("tushare/daily_basic/all_daily_basic.parquet", "daily_refresh/daily_basic"),
        "daily_basic.turnover_rate_f": ("tushare/daily_basic/all_daily_basic.parquet", "daily_refresh/daily_basic"),
        "stk_limit": ("tushare/stk_limit/stk_limit_full.parquet", "daily_refresh/stk_limit"),
        "moneyflow": ("tushare/moneyflow/moneyflow_full.parquet", "daily_refresh/moneyflow"),
        "lhb_detail_summary": ("tushare/lhb_detail/lhb_detail_full.parquet", "daily_refresh/lhb_detail_summary"),
        "repurchase": ("tushare/repurchase/repurchase.parquet", "daily_refresh/repurchase"),
        "industry_pit": ("industry_pit/sw2021_membership_daily.parquet", "daily_refresh/industry_pit"),
        "industry_pit.sw2021_membership_daily": ("industry_pit/sw2021_membership_daily.parquet", "daily_refresh/industry_pit"),
        "option_pcr": ("cross_asset/option_pcr.parquet",),
        "stock_basic": ("tushare/stock_basic/static.parquet",),
        "st_flags_pit": ("tushare/namechange",),
        "fina_indicator": ("tushare/fina_indicator",),
        "fina.indicator": ("tushare/fina_indicator",),
        "financial_balance": ("tushare/financial_balance", "financial_balance"),
        "pit.financial_balance": ("tushare/financial_balance", "financial_balance"),
        "financial_income": ("tushare/financial_income", "financial_income"),
        "pit.financial_income": ("tushare/financial_income", "financial_income"),
        "gdhs.daily": ("tushare/gdhs_daily_rebuilt.parquet",),
        "universe.csi1000_pit": ("tushare/index_weight/csi1000_pit.parquet",),
        "universe_csi1000_pit": ("tushare/index_weight/csi1000_pit.parquet",),
        "universe.csi500_pit": ("tushare/index_weight/csi500_pit.parquet",),
        "universe_csi500_pit": ("tushare/index_weight/csi500_pit.parquet",),
        "universe_csi300_pit": ("tushare/index_weight/csi300_pit.parquet",),
        "rfscore7_financials": ("research/rfscore7_financials.parquet",),
        "rfscore7_csi300": ("research/rfscore7_csi300.parquet",),
        "rfscore7_pmi": ("research/rfscore7_pmi.parquet",),
        "rfscore7_minute_bars": ("research/rfscore7_minute_bars",),
        "fund_position_disclosures": ("research/fund_position_disclosures.parquet",),
        "ah_share_comparison": ("research/ah_share_comparison.parquet",),
        "etf_daily": ("orthogonal/c2_inputs/etf_closes.parquet",),
        "us_spy_daily_pit": ("orthogonal/c2_inputs/us_macro.parquet",),
        "cboe_vix_daily_pit": ("orthogonal/c2_inputs/us_macro.parquet",),
        "index_rebalance_announcements_pit": (
            "orthogonal/index_rebalance_events.csv",
            "orthogonal/index_rebalance_events.parquet",
        ),
    }

    _SOURCE_COLUMNS = {
        "stock_daily": {"trade_date", "close"},
        "benchmark_csi1000": {"trade_date", "close", "daily_return"},
        "benchmark_zz500": {"trade_date", "close", "daily_return"},
        "daily_basic": {"trade_date"},
        "daily_basic.turnover_rate_f": {"trade_date", "turnover_rate_f"},
        "stk_limit": {"trade_date"},
        "moneyflow": {"trade_date"},
        "fina_indicator": {"stock_code", "pub_date", "stat_date"},
        "fina.indicator": {"stock_code", "pub_date", "stat_date"},
        "financial_balance": {"stock_code", "pub_date", "stat_date", "inventory", "accounts_receivable"},
        "pit.financial_balance": {"stock_code", "pub_date", "stat_date", "inventory", "accounts_receivable"},
        "financial_income": {"stock_code", "pub_date", "stat_date", "operating_revenue"},
        "pit.financial_income": {"stock_code", "pub_date", "stat_date", "operating_revenue"},
        "lhb_detail_summary": {"上榜日", "代码"},
        "repurchase": {"trade_date", "stock_code"},
        "industry_pit": {"trade_date"},
        "industry_pit.sw2021_membership_daily": {"trade_date"},
        "option_pcr": {"trade_date", "pcr_volume"},
        "gdhs.daily": {"trade_date", "source_ann_date", "source_end_date", "gdhs_count_current"},
        "universe.csi1000_pit": {"snapshot_date", "stock_code", "weight"},
        "universe_csi1000_pit": {"snapshot_date", "stock_code", "weight"},
        "universe.csi500_pit": {"snapshot_date", "stock_code", "weight"},
        "universe_csi500_pit": {"snapshot_date", "stock_code", "weight"},
        "universe_csi300_pit": {"snapshot_date", "stock_code", "weight"},
        "rfscore7_financials": set(contract_for("rfscore7_financials").required_columns),
        "rfscore7_csi300": {"trade_date"},
        "rfscore7_pmi": {"pub_date", "pmi"},
        "rfscore7_minute_bars": {"bar_end", "high", "low", "close", "amount_cny", "volume_shares"},
        "fund_position_disclosures": set(contract_for("fund_position_disclosures").required_columns),
        "ah_share_comparison": set(contract_for("ah_share_comparison").required_columns),
    }

    def __init__(self, root: Path, *, strict: bool = True) -> None:
        root = Path(root).resolve()
        self.root = root
        self.data_root = root / "data" if (root / "data").exists() else root
        self.strict = strict
        self._cache: dict[tuple[object, ...], pd.DataFrame] = {}
        self._records: list[ReadRecord] = []
        self._paths: set[Path] = set()
        self._missing_by_source: dict[str, tuple[int, int]] = {}
        self._fetched_at: dict[str, float] = {}
        self._source_file_mtimes: dict[str, list[dict[str, object]]] = {}
        self._source_file_hash_cache: dict[str, str] = {}
        self._source_file_hash_signature: tuple[tuple[str, int, int], ...] | None = None
        self._coverage_cache_signature: tuple[tuple[str, int, int], ...] | None = None
        self._coverage_cache: list[dict[str, object]] = []

    def fetched_at(self, dataset_id: str) -> float | None:
        canonical = canonical_dataset_id(dataset_id)
        return self._fetched_at.get(canonical)

    def source_files(self, logical_name: str) -> list[Path]:
        candidates = [self.data_root / item for item in self._SOURCE_LAYOUTS.get(logical_name, ())]
        matches: list[Path] = []
        for candidate in candidates:
            if candidate is None:
                continue
            if candidate.is_file():
                matches.append(candidate)
            elif candidate.is_dir():
                matches.extend(sorted(candidate.rglob("*.parquet")))
        return matches

    def _sha256(self, path: Path) -> str:
        """Hash one source file through the shared filesystem helper.

        Keeping this as a method makes the snapshot cache observable and
        replaceable in tests without changing the hash contract.
        """
        return sha256_file(path)

    def source_required_columns(self, logical_name: str) -> set[str]:
        return set(self._SOURCE_COLUMNS.get(logical_name, ()))

    def source_coverage_issues(
        self,
        logical_name: str,
        start: str,
        end: str | None,
        spec: dict[str, object],
    ) -> list[str]:
        """Validate partition coverage for runtime-required PIT sources."""
        if logical_name != "st_flags_pit":
            return []
        universe = str(spec.get("coverage_universe", ""))
        if not universe:
            return ["pit_coverage_universe_not_declared"]
        lookback_days = int(spec.get("coverage_lookback_calendar_days", 0) or 0)  # type: ignore[call-overload]
        coverage_start = str((pd.Timestamp(start) - pd.Timedelta(days=lookback_days)).date())
        if universe == "stock_daily":
            history = self.read("stock_daily", DataRequest.build(coverage_start, end))
        elif universe == "ah_share_comparison":
            history = self.read(universe, DataRequest.build(coverage_start, end))
        else:
            history = self.universe_history(universe, coverage_start, end)
        if history.empty or "stock_code" not in history.columns:
            return [f"pit_coverage_universe_empty:{universe}"]

        from .pit_st import pit_st_source_paths

        codes = sorted({
            code for code in history["stock_code"].map(normalize_stock_code).dropna()
            if code
        })
        paths = pit_st_source_paths(self.data_root, codes)
        missing: list[str] = []
        invalid: list[str] = []
        required = {"name", "start_date", "end_date"}
        for code, path in zip(codes, paths, strict=True):
            if not path.is_file():
                missing.append(code)
                continue
            try:
                parquet = pq.ParquetFile(path)
                if parquet.metadata.num_rows < 1 or not required.issubset(parquet.schema.names):
                    invalid.append(code)
            except (OSError, ValueError, TypeError, pa.ArrowException):
                invalid.append(code)

        issues: list[str] = []
        if missing:
            issues.extend([
                f"pit_namechange_missing:{len(missing)}",
                f"pit_namechange_missing_examples:{','.join(missing[:10])}",
            ])
        if invalid:
            issues.extend([
                f"pit_namechange_invalid:{len(invalid)}",
                f"pit_namechange_invalid_examples:{','.join(invalid[:10])}",
            ])
        return issues

    def published_at(self, dataset_id: str) -> float | None:
        """Read explicit vendor/release publication metadata when supplied.

        A refresh job may provide ``data/source_publish_times.json`` mapping
        canonical dataset IDs to ISO-8601 timestamps.  The local read clock
        is deliberately not accepted as PIT evidence.
        """
        metadata = self.data_root / "source_publish_times.json"
        if not metadata.exists():
            return None
        try:
            payload = json.loads(metadata.read_text(encoding="utf-8"))
            receipt = receipt_for(payload, canonical_dataset_id(dataset_id))
            value = receipt.get("published_at") if isinstance(receipt, dict) else None
            return pd.Timestamp(value).timestamp() if value is not None else None
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None

    def publication_receipt(self, dataset_id: str, trade_date: str | None = None) -> dict[str, object] | None:
        """Return an auditable receipt, optionally for one exact trade date.

        A date-specific lookup is required for event feeds.  Looking only at
        the most recent successful refresh can accidentally approve a stale
        same-day overlay after a later backfill for another date.
        """
        metadata = self.data_root / "source_publish_times.json"
        if not metadata.exists():
            return None
        try:
            payload = json.loads(metadata.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None
        return receipt_for(payload, canonical_dataset_id(dataset_id), trade_date)


    def source_file_mtimes(self, dataset_id: str) -> list[dict[str, object]]:
        """Return list of {path, mtime_utc_iso} dicts for the dataset source files.

        This establishes the earliest possible bound on data availability:
        the file modification time on disk means the data existed no later than that.
        """
        canonical = canonical_dataset_id(dataset_id)
        return list(self._source_file_mtimes.get(canonical, []))

    def _record_source_file_mtimes(self, dataset_id: str, paths: list[Path]) -> None:
        """Record file availability bounds for every source file actually read."""
        from datetime import timezone

        records: list[dict[str, object]] = []
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            records.append({
                "path": str(path.relative_to(self.root)) if path.is_relative_to(self.root) else str(path),
                "mtime_utc_iso": pd.Timestamp(stat.st_mtime, unit="s", tz=timezone.utc).isoformat(timespec="seconds"),
                "mtime_local_asia_shanghai": pd.Timestamp(stat.st_mtime, unit="s", tz="Asia/Shanghai").isoformat(timespec="seconds"),
            })
        self._source_file_mtimes[canonical_dataset_id(dataset_id)] = records

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        canonical = canonical_dataset_id(dataset_id)
        key = (canonical, request.start, request.end, tuple(sorted(request.stock_codes)), tuple(request.columns), isinstance(request, FinancialHistoryRequest))
        if key in self._cache:
            return self._cache[key].copy()
        dispatch = {
            "stock_daily": self._stock_daily,
            "daily_basic": self._daily_basic,
            "moneyflow": self._moneyflow,
            "stk_limit": self._stk_limit,
            "stock_basic": self._stock_basic,
            "st_flags_pit": self._st_flags_pit,
            "trade_calendar": self._trade_calendar,
            "benchmark_csi1000": self._benchmark_csi1000,
            "benchmark_zz500": self._benchmark_zz500,
            "industry_pit": self._industry_pit,
            "option_pcr": self._option_pcr,
            "lhb_detail_summary": self._lhb_detail_summary,
            "repurchase": self._repurchase,
           "gdhs_daily": self._gdhs_daily,
            "fina_indicator": self._fina_indicator,
            "financial_balance": self._financial_balance,
            "financial_income": self._financial_income,
            "universe_csi1000_pit": self._universe_csi1000_pit,
            "universe_csi500_pit": self._universe_csi500_pit,
           "universe_csi300_pit": self._universe_csi300_pit,
           "rfscore7_financials": self._rfscore7_financials,
           "rfscore7_csi300": lambda req: self._research_market("rfscore7_csi300", "trade_date", req),
           "rfscore7_pmi": lambda req: self._research_market("rfscore7_pmi", "pub_date", req),
           "fund_position_disclosures": self._fund_disclosures,
           "ah_share_comparison": self._ah_share_comparison,
           "etf_daily": self._etf_daily,
           "us_spy_daily_pit": self._us_spy_daily_pit,
           "cboe_vix_daily_pit": self._cboe_vix_daily_pit,
           "index_rebalance_announcements_pit": self._index_rebalance_announcements_pit,
       }
        if canonical not in dispatch:
            raise DataContractError(f"{self.provider_id} cannot read dataset {dataset_id}")
        frame, paths, issues = dispatch[canonical](request)
        self._fetched_at[canonical] = _time_module.time()
        contract = request_contract(canonical, request)
        validate_contract(frame, contract, canonical)
        self._record(canonical, request, frame, paths, issues)
        self._cache[key] = frame
        return frame.copy()

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        if pool != "csi1000":
            raise DataContractError(f"only csi1000 is implemented for local provider, got {pool!r}")
        # The static text snapshots are historical fallbacks and are not an
        # authoritative CSI1000 membership source.  A paper/release run must
        # use the point-in-time index_weight artifact whenever it exists so
        # every strategy sees the same membership as the health checks.
        pit_path = self.data_root / "tushare" / "index_weight" / "csi1000_pit.parquet"
        if pit_path.is_file():
            frame = pd.read_parquet(pit_path, columns=["snapshot_date", "stock_code"])
            frame["snapshot_date"] = pd.to_datetime(frame["snapshot_date"], errors="coerce")
            frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
            frame = frame.dropna(subset=["snapshot_date"])
            frame = frame[frame["stock_code"].astype(str).ne("")]
            limit = pd.Timestamp(as_of) if as_of else frame["snapshot_date"].max()
            eligible = frame.loc[frame["snapshot_date"].le(limit)]
            if eligible.empty:
                raise DataContractError(
                    f"canonical CSI1000 PIT membership has no snapshot as of {limit.date()}"
                )
            snapshot_date = eligible["snapshot_date"].max()
            codes = sorted(eligible.loc[
                eligible["snapshot_date"].eq(snapshot_date), "stock_code"
            ].dropna().unique())
            if len(codes) < 950:
                raise DataContractError(
                    f"canonical CSI1000 PIT snapshot is incomplete: "
                    f"date={snapshot_date.date()} count={len(codes)}"
                )
            request = DataRequest.build(end=str(limit.date()))
            self._record(
                "universe_csi1000", request,
                pd.DataFrame({"stock_code": codes, "snapshot_date": snapshot_date}),
                [pit_path], [],
            )
            return codes
        directory = self.data_root / "universe"
        candidates: list[tuple[pd.Timestamp, Path]] = []
        for path in directory.glob("csi1000_*.txt"):
            suffix = path.stem.removeprefix("csi1000_")
            parsed = pd.to_datetime(f"{suffix}-01" if len(suffix) == 7 else suffix, errors="coerce")
            if pd.notna(parsed):
                candidates.append((parsed, path))
        if not candidates:
            raise DataContractError(
                "canonical CSI1000 PIT membership is missing; static snapshots are not sufficient"
            )
        candidates.sort(key=lambda item: item[0])
        limit = pd.Timestamp(as_of) if as_of else candidates[-1][0]
        chosen = [item for item in candidates if item[0] <= limit]
        if not chosen:
            raise DataContractError(
                f"no CSI1000 universe snapshot is available as of {limit.date()}; "
                f"earliest snapshot is {candidates[0][0].date()}"
            )
        snapshot_date, path = chosen[-1]
        codes = [normalize_stock_code(value) for value in path.read_text(encoding="utf-8").splitlines()]
        codes = sorted({code for code in codes if code})
        if not codes:
            raise DataContractError(f"universe snapshot is empty: {path}")
        request = DataRequest.build(end=str(limit.date()))
        frame = pd.DataFrame({"stock_code": codes})
        self._record("universe_csi1000", request, frame, [path], [
            "universe_snapshot_asof_approximate",
            f"snapshot_date:{snapshot_date.date()}",
        ])
        return codes

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        if pool == "csi1000":
            return self.read("universe_csi1000_pit", DataRequest.build(start, end))
        if pool == "csi500":
            return self.read("universe_csi500_pit", DataRequest.build(start, end))
        if pool == "csi300":
            return self.read("universe_csi300_pit", DataRequest.build(start, end))
        raise DataContractError(f"unsupported local PIT universe {pool!r}")

    def _read_universe_pit(self, dataset_id: str, filename: str, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "tushare" / "index_weight" / filename
        if not path.exists():
            return self._empty(dataset_id), [], ["source_missing"]
        frame = pd.read_parquet(path)
        frame["snapshot_date"] = pd.to_datetime(frame["snapshot_date"], errors="coerce")
        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        start_ts = pd.Timestamp(request.start) if request.start else frame["snapshot_date"].min()
        end_ts = pd.Timestamp(request.end) if request.end else frame["snapshot_date"].max()
        prior = frame.loc[frame["snapshot_date"].lt(start_ts), "snapshot_date"].max()
        lower = prior if pd.notna(prior) else start_ts
        result = frame[frame["snapshot_date"].between(lower, end_ts)].copy()
        return result, [path], [] if not result.empty else ["no_rows"]

    def _universe_csi1000_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._read_universe_pit("universe_csi1000_pit", "csi1000_pit.parquet", request)

    def _universe_csi500_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._read_universe_pit("universe_csi500_pit", "csi500_pit.parquet", request)

    def _universe_csi300_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._read_universe_pit("universe_csi300_pit", "csi300_pit.parquet", request)

    def _rfscore7_financials(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "research" / "rfscore7_financials.parquet"
        if not path.is_file():
            return self._empty("rfscore7_financials"), [], ["source_missing"]
        columns = list(contract_for("rfscore7_financials").required_columns)
        frame = pd.read_parquet(path, columns=columns)
        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        for column in ("stat_date", "pub_date"):
            frame[column] = pd.to_datetime(frame[column], errors="raise").dt.normalize().astype("datetime64[ns]")
        for column in columns[3:]:
            frame[column] = pd.to_numeric(frame[column], errors="coerce").astype(float)
        if request.stock_codes:
            frame = frame.loc[frame.stock_code.isin(request.stock_codes)]
        if request.start:
            frame = frame.loc[frame.pub_date.ge(pd.Timestamp(request.start))]
        if request.end:
            frame = frame.loc[frame.pub_date.le(pd.Timestamp(request.end))]
        return frame, [path], [] if not frame.empty else ["no_rows"]

    def _research_market(self, dataset: str, date_key: str, request: DataRequest):
        paths = self.source_files(dataset)
        if not paths:
            return self._empty(dataset), [], ["source_missing"]
        frame = pd.read_parquet(paths[0])
        frame[date_key] = pd.to_datetime(frame[date_key], errors="raise").dt.normalize().astype("datetime64[ns]")
        if request.start:
            frame = frame.loc[frame[date_key].ge(pd.Timestamp(request.start))]
        if request.end:
            frame = frame.loc[frame[date_key].le(pd.Timestamp(request.end))]
        return frame, paths, [] if not frame.empty else ["no_rows"]

    def _ah_share_comparison(self, request: DataRequest):
        frame, paths, issues = self._research_market("ah_share_comparison", "trade_date", request)
        frame["stock_code"] = frame.stock_code.map(normalize_stock_code)
        if request.stock_codes:
            frame = frame.loc[frame.stock_code.isin(request.stock_codes)]
        if not frame.empty:
            prices = frame[["a_close", "h_close", "ah_ratio"]].apply(pd.to_numeric, errors="coerce")
            valid = (
                np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
                & frame.stock_code.map(is_a_share_stock_code)
                & frame.hk_code.astype(str).str.fullmatch(r"\d{5}\.HK")
            )
            if not valid.all():
                raise DataContractError("A/H data requires valid paired codes, prices and same-currency ratios")
            frame[prices.columns] = prices
        return frame, paths, issues

    def _fund_disclosures(self, request: DataRequest):
        frame, paths, issues = self._research_market("fund_position_disclosures", "pub_date", request)
        frame["stock_code"] = frame.stock_code.map(normalize_stock_code)
        frame["report_date"] = pd.to_datetime(frame.report_date, errors="raise").dt.normalize()
        if request.stock_codes:
            frame = frame.loc[frame.stock_code.isin(request.stock_codes)]
        return frame, paths, issues

    def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
        return policy_known_at(dataset_ids, dates)

    def snapshot(self) -> dict[str, object]:
        source_files = []
        source_file_mtimes = {}
        current_paths = sorted(self._paths)
        signature = tuple(
            (str(path), path.stat().st_mtime_ns, path.stat().st_size)
            for path in current_paths if path.exists()
        )
        if signature != self._source_file_hash_signature:
            self._source_file_hash_cache = {
                str(path): self._sha256(path)
                for path in current_paths if path.exists()
            }
            self._source_file_hash_signature = signature
        for path in current_paths:
            if not path.exists():
                continue
            stat = path.stat()
            source_files.append({
                "path": str(path.relative_to(self.root)) if path.is_relative_to(self.root) else str(path),
                "byte_count": stat.st_size,
                "sha256": self._source_file_hash_cache[str(path)],
            })
        for ds_id, mt_list in self._source_file_mtimes.items():
            source_file_mtimes[ds_id] = mt_list
        payload = {"provider_id": self.provider_id, "api_version": self.api_version, "strict": self.strict,
                   "reads": [record.as_dict() for record in self._records], "source_files": source_files,
                   "coverage": self._coverage_rows(),
                   "source_file_mtimes": source_file_mtimes}

        encoded = repr(payload).encode("utf-8")
        return {"schema_version": "market_data_snapshot/1.0", "snapshot_sha256": hashlib.sha256(encoded).hexdigest(), **payload}

    def _coverage_rows(self) -> list[dict[str, object]]:
        signature = tuple(
            (repr(key), id(frame), len(frame))
            for key, frame in self._cache.items()
        )
        if signature == self._coverage_cache_signature:
            return list(self._coverage_cache)
        rows = []
        for key, frame in self._cache.items():
            dataset_id, start, end, codes, *_ = key
            if dataset_id not in {"daily_basic", "moneyflow", "stk_limit"} or frame.empty:
                continue
            price_key = ("stock_daily", start, end, codes)
            price_frames = [value for candidate, value in self._cache.items() if candidate[:4] == price_key]
            if not price_frames or price_frames[0].empty:
                continue
            price_frame = price_frames[0]
            reference_keys = set(map(tuple, price_frame[["stock_code", "trade_date"]].to_numpy()))
            covered_keys = set(map(tuple, frame[["stock_code", "trade_date"]].to_numpy())) & reference_keys
            coverage = len(covered_keys) / len(reference_keys)
            rows.append({"dataset_id": dataset_id, "reference_dataset": "stock_daily", "coverage": coverage,
                         "status": "PASS" if coverage >= 0.98 else "WARN", "reference_rows": len(reference_keys),
                         "covered_rows": len(covered_keys), "request_start": start, "request_end": end,
                         "requested_symbols": len(codes) if isinstance(codes, (list, tuple, set)) else 0})
        self._coverage_cache_signature = signature
        self._coverage_cache = list(rows)
        return rows

    def _stock_daily(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock("stocks", request, source="stock_daily", aggregate_name="stock_daily_full.parquet")
        if frame.empty:
            return self._empty("stock_daily"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        raw_volume = pd.to_numeric(frame["volume"], errors="coerce")
        raw_amount = pd.to_numeric(frame["amount"], errors="coerce")
        raw_vwap = pd.to_numeric(frame.get("vwap"), errors="coerce")
        frame["volume_shares"] = raw_volume * 100.0
        frame["amount_cny"] = raw_amount * 1_000.0
        pos_vol = frame["volume_shares"].where(frame["volume_shares"] > 0)
        pos_amt = frame["amount_cny"].where(frame["amount_cny"] > 0)
        derived_vwap = pos_amt / pos_vol
        if isinstance(raw_vwap, np.ndarray) or hasattr(raw_vwap, "where"):
            # VWAP column exists in source data — use it with sanity check
            vwap_cny = (raw_vwap * 10.0).where(raw_vwap > 0)
            mismatch = (vwap_cny / derived_vwap.where(derived_vwap > 0) - 1.0).abs()
            frame["vwap"] = vwap_cny.where(mismatch.le(0.05) | derived_vwap.isna(), derived_vwap)
        else:
            # No vwap column in source — derive from amount / volume
            frame["vwap"] = derived_vwap
            mismatch = pd.Series(dtype=float)
        frame = frame.dropna(subset=["trade_date", "stock_code"])
        keep = ["stock_code", "trade_date", "open", "high", "low", "close", "volume_shares", "amount_cny", "vwap", "pct_change", "pre_close"]
        return frame[[column for column in keep if column in frame.columns]], paths, self._price_issues(frame, mismatch) + self._missing_issue("stock_daily")

    def _daily_basic(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock("tushare/daily_basic", request, source="daily_basic", aggregate_name="all_daily_basic.parquet")
        if frame.empty:
            return self._empty("daily_basic"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        frame["circ_mv_cny"] = pd.to_numeric(frame.get("circ_mv"), errors="coerce") * 10_000.0
        frame["total_mv_cny"] = pd.to_numeric(frame.get("total_mv"), errors="coerce") * 10_000.0
        frame["turnover_rate_f_pct"] = pd.to_numeric(frame.get("turnover_rate_f", frame.get("turnover_rate")), errors="coerce")
        for _dv_col in ("dv_ttm", "dv_ratio"):
            if _dv_col in frame.columns:
                frame[_dv_col] = pd.to_numeric(frame[_dv_col], errors="coerce")
        keep = ["stock_code", "trade_date", "pb", "ps", "ps_ttm", "circ_mv_cny", "total_mv_cny", "turnover_rate_f_pct", "pe", "pe_ttm", "dv_ttm", "dv_ratio"]
        return frame[[column for column in keep if column in frame.columns]].dropna(subset=["trade_date", "stock_code"]), paths, self._missing_issue("daily_basic")

    def _moneyflow(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock("tushare/moneyflow", request, source="moneyflow", aggregate_name="moneyflow_full.parquet")
        if frame.empty:
            return self._empty("moneyflow"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        large = [f"{side}_{size}_amount_cny" for side in ("buy", "sell") for size in ("lg", "elg")]
        conversions = [(name, name.removesuffix("_cny"), 10_000) for name in large]
        conversions.extend([("net_mf_amount_cny", "net_mf_amount", 10_000),
                            ("net_mf_volume_shares", "net_mf_vol", 100)])
        for canonical, name, factor in conversions:
            values = pd.to_numeric(frame.get(canonical, pd.Series(np.nan, index=frame.index)), errors="coerce")
            if name in frame:
                values = values.fillna(pd.to_numeric(frame[name], errors="coerce") * factor)
            frame[canonical] = values
        keep = [*large, "stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares", "buy_lg_vol", "sell_lg_vol", "trade_count"]
        return frame[[column for column in keep if column in frame.columns]].dropna(subset=["trade_date", "stock_code"]), paths, self._missing_issue("moneyflow")

    def _stk_limit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock(
            "tushare/stk_limit", request, source="stk_limit",
            aggregate_name="stk_limit_full.parquet",
        )
        if frame.empty:
            return self._empty("stk_limit"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        keep = ["stock_code", "trade_date", "up_limit", "down_limit", "pre_close"]
        return frame[[column for column in keep if column in frame.columns]].dropna(subset=["trade_date", "stock_code"]), paths, self._missing_issue("stk_limit")

    def _stock_basic(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "tushare" / "stock_basic" / "static.parquet"
        if not path.exists():
            return self._empty("stock_basic"), [], ["source_missing"]
        frame = pd.read_parquet(path)
        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        frame["is_st_static"] = frame.get("name", pd.Series("", index=frame.index)).astype(str).str.contains(r"ST|\*ST", regex=True, na=False)
        return frame[[column for column in ["stock_code", "name", "list_date", "delist_date", "is_st_static"] if column in frame.columns]], [path], []

    def _st_flags_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        from .pit_st import build_pit_st_flags, pit_st_source_paths
        codes = list(request.stock_codes) if request.stock_codes else []
        if not codes:
            raise ValueError("st_flags_pit requires an explicit stock-code universe")
        frame = build_pit_st_flags(
            self.data_root, codes, start=request.start, end=request.end,
        )
        paths = list(pit_st_source_paths(self.data_root, codes))
        self._record_source_file_mtimes("st_flags_pit", paths)
        if frame.empty:
            return self._empty("st_flags_pit"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        return frame[["stock_code", "trade_date", "is_st_pit"]], paths, []

    def _trade_calendar(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "tushare" / "trade_cal" / "all.parquet"
        if not path.exists():
            return self._empty("trade_calendar"), [], ["source_missing"]
        frame = pd.read_parquet(path)
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        frame = self._date_filter(frame, request)
        columns = [column for column in ["exchange", "trade_date", "is_open", "pretrade_date"] if column in frame.columns]
        frame = frame[columns].copy()
        return frame.sort_values("trade_date").reset_index(drop=True), [path], []

    def _benchmark_csi1000(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "benchmark" / "benchmark_csi1000.parquet"
        if not path.exists():
            return self._empty("benchmark_csi1000"), [], ["source_missing"]
        frame = self._date_filter(pd.read_parquet(path), request)
        return frame, [path], []

    def _benchmark_zz500(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "benchmark" / "benchmark_zz500.parquet"
        if not path.exists():
            return self._empty("benchmark_zz500"), [], ["source_missing"]
        frame = self._date_filter(pd.read_parquet(path), request)
        return frame, [path], []

    def _industry_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "industry_pit" / "sw2021_membership_daily.parquet"
        overlay_dir = self.data_root / "daily_refresh" / "industry_pit"
        overlays = sorted(overlay_dir.glob("trade_date=*.parquet")) if overlay_dir.exists() else []
        if not path.exists() and not overlays:
            return self._empty("industry_pit"), [], ["source_missing"]
        wanted = ("trade_date", "stock_code", "ts_code", "industry_l2", "industry", "l2_name")
        point_request = bool(request.start and request.end and request.start == request.end)
        filters = [("trade_date", "<=", pd.Timestamp(request.end))] if point_request else None
        frames = []
        paths: list[Path] = []
        if path.exists():
            available = set(pq.read_schema(path).names)
            columns = [col for col in wanted if col in available]
            frames.append(pd.read_parquet(path, columns=columns or None, filters=filters))
            paths.append(path)
        for overlay in overlays:
            overlay_frame = pd.read_parquet(overlay)
            overlay_frame["trade_date"] = pd.to_datetime(overlay_frame["trade_date"], errors="coerce")
            if request.end:
                overlay_frame = overlay_frame.loc[overlay_frame["trade_date"].le(pd.Timestamp(request.end))]
            if not overlay_frame.empty:
                frames.append(overlay_frame)
                paths.append(overlay)
        if not frames:
            return self._empty("industry_pit"), paths, ["no_rows"]
        frame = pd.concat(frames, ignore_index=True, sort=False)
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        if "stock_code" not in frame:
            frame["stock_code"] = frame["ts_code"].map(normalize_stock_code)
        else:
            frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        ind_l2 = frame["industry_l2"] if "industry_l2" in frame.columns else pd.Series(pd.NA, index=frame.index)
        if "l2_name" in frame.columns:
            ind_l2 = ind_l2.fillna(frame["l2_name"])
        if "industry" in frame.columns:
            ind_l2 = ind_l2.fillna(frame["industry"])
        frame["industry_l2"] = ind_l2
        frame = frame.drop_duplicates(["stock_code", "trade_date"], keep="last")
        if point_request:
            target = pd.Timestamp(request.end)
            if request.stock_codes:
                frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
            # Industry membership changes infrequently.  Carrying the most
            # recent already-known membership forward is the PIT-correct
            # representation for a date after the latest vendor snapshot.
            frame = frame.sort_values(["stock_code", "trade_date"])
            frame = frame.groupby("stock_code", as_index=False).tail(1).copy()
            frame["industry_source_trade_date"] = frame["trade_date"]
            stale_mask = (target - frame["industry_source_trade_date"]).dt.days.gt(365)
            issues: list[str] = []
            if stale_mask.any():
                issues.append("industry_membership_stale_over_365d")
                frame = frame.loc[~stale_mask].copy()
            frame["trade_date"] = target
            if (frame["industry_source_trade_date"] < target).any():
                issues.append("industry_membership_carried_forward")
            keep = ["stock_code", "trade_date", "industry_l2", "industry_source_trade_date"]
            return frame[keep], paths, issues if not frame.empty else (issues or ["no_rows"])
        # The vendor membership is effective until the next change. Base and
        # overlay artifacts can leave gaps between snapshots, so materialise
        # every requested open date from the latest snapshot known on or before
        # that date. Never backfill before the first observation.
        end_ts = pd.Timestamp(request.end) if request.end else None
        start_ts = pd.Timestamp(request.start) if request.start else frame["trade_date"].min()
        if end_ts is not None and pd.notna(start_ts):
            calendar_path = self.data_root / "tushare" / "trade_cal" / "all.parquet"
            if calendar_path.exists():
                calendar = pd.read_parquet(calendar_path)
                calendar["trade_date"] = pd.to_datetime(calendar["trade_date"], errors="coerce")
                if "is_open" in calendar.columns:
                    calendar = calendar.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)]
                requested_dates = pd.DatetimeIndex(
                    calendar.loc[
                        calendar["trade_date"].ge(start_ts)
                        & calendar["trade_date"].le(end_ts),
                        "trade_date",
                    ].dropna().unique()
                ).sort_values()
            else:
                requested_dates = pd.bdate_range(start_ts, end_ts)
            target_codes = [
                normalize_stock_code(code) for code in request.stock_codes
            ] if request.stock_codes else sorted(frame["stock_code"].dropna().unique())
            target_codes = [code for code in target_codes if code]
            if target_codes and len(requested_dates):
                target_set = set(target_codes)
                source = frame.loc[
                    frame["stock_code"].isin(target_set),
                    ["stock_code", "trade_date", "industry_l2"],
                ].copy()
                if not source.empty:
                    source["industry_source_trade_date"] = source["trade_date"]
                    source = source.drop_duplicates(["stock_code", "trade_date"], keep="last")
                    target = pd.MultiIndex.from_product(
                        [target_codes, requested_dates], names=["stock_code", "trade_date"],
                    ).to_frame(index=False)
                    filled = pd.merge_asof(
                        target.sort_values(["trade_date", "stock_code"]),
                        source.sort_values(["trade_date", "stock_code"]),
                        on="trade_date", by="stock_code", direction="backward",
                    )
                    carried = filled["industry_source_trade_date"].lt(filled["trade_date"])
                    frame = filled.dropna(subset=["industry_l2"])
                else:
                    frame = self._empty("industry_pit")
        frame = self._date_filter(frame, request)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        issues = ["industry_membership_carried_forward"] if "carried" in locals() and carried.any() else []
        return frame[["stock_code", "trade_date", "industry_l2"]], paths, issues

    def _option_pcr(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "cross_asset" / "option_pcr.parquet"
        if not path.exists():
            return self._empty("option_pcr"), [], ["source_missing"]
        frame = self._date_filter(pd.read_parquet(path), request)
        clean = frame.dropna(subset=["trade_date", "pcr_volume"])
        if "underlying" in clean.columns and clean["underlying"].nunique(dropna=True) > 1:
            result = clean.groupby("trade_date", as_index=False).agg(
                pcr_volume=("pcr_volume", "mean"),
                pcr_underlying_count=("underlying", "nunique"),
            )
            return result, [path], ["source_publish_time_assumed", "cross_sectional_mean_across_underlyings"]
        result = clean.groupby("trade_date", as_index=False).agg(pcr_volume=("pcr_volume", "mean"))
        return result, [path], ["source_publish_time_assumed"]

    def _lhb_detail_summary(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        _mtimes = []
        directory = self.data_root / "tushare" / "lhb_detail"
        full = directory / "lhb_detail_full.parquet"
        paths = [full] if full.is_file() else []
        overlay_dir = self.data_root / "daily_refresh" / "lhb_detail_summary"
        overlays = sorted(overlay_dir.glob("trade_date=*.parquet")) if overlay_dir.exists() else []
        if not paths and not overlays:
            return self._empty("lhb_detail_summary"), [], ["source_missing"]
        frames = [pd.read_parquet(path) for path in paths]
        from datetime import timezone
        for _mtime_path in paths + overlays:
            _mtime_stat = _mtime_path.stat()
            _mtimes.append({
                "path": str(_mtime_path.relative_to(self.root)) if _mtime_path.is_relative_to(self.root) else str(_mtime_path),
                "mtime_utc_iso": pd.Timestamp(_mtime_stat.st_mtime, unit="s", tz=timezone.utc).isoformat(timespec="seconds"),
                "mtime_local_asia_shanghai": pd.Timestamp(_mtime_stat.st_mtime, unit="s", tz="Asia/Shanghai").isoformat(timespec="seconds"),
            })
        self._source_file_mtimes["lhb_detail_summary"] = _mtimes

        keep = ["stock_code", "trade_date", "event_id", "amount_cny", "net_buy_cny", "float_mv_cny", "inst_hint",
                "net_buy_ratio", "reason_text", "pct_change", "net_amount_ratio", "turnover_rate",
                "source_download_batch", "source_attempt_id", "source_payload_sha256"]
        if frames:
            raw = pd.concat(frames, ignore_index=True)
            raw["trade_date"] = pd.to_datetime(raw.get("上榜日"), errors="coerce")
            source_codes = raw.get("代码", pd.Series("", index=raw.index))
            raw = raw.loc[source_codes.map(is_a_share_stock_code)].copy()
            raw["stock_code"] = source_codes.loc[raw.index].map(normalize_stock_code)
            raw["net_buy_ratio"] = pd.to_numeric(raw.get("净买额占总成交比"), errors="coerce")
            raw["reason_text"] = raw.get("上榜原因", pd.Series(pd.NA, index=raw.index))
            raw["pct_change"] = pd.to_numeric(raw.get("涨跌幅"), errors="coerce")
            raw["net_amount_ratio"] = pd.to_numeric(raw.get("净买额占总成交比"), errors="coerce")
            raw["amount_cny"] = pd.to_numeric(raw.get("龙虎榜成交额"), errors="coerce")
            raw["net_buy_cny"] = pd.to_numeric(raw.get("龙虎榜净买额"), errors="coerce")
            raw["float_mv_cny"] = pd.to_numeric(raw.get("流通市值"), errors="coerce")
            raw["turnover_rate"] = pd.to_numeric(raw.get("换手率"), errors="coerce")
            raw["source_download_batch"] = raw.get("下载批次月", pd.Series(pd.NA, index=raw.index))
            raw["source_attempt_id"] = pd.NA
            raw["source_payload_sha256"] = pd.NA
            text = raw.get("解读", pd.Series("", index=raw.index)).astype(str)
            raw["inst_hint"] = text.str.contains("机构买入", na=False)
            identity = raw[["stock_code", "trade_date", "reason_text", "net_buy_cny", "float_mv_cny"]].apply(
                lambda column: column.map(lambda value: "" if pd.isna(value) else str(value))
            ).agg(lambda row: "\x1f".join(row.tolist()), axis=1)
            raw["event_id"] = "local:" + identity.map(
                lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]
            )
            base = raw[keep].dropna(subset=["trade_date", "stock_code"]).copy()
        else:
            base = pd.DataFrame(columns=keep)

        overlay_frames = [pd.read_parquet(path) for path in overlays]
        overlay = pd.concat(overlay_frames, ignore_index=True) if overlay_frames else pd.DataFrame(columns=keep)
        # The date in the overlay filename is authoritative even when its
        # parquet has zero rows.  Such a file is a tombstone proving the feed
        # was queried and the correct result was "no events"; it must suppress
        # base rows cached for the same date.
        overlay_dates = {
            pd.Timestamp(path.stem.removeprefix("trade_date="))
            for path in overlays
        }
        if overlay_dates:
            base = base.loc[~base["trade_date"].isin(overlay_dates)]
        if not overlay.empty:
            overlay["trade_date"] = pd.to_datetime(overlay["trade_date"], errors="coerce")
            source_codes = overlay["stock_code"]
            overlay = overlay.loc[source_codes.map(is_a_share_stock_code)].copy()
            overlay["stock_code"] = source_codes.loc[overlay.index].map(normalize_stock_code)
            overlay = overlay[[column for column in keep if column in overlay.columns]].dropna(subset=["trade_date", "stock_code"])
        result = pd.concat([base, overlay], ignore_index=True)
        result = self._date_filter(result, request)
        if request.stock_codes:
            result = result[result["stock_code"].isin(set(request.stock_codes))]
        if "net_buy_ratio" in result.columns and result["net_buy_ratio"].isna().all():
            result["net_buy_ratio"] = (
                pd.to_numeric(result.get("net_buy_cny"), errors="coerce")
                / result["float_mv_cny"].replace(0, pd.NA) * 100.0
            )
        all_paths = paths + overlays
        result.attrs["covered_dates"] = tuple(sorted(day.strftime("%Y-%m-%d") for day in overlay_dates))
        return result, all_paths, ["source_publish_time_assumed"]

    def _gdhs_daily(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        """Read the announcement-date point-in-time shareholder-count panel."""
        path = self.data_root / "tushare" / "gdhs_daily_rebuilt.parquet"
        if not path.exists():
            return self._empty("gdhs_daily"), [], ["source_missing"]
        keep = [
            "stock_code", "trade_date", "source_ann_date", "source_end_date",
            "gdhs_count_current", "gdhs_change_pct", "holder_number_1q", "gdhs_age_days",
            "top10_source_ann_date", "top10_source_end_date",
            "top10_total_ratio", "top10_herfindahl", "top10_top1_ratio",
        ]
        filters: list[tuple[str, str, object]] = []
        if request.start:
            filters.append(("trade_date", ">=", pd.Timestamp(request.start).date()))
        if request.end:
            filters.append(("trade_date", "<=", pd.Timestamp(request.end).date()))
        if request.stock_codes:
            filters.append(("stock_code", "in", list(request.stock_codes)))
        frame = pd.read_parquet(path, columns=keep, filters=filters or None)
        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        for column in (
            "trade_date", "source_ann_date", "source_end_date",
            "top10_source_ann_date", "top10_source_end_date",
        ):
            if column in frame.columns:
                frame[column] = pd.to_datetime(frame[column], errors="coerce")
        frame = self._date_filter(frame, request)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        if frame.empty:
            return self._empty("gdhs_daily"), [path], ["no_rows"]
        if "source_ann_date" in frame.columns:
            future_ann = frame["source_ann_date"].notna() & frame["source_ann_date"].gt(frame["trade_date"])
            if future_ann.any():
                raise DataContractError(
                    f"gdhs_daily PIT violation: {int(future_ann.sum())} rows have source_ann_date > trade_date"
                )
        issues = ["announcement_date_pit", "forward_filled_between_announcements"]
        if frame.get("top10_herfindahl", pd.Series(dtype=float)).isna().all():
            issues.append("top10_pit_unavailable")
        return frame[[c for c in keep if c in frame.columns]], [path], issues

    def _repurchase(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        """Read PIT share repurchase announcements from base parquet + daily overlays."""
        base_path = self.data_root / "tushare" / "repurchase" / "repurchase.parquet"
        paths = [base_path] if base_path.is_file() else []
        overlay_dir = self.data_root / "daily_refresh" / "repurchase"
        overlays = sorted(overlay_dir.glob("trade_date=*.parquet")) if overlay_dir.exists() else []
        if not paths and not overlays:
            return self._empty("repurchase"), [], ["source_missing"]

        keep = ["stock_code", "trade_date", "repurchase_amount", "proc"]
        frames: list[pd.DataFrame] = []
        if paths:
            raw = pd.read_parquet(base_path)
            if not raw.empty:
                raw_codes = raw.get("stock_code", raw.get("ts_code", pd.Series("", index=raw.index)))
                raw = raw.loc[raw_codes.map(is_a_share_stock_code)].copy()
                if not raw.empty:
                    raw["stock_code"] = raw_codes.loc[raw.index].map(normalize_stock_code)
                    raw["trade_date"] = pd.to_datetime(raw.get("trade_date", raw.get("ann_date")), errors="coerce")
                    raw["repurchase_amount"] = (
                        pd.to_numeric(raw.get("repurchase_amount", raw.get("amount")), errors="coerce")
                        .fillna(0.0)
                        .clip(lower=0.0)
                    )
                    raw["proc"] = raw.get("proc", pd.Series("", index=raw.index)).fillna("").astype(str)
                    raw = raw.dropna(subset=["stock_code", "trade_date"])
                    if not raw.empty:
                        frames.append(
                            raw.groupby(["stock_code", "trade_date"], as_index=False)
                            .agg({"repurchase_amount": "sum", "proc": "last"})[keep]
                        )
        base = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=keep)

        overlay_dates: set[pd.Timestamp] = set()
        overlay_frames: list[pd.DataFrame] = []
        for path in overlays:
            stem = path.stem
            if stem.startswith("trade_date="):
                dt = pd.to_datetime(stem.split("=", 1)[1], errors="coerce")
                if pd.notna(dt):
                    overlay_dates.add(pd.Timestamp(dt))
            part = pd.read_parquet(path)
            if not part.empty:
                part = part.copy()
                part["trade_date"] = pd.to_datetime(part["trade_date"], errors="coerce")
                if "proc" not in part.columns:
                    part["proc"] = ""
                overlay_frames.append(part[[c for c in keep if c in part.columns]])
        if overlay_dates and not base.empty:
            base = base.loc[~base["trade_date"].isin(overlay_dates)].copy()
        overlay = pd.concat(overlay_frames, ignore_index=True) if overlay_frames else pd.DataFrame(columns=keep)
        combined = pd.concat([base, overlay], ignore_index=True) if (not base.empty or not overlay.empty) else pd.DataFrame(columns=keep)
        if combined.empty:
            return pd.DataFrame(columns=keep), paths + overlays, []
        combined["trade_date"] = pd.to_datetime(combined["trade_date"], errors="coerce")
        combined["repurchase_amount"] = pd.to_numeric(combined["repurchase_amount"], errors="coerce").fillna(0.0).clip(lower=0.0)
        combined = (
            combined.dropna(subset=["stock_code", "trade_date"])
            .groupby(["stock_code", "trade_date"], as_index=False)
            .agg({"repurchase_amount": "sum", "proc": "last"})
        )
        if request.start:
            combined = combined.loc[combined["trade_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            combined = combined.loc[combined["trade_date"].le(pd.Timestamp(request.end))]
        if request.stock_codes:
            wanted = {normalize_stock_code(code) for code in request.stock_codes}
            combined = combined.loc[combined["stock_code"].isin(wanted)]
        return combined.sort_values(["trade_date", "stock_code"]).reset_index(drop=True), paths + overlays, []

    def _fina_indicator(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        """Read financial indicator data from per-stock quarterly parquet files.

        Each parquet contains quarterly data with pub_date (report availability date)
        and stat_date (fiscal period end date).  The method filters on pub_date since
        that represents PIT availability.
        """
        frame, paths = self._per_stock("tushare/fina_indicator", request, source="fina_indicator")
        if frame.empty:
            return self._empty("fina_indicator"), paths, ["no_rows"]
        # Ensure pub_date is parsed and drop rows without one
        frame["pub_date"] = pd.to_datetime(frame["pub_date"], errors="coerce")
        issues = []
        missing_pub = frame["pub_date"].isna().sum()
        if missing_pub:
            issues.append(f"missing_pub_date:{missing_pub}")
        frame = frame.dropna(subset=["pub_date"])
        if "stat_date" in frame.columns:
            frame["stat_date"] = pd.to_datetime(frame["stat_date"], errors="coerce")
            invalid_pub = frame["stat_date"].notna() & frame["pub_date"].lt(frame["stat_date"])
            if invalid_pub.any():
                issues.append(f"pub_before_stat:{int(invalid_pub.sum())}")
                frame = frame.loc[~invalid_pub].copy()
        if frame.empty:
            return self._empty("fina_indicator"), paths, issues or ["no_valid_pub_dates"]
        if request.start:
            frame = frame[frame["pub_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            frame = frame[frame["pub_date"].le(pd.Timestamp(request.end))]
        # Vendors can publish corrections for an already reported fiscal
        # period.  The canonical contract has one row per stock/report period,
        # so expose the latest revision known by the request end date.  Doing
        # this after the PIT cutoff preserves historical as-of semantics.
        frame = frame.sort_values(["stock_code", "stat_date", "pub_date"])
        if not isinstance(request, FinancialHistoryRequest):
            frame = frame.drop_duplicates(["stock_code", "stat_date"], keep="last")
        keep = [
            "stock_code", "pub_date", "stat_date",
            "roe", "roe_waa", "roa", "netprofit_margin", "grossprofit_margin",
            "eps", "basic_eps", "dt_eps", "bps", "ocfps",
            "netprofit_yoy", "dt_netprofit_yoy", "equity_yoy", "assets_yoy",
            "q_sales_yoy", "tr_yoy", "or_yoy", "q_profit_yoy",
            "ocf_to_profit", "current_ratio", "debt_to_assets",
            "assets_to_eqt", "assets_turn", "inv_turn",
        ]
        return frame[[c for c in keep if c in frame.columns]], paths, issues

    def _read_pit_statement(
        self,
        request: DataRequest,
        *,
        source: str,
        rel_dirs: tuple[str, ...],
        column_aliases: dict[str, tuple[str, ...]],
        value_cols: tuple[str, ...],
    ) -> tuple[pd.DataFrame, list[Path], list[str]]:
        """Read PIT quarterly/annual financial statements (balance sheet / income statement).

        Supports both per-stock and multi-stock quarterly/annual parquet layouts under
        ``tushare/<source>`` or ``<source>`` (plus ``daily_refresh/<source>`` overlays).
        Enforces strict ``pub_date`` PIT filtering and deduplicates revisions per
        ``(stock_code, stat_date)`` as of ``request.end``.
        """
        paths: list[Path] = []
        for rel in rel_dirs:
            d = self.data_root / rel
            if d.is_dir():
                paths.extend(sorted(d.glob("*.parquet")))
                if paths:
                    break
        overlay_dir = self.data_root / "daily_refresh" / source
        if overlay_dir.is_dir():
            paths.extend(sorted(overlay_dir.glob("*.parquet")))
        if not paths:
            return self._empty(source), [], ["no_rows"]

        frames: list[pd.DataFrame] = []
        for p in paths:
            try:
                df = pd.read_parquet(p)
            except Exception:
                continue
            if df is not None and not df.empty:
                frames.append(df)
        if not frames:
            return self._empty(source), paths, ["no_rows"]

        frame = pd.concat(frames, ignore_index=True)
        for canon, alts in column_aliases.items():
            if canon not in frame.columns:
                for alt in alts:
                    if alt in frame.columns:
                        frame[canon] = frame[alt]
                        break
            else:
                for alt in alts:
                    if alt in frame.columns and frame[canon].isna().any():
                        frame[canon] = frame[canon].combine_first(frame[alt])

        if "stock_code" not in frame.columns or "pub_date" not in frame.columns or "stat_date" not in frame.columns:
            return self._empty(source), paths, ["missing_key_columns"]

        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        frame = frame[frame["stock_code"].astype(bool)].copy()
        if request.stock_codes:
            wanted = {normalize_stock_code(c) for c in request.stock_codes if normalize_stock_code(c)}
            if wanted:
                frame = frame[frame["stock_code"].isin(wanted)].copy()

        frame["pub_date"] = pd.to_datetime(frame["pub_date"], errors="coerce")
        frame["stat_date"] = pd.to_datetime(frame["stat_date"], errors="coerce")
        issues: list[str] = []
        missing_pub = int(frame["pub_date"].isna().sum())
        if missing_pub:
            issues.append(f"missing_pub_date:{missing_pub}")
        frame = frame.dropna(subset=["pub_date", "stat_date"]).copy()
        invalid_pub = frame["pub_date"].lt(frame["stat_date"])
        if invalid_pub.any():
            issues.append(f"pub_before_stat:{int(invalid_pub.sum())}")
            frame = frame.loc[~invalid_pub].copy()
        if frame.empty:
            return self._empty(source), paths, issues or ["no_valid_pub_dates"]

        if request.start:
            frame = frame[frame["pub_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            frame = frame[frame["pub_date"].le(pd.Timestamp(request.end))]
        if frame.empty:
            return self._empty(source), paths, issues or ["no_rows_in_window"]

        for col in value_cols:
            if col not in frame.columns:
                frame[col] = np.nan
            else:
                frame[col] = pd.to_numeric(frame[col], errors="coerce")

        frame = frame.sort_values(["stock_code", "stat_date", "pub_date"])
        if not isinstance(request, FinancialHistoryRequest):
            frame = frame.drop_duplicates(["stock_code", "stat_date"], keep="last")
        frame = frame.reset_index(drop=True)
        keep = ["stock_code", "pub_date", "stat_date", *value_cols]
        return frame[keep], paths, issues

    def _financial_balance(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._read_pit_statement(
            request,
            source="financial_balance",
            rel_dirs=("tushare/financial_balance", "financial_balance"),
            column_aliases={
                "stock_code": ("ts_code", "symbol"),
                "pub_date": ("f_ann_date", "ann_date"),
                "stat_date": ("end_date", "report_date"),
                "inventory": ("inventories",),
                "accounts_receivable": ("accounts_receiv",),
            },
            value_cols=("inventory", "accounts_receivable"),
        )

    def _financial_income(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._read_pit_statement(
            request,
            source="financial_income",
            rel_dirs=("tushare/financial_income", "financial_income"),
            column_aliases={
                "stock_code": ("ts_code", "symbol"),
                "pub_date": ("f_ann_date", "ann_date"),
                "stat_date": ("end_date", "report_date"),
                "operating_revenue": ("revenue", "total_revenue"),
            },
            value_cols=("operating_revenue",),
        )

    def _per_stock(self, relative_dir: str, request: DataRequest, *, source: str, aggregate_name: str | None = None) -> tuple[pd.DataFrame, list[Path]]:
        directory = self.data_root / relative_dir
        overlay_directory = self.data_root / "daily_refresh" / source
        codes = sorted({normalize_stock_code(code) for code in request.stock_codes if normalize_stock_code(code)})
        existing: list[Path] = []
        if aggregate_name:
            aggregate = directory / aggregate_name
            existing = [aggregate] if aggregate.is_file() else []
        elif not codes:
            existing = sorted(directory.glob("*.parquet"))
        else:
            paths = [directory / f"{code.replace('.', '_')}.parquet" for code in codes]
            existing = [path for path in paths if path.exists()]
            missing = [path for path in paths if not path.exists()]
            self._missing_by_source[source] = (len(missing), len(paths))
        self._missing_by_source.setdefault(source, (0, 0))
        overlays = sorted(overlay_directory.glob("trade_date=*.parquet")) if overlay_directory.exists() else []
        # Partition names make the common latest-day case cheap without reading
        # irrelevant release files.  The in-memory date filter remains the
        # authoritative guard for malformed names.
        if request.start or request.end:
            lower = pd.Timestamp(request.start).strftime("%Y-%m-%d") if request.start else None
            upper = pd.Timestamp(request.end).strftime("%Y-%m-%d") if request.end else None
            overlays = [
                path for path in overlays
                if (lower is None or path.stem.removeprefix("trade_date=") >= lower)
                and (upper is None or path.stem.removeprefix("trade_date=") <= upper)
            ]
        paths_to_read = [*existing, *overlays]
        if not paths_to_read:
            return pd.DataFrame(), []
        self._record_source_file_mtimes(source, paths_to_read)
        frames: list[pd.DataFrame] = []
        for path in paths_to_read:
            # Build row-group filters for aggregate parquet to avoid full-table scan
            filters = None
            if aggregate_name and path.name == aggregate_name:
                pa_filters = []
                trade_date_type = pq.ParquetFile(path).schema_arrow.field("trade_date").type
                def date_value(value: str) -> object:
                    timestamp = pd.Timestamp(value)
                    if pa.types.is_string(trade_date_type) or pa.types.is_large_string(trade_date_type):
                        # String-encoded dates are not guaranteed to use one
                        # vendor format (fixtures and refresh overlays use
                        # ISO dates, while some Tushare exports use YYYYMMDD).
                        # Skip row-group filtering for strings and let the
                        # authoritative in-memory date filter handle both.
                        return None
                    if pa.types.is_date(trade_date_type):
                        return timestamp.date()
                    return timestamp
                if request.start:
                    value = date_value(request.start)
                    if value is not None:
                        pa_filters.append(("trade_date", ">=", value))
                if request.end:
                    value = date_value(request.end)
                    if value is not None:
                        pa_filters.append(("trade_date", "<=", value))
                if codes:
                    pa_filters.append(("stock_code", "in", codes))
                if pa_filters:
                    filters = pa_filters
            piece = pd.read_parquet(path, filters=filters)
            if "stock_code" not in piece.columns:
                piece["stock_code"] = normalize_stock_code(path.stem)
            else:
                piece["stock_code"] = piece["stock_code"].map(normalize_stock_code)
            # The base aggregate and refresh overlays may encode the same
            # logical date respectively as string and Timestamp.  Normalize
            # before forming replacement keys, otherwise an overlay cannot
            # supersede its base row and the later contract check sees a
            # false duplicate primary key.
            if "trade_date" in piece.columns:
                piece["trade_date"] = pd.to_datetime(piece["trade_date"], errors="coerce")
            if not piece.empty:
                piece["_daily_refresh_overlay"] = path in overlays
                frames.append(piece.dropna(axis=1, how="all"))
        if not frames:
            return pd.DataFrame(), existing
        result = pd.concat(frames, ignore_index=True)
        if request.stock_codes and codes:
            result = result[result["stock_code"].isin(set(codes))]
        # An overlay replaces only a matching base row. Do not deduplicate base
        # rows here: the data contract must expose a corrupted primary key.
        if {"stock_code", "trade_date", "_daily_refresh_overlay"}.issubset(result.columns):
            overlays_frame = result[result["_daily_refresh_overlay"]].copy()
            base_frame = result[~result["_daily_refresh_overlay"]].copy()
            if not overlays_frame.empty:
                overlay_keys = pd.MultiIndex.from_frame(overlays_frame[["stock_code", "trade_date"]])
                base_keys = pd.MultiIndex.from_frame(base_frame[["stock_code", "trade_date"]])
                base_frame = base_frame[~base_keys.isin(overlay_keys)]
            result = pd.concat([base_frame, overlays_frame], ignore_index=True)
            result = result.drop(columns=["_daily_refresh_overlay"])
        if aggregate_name and codes:
            found = set(result.get("stock_code", pd.Series(dtype=str)).dropna())
            self._missing_by_source[source] = (len(set(codes) - found), len(codes))
        return result, paths_to_read

    def _date_filter(self, frame: pd.DataFrame, request: DataRequest) -> pd.DataFrame:
        if "trade_date" not in frame.columns:
            raise DataContractError("source dataset has no trade_date")
        result = frame.copy()
        result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce")
        result = result.dropna(subset=["trade_date"])
        if request.start:
            result = result[result["trade_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            result = result[result["trade_date"].le(pd.Timestamp(request.end))]
        return result.sort_values([column for column in ["stock_code", "trade_date"] if column in result.columns])

    def _empty(self, dataset_id: str) -> pd.DataFrame:
        contract = contract_for(dataset_id)
        return pd.DataFrame(columns=list(contract.required_columns))

    def _price_issues(self, frame: pd.DataFrame, mismatch: pd.Series) -> list[str]:
        issues = []
        bad_ohlc = (pd.to_numeric(frame["high"], errors="coerce") < pd.to_numeric(frame["low"], errors="coerce")).sum()
        if int(bad_ohlc):
            issues.append(f"invalid_ohlc_rows:{int(bad_ohlc)}")
        if mismatch.notna().any() and float(mismatch.median()) > 0.05:
            issues.append("vwap_rederived_from_amount_volume")
        return issues

    def _missing_issue(self, source: str) -> list[str]:
        missing, requested = self._missing_by_source.get(source, (0, 0))
        return [f"missing_symbol_files:{missing}/{requested}"] if missing else []

    def _record(self, dataset_id: str, request: DataRequest, frame: pd.DataFrame, paths: list[Path], issues: list[str]) -> None:
        self._paths.update(paths)
        date_column = "trade_date" if "trade_date" in frame else "snapshot_date" if "snapshot_date" in frame else None
        date_min = str(frame[date_column].min().date()) if not frame.empty and date_column else None
        date_max = str(frame[date_column].max().date()) if not frame.empty and date_column else None
        status = "BLOCK" if any(issue in {"source_missing", "no_rows"} for issue in issues) else (
            "WARN" if issues or contract_for(dataset_id).pit_quality == "WARN" else "PASS"
        )
        uct = contract_for(dataset_id).unit_contract if dataset_id else ''
        self._records.append(ReadRecord(dataset_id, asdict(request), tuple(str(path) for path in paths), len(frame), date_min, date_max, status, tuple(issues), unit_contract=uct))

    def load_overnight_c2_inputs(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
        """Load cached ``(etf_closes, spy_close, vix_close)`` for ``etf_us_overnight_panic_c2_v1``."""
        from short_alpha_admission_extensions.etf.overnight_c2_data import load_overnight_c2_inputs_from_root

        closes, _opens, spy, vix = load_overnight_c2_inputs_from_root(self.data_root, start=start, end=end)
        return closes, spy, vix

    def load_overnight_c2_opens(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame | None:
        """Load cached ``etf_opens`` for C2 09:25 GapGuard evaluation."""
        from short_alpha_admission_extensions.etf.overnight_c2_data import load_overnight_c2_inputs_from_root

        _closes, opens, _spy, _vix = load_overnight_c2_inputs_from_root(self.data_root, start=start, end=end)
        return opens

    def load_index_rebalance_events(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> pd.DataFrame:
        """Load normalized semi-annual CSI 1000 / CSI 300 rebalance events for ``idx_rebal_semiannual_v1``."""
        from short_alpha_admission_extensions.etf.overnight_c2_data import load_index_rebalance_events_from_root

        return load_index_rebalance_events_from_root(self.data_root, start=start, end=end)

    def _etf_daily(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        from short_alpha_admission_extensions.etf.overnight_c2_data import c2_inputs_dir

        path = c2_inputs_dir(self.data_root) / "etf_closes.parquet"
        if not path.is_file():
            return self._empty("etf_daily"), [], ["source_missing"]
        raw = pd.read_parquet(path)
        frame = self._date_filter(raw, request)
        issues = ["no_rows"] if frame.empty else []
        return frame, [path], issues

    def _us_macro_col(self, dataset_id: str, col: str, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        from short_alpha_admission_extensions.etf.overnight_c2_data import c2_inputs_dir

        path = c2_inputs_dir(self.data_root) / "us_macro.parquet"
        if not path.is_file():
            return self._empty(dataset_id), [], ["source_missing"]
        raw = pd.read_parquet(path)
        if col not in raw.columns:
            return self._empty(dataset_id), [path], ["no_rows"]
        sub = raw[["trade_date", col]].dropna(subset=[col])
        frame = self._date_filter(sub, request)
        issues = ["no_rows"] if frame.empty else []
        return frame, [path], issues

    def _us_spy_daily_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._us_macro_col("us_spy_daily_pit", "SPY", request)

    def _cboe_vix_daily_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        return self._us_macro_col("cboe_vix_daily_pit", "VIX", request)

    def _index_rebalance_announcements_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        from short_alpha_admission_extensions.etf.overnight_c2_data import engine8_events_path, load_index_rebalance_events_from_root

        path = engine8_events_path(self.data_root)
        ev = load_index_rebalance_events_from_root(self.data_root, start=request.start, end=request.end)
        if ev.empty:
            return self._empty("index_rebalance_announcements_pit"), ([path] if path.is_file() else []), []
        frame = self._date_filter(ev, request)
        return frame, ([path] if path.is_file() else []), []
