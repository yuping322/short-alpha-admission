from __future__ import annotations

import hashlib
import json
import time as _time_module
import re
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.market_data.contracts import (
    DataContractError,
    DataRequest,
    ReadRecord,
    canonical_dataset_id,
    contract_for,
    validate_contract,
)
from short_alpha_admission.refresh.receipts import receipt_for


def normalize_stock_code(value: object) -> str:
    text = str(value).strip()
    if "." in text:
        left, right = text.split(".", 1)
        if left.lower() in {"sh", "sz", "bj"}:
            digits = right.zfill(6)
            # Some legacy stock_basic caches labelled the new 920xxx Beijing
            # board codes as ``sz``. The digits are authoritative here.
            exchange = "bj" if digits.startswith("92") else left.lower()
            return f"{exchange}.{digits}"
        if right.upper() in {"SH", "SZ", "BJ"}:
            return f"{right.lower()}.{left.zfill(6)}"
    digits = re.sub(r"\D", "", text)
    if len(digits) < 6:
        return ""
    digits = digits[-6:]
    prefix = "sh" if digits.startswith(("5", "6", "9")) else "sz"
    if digits.startswith(("4", "8", "92")):
        prefix = "bj"
    return f"{prefix}.{digits}"


class LocalTushareProvider:
    """Read-only adapter over qsearch's existing local Tushare-oriented cache.

    The source files are intentionally never rewritten.  All unit conversion and
    PIT labels are applied in memory and every actual source file is recorded.
    """

    provider_id = "local_tushare"
    api_version = "1.0"
    carry_forward_sources = {
        "industry_pit", "industry_pit.sw2021_membership_daily",
        "universe_csi1000_pit", "universe.csi1000_pit", "st_flags_pit",
        "fina_indicator", "fina.indicator", "lhb_detail_summary",
    }

    _SOURCE_LAYOUTS = {
        "stock_daily": ("stocks", "daily_refresh/stock_daily"),
        "benchmark_csi1000": ("benchmark/benchmark_csi1000.parquet",),
        "daily_basic": ("tushare/daily_basic", "daily_refresh/daily_basic"),
        "daily_basic.turnover_rate_f": ("tushare/daily_basic", "daily_refresh/daily_basic"),
        "stk_limit": ("tushare/stk_limit", "daily_refresh/stk_limit"),
        "moneyflow": ("tushare/moneyflow", "daily_refresh/moneyflow"),
        "lhb_detail_summary": ("tushare/lhb_detail/lhb_detail_full.parquet", "lhb_full.parquet"),
        "industry_pit": ("industry_pit/sw2021_membership_daily.parquet",),
        "industry_pit.sw2021_membership_daily": ("industry_pit/sw2021_membership_daily.parquet",),
        "option_pcr": ("cross_asset/option_pcr.parquet", "option/option_pcr.parquet", "options/option_pcr.parquet"),
        "stock_basic": ("tushare/stock_basic",),
        "st_flags_pit": ("tushare/namechange",),
        "fina_indicator": ("tushare/fina_indicator",),
        "fina.indicator": ("tushare/fina_indicator",),
        "gdhs.daily": ("tushare/gdhs_daily_rebuilt.parquet",),
        "universe.csi1000_pit": ("tushare/index_weight/csi1000_pit.parquet",),
        "universe_csi1000_pit": ("tushare/index_weight/csi1000_pit.parquet",),
    }

    _SOURCE_COLUMNS = {
        "stock_daily": {"trade_date", "close"},
        "benchmark_csi1000": {"trade_date", "close", "daily_return"},
        "daily_basic": {"trade_date"},
        "daily_basic.turnover_rate_f": {"trade_date", "turnover_rate_f"},
        "stk_limit": {"trade_date"},
        "moneyflow": {"trade_date"},
        "fina_indicator": {"stock_code", "pub_date", "stat_date"},
        "fina.indicator": {"stock_code", "pub_date", "stat_date"},
        "lhb_detail_summary": {"上榜日", "代码"},
        "industry_pit": {"trade_date"},
        "industry_pit.sw2021_membership_daily": {"trade_date"},
        "option_pcr": {"trade_date", "pcr_volume"},
        "gdhs.daily": {"trade_date", "source_ann_date", "source_end_date", "gdhs_count_current"},
        "universe.csi1000_pit": {"snapshot_date", "stock_code", "weight"},
        "universe_csi1000_pit": {"snapshot_date", "stock_code", "weight"},
    }

    _POLICY_HOURS = {
        "T_PREOPEN": 8,
        "T_CLOSE": 16,
        "T_AFTER_CLOSE_POLICY": 20,
        "STATIC_SNAPSHOT": 20,
        "SNAPSHOT_ASOF_APPROXIMATE": 20,
    }

    def __init__(self, root: Path, *, strict: bool = True, factor_cache_root: Path | None = None) -> None:
        root = Path(root).resolve()
        self.root = root
        self.data_root = root / "data" if (root / "data").exists() else root
        self.strict = strict
        self.factor_cache_root = Path(factor_cache_root).resolve() if factor_cache_root else None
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
        if logical_name == "e5c_factor_cache":
            candidates = [self.factor_cache_root] if self.factor_cache_root else []
        else:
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

    def source_required_columns(self, logical_name: str) -> set[str]:
        return set(self._SOURCE_COLUMNS.get(logical_name, ()))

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

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        canonical = canonical_dataset_id(dataset_id)
        key = (canonical, request.start, request.end, tuple(sorted(request.stock_codes)), tuple(request.columns))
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
            "industry_pit": self._industry_pit,
            "option_pcr": self._option_pcr,
            "lhb_detail_summary": self._lhb_detail_summary,
            "e5c_factor_cache": self._e5c_factor_cache,
           "gdhs_daily": self._gdhs_daily,
            "fina_indicator": self._fina_indicator,
            "universe_csi1000_pit": self._universe_csi1000_pit,
       }
        if canonical not in dispatch:
            raise DataContractError(f"{self.provider_id} cannot read dataset {dataset_id}")
        frame, paths, issues = dispatch[canonical](request)
        self._fetched_at[canonical] = _time_module.time()
        contract = contract_for(canonical)
        validate_contract(frame, contract, canonical)
        self._record(canonical, request, frame, paths, issues)
        self._cache[key] = frame
        return frame.copy()

    def universe(self, pool: str, as_of: str | None = None) -> list[str]:
        if pool != "csi1000":
            raise DataContractError(f"only csi1000 is implemented for local provider, got {pool!r}")
        directory = self.data_root / "universe"
        candidates: list[tuple[pd.Timestamp, Path]] = []
        for path in directory.glob("csi1000_*.txt"):
            suffix = path.stem.removeprefix("csi1000_")
            parsed = pd.to_datetime(f"{suffix}-01" if len(suffix) == 7 else suffix, errors="coerce")
            if pd.notna(parsed):
                candidates.append((parsed, path))
        if not candidates:
            raise DataContractError("local CSI1000 universe snapshots are missing")
        candidates.sort(key=lambda item: item[0])
        limit = pd.Timestamp(as_of) if as_of else candidates[-1][0]
        chosen = [item for item in candidates if item[0] <= limit]
        snapshot_date, path = chosen[-1] if chosen else candidates[0]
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
        if pool != "csi1000":
            raise DataContractError(f"only csi1000 is implemented for local provider, got {pool!r}")
        return self.read("universe_csi1000_pit", DataRequest.build(start, end))

    def _universe_csi1000_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "tushare" / "index_weight" / "csi1000_pit.parquet"
        if not path.exists():
            return self._empty("universe_csi1000_pit"), [], ["source_missing"]
        frame = pd.read_parquet(path)
        frame["snapshot_date"] = pd.to_datetime(frame["snapshot_date"], errors="coerce")
        frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        start_ts = pd.Timestamp(request.start) if request.start else frame["snapshot_date"].min()
        end_ts = pd.Timestamp(request.end) if request.end else frame["snapshot_date"].max()
        prior = frame.loc[frame["snapshot_date"].lt(start_ts), "snapshot_date"].max()
        lower = prior if pd.notna(prior) else start_ts
        result = frame[frame["snapshot_date"].between(lower, end_ts)].copy()
        return result, [path], [] if not result.empty else ["no_rows"]

    def known_at(self, dataset_ids: list[str], dates: pd.Series) -> pd.Series:
        policies = [contract_for(dataset_id).known_at_policy for dataset_id in dataset_ids]
        hour = max(self._POLICY_HOURS[policy] for policy in policies)
        base = pd.to_datetime(dates, errors="coerce")
        return base.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=hour)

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
            dataset_id, start, end, codes, _ = key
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
                         "requested_symbols": len(codes)})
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
        derived_vwap = frame["amount_cny"] / frame["volume_shares"].replace(0, np.nan)
        if isinstance(raw_vwap, np.ndarray) or hasattr(raw_vwap, "where"):
            # VWAP column exists in source data — use it with sanity check
            vwap_cny = raw_vwap * 10.0
            mismatch = (vwap_cny / derived_vwap.replace(0, np.nan) - 1.0).abs()
            frame["vwap"] = vwap_cny.where(mismatch.le(0.05) | derived_vwap.isna(), derived_vwap)
        else:
            # No vwap column in source — derive from amount / volume
            frame["vwap"] = derived_vwap
            mismatch = pd.Series(dtype=float)
        frame = frame.dropna(subset=["trade_date", "stock_code"])
        keep = ["stock_code", "trade_date", "open", "high", "low", "close", "volume_shares", "amount_cny", "vwap", "pct_change"]
        return frame[[column for column in keep if column in frame.columns]], paths, self._price_issues(frame, mismatch) + self._missing_issue("stock_daily")

    def _daily_basic(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock("tushare/daily_basic", request, source="daily_basic", aggregate_name="all_daily_basic.parquet")
        if frame.empty:
            return self._empty("daily_basic"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        frame["circ_mv_cny"] = pd.to_numeric(frame.get("circ_mv"), errors="coerce") * 10_000.0
        frame["turnover_rate_f_pct"] = pd.to_numeric(frame.get("turnover_rate_f", frame.get("turnover_rate")), errors="coerce")
        keep = ["stock_code", "trade_date", "pb", "ps", "ps_ttm", "circ_mv_cny", "turnover_rate_f_pct", "pe", "pe_ttm"]
        return frame[[column for column in keep if column in frame.columns]].dropna(subset=["trade_date", "stock_code"]), paths, self._missing_issue("daily_basic")

    def _moneyflow(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        frame, paths = self._per_stock("tushare/moneyflow", request, source="moneyflow", aggregate_name="moneyflow_full.parquet")
        if frame.empty:
            return self._empty("moneyflow"), paths, ["no_rows"]
        frame = self._date_filter(frame, request)
        frame["net_mf_amount_cny"] = pd.to_numeric(frame.get("net_mf_amount"), errors="coerce") * 10_000.0
        frame["net_mf_volume_shares"] = pd.to_numeric(frame.get("net_mf_vol"), errors="coerce") * 100.0
        keep = ["stock_code", "trade_date", "net_mf_amount_cny", "net_mf_volume_shares", "buy_lg_vol", "sell_lg_vol", "trade_count"]
        return frame[[column for column in keep if column in frame.columns]].dropna(subset=["trade_date", "stock_code"]), paths, self._missing_issue("moneyflow")

    def _stk_limit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        # A one-time local aggregate avoids scanning thousands of per-symbol
        # files for every long-history execution/regime request.  The per-file
        # layout remains the fallback for machines that have not built it yet.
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
        return frame[[column for column in ["stock_code", "name", "list_date", "delist_date", "is_st_static"] if column in frame.columns]], [path], ["static_st_fallback"]

    def _st_flags_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        from short_alpha_admission.data.pit_st import build_pit_st_flags
        codes = list(request.stock_codes) if request.stock_codes else []
        if not codes:
            # Fall back to all available stock basic codes if no codes specified
            basic_path = self.data_root / "tushare" / "stock_basic" / "static.parquet"
            if basic_path.exists():
                basic = pd.read_parquet(basic_path, columns=["stock_code"])
                codes = sorted(basic["stock_code"].dropna().unique())
        namechange_dir = self.data_root / "tushare" / "namechange"
        namechange_files = list(namechange_dir.glob("*.parquet")) if namechange_dir.exists() else []
        issues = []
        if not namechange_files:
            issues.append("namechange_data_missing_falling_back_to_static")
        frame = build_pit_st_flags(self.data_root, codes, start=request.start, end=request.end)
        if frame.empty:
            return self._empty("st_flags_pit"), [], issues or ["no_rows"]
        frame = self._date_filter(frame, request)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        paths = namechange_files if namechange_files else ([self.data_root / "tushare" / "stock_basic" / "static.parquet"] if issues else [])
        if not issues and namechange_files:
            pass
        elif issues:
            issues.append("static_st_fallback")
        return frame[["stock_code", "trade_date", "is_st_pit"]], paths, issues

    def _trade_calendar(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "tushare" / "trade_cal" / "all.parquet"
        if not path.exists():
            return self._empty("trade_calendar"), [], ["source_missing"]
        frame = pd.read_parquet(path)
        frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
        frame = self._date_filter(frame, request)
        columns = [column for column in ["exchange", "trade_date", "is_open", "pretrade_date"] if column in frame.columns]
        frame = frame[columns].copy()
        # Some legacy snapshots have a hole in trade_cal while benchmark and
        # daily bars contain the sessions.  Repair the calendar in memory from
        # the benchmark's observed dates; never invent a session from weekdays.
        benchmark_path = self.data_root / "benchmark" / "benchmark_csi1000.parquet"
        issues: list[str] = []
        if benchmark_path.exists():
            benchmark = pd.read_parquet(benchmark_path, columns=["trade_date"])
            observed = pd.to_datetime(benchmark["trade_date"], errors="coerce").dropna().drop_duplicates()
            if request.start:
                observed = observed[observed >= pd.Timestamp(request.start)]
            if request.end:
                observed = observed[observed <= pd.Timestamp(request.end)]
            existing = set(frame.loc[frame.get("is_open", 1).eq(1), "trade_date"])
            missing = sorted(set(observed) - existing)
            if missing:
                prior = sorted(existing)
                additions = pd.DataFrame({
                    "exchange": "SSE",
                    "trade_date": missing,
                    "is_open": 1,
                    "pretrade_date": [max((d for d in prior if d < day), default=pd.NaT) for day in missing],
                })
                frame = pd.concat([frame, additions[columns]], ignore_index=True)
                frame = frame.drop_duplicates("trade_date", keep="last").sort_values("trade_date").reset_index(drop=True)
                issues.append("calendar_repaired_from_benchmark")
        return frame, [path] + ([benchmark_path] if issues else []), issues

    def _benchmark_csi1000(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "benchmark" / "benchmark_csi1000.parquet"
        if not path.exists():
            return self._empty("benchmark_csi1000"), [], ["source_missing"]
        frame = self._date_filter(pd.read_parquet(path), request)
        return frame, [path], []

    def _industry_pit(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "industry_pit" / "sw2021_membership_daily.parquet"
        overlay_dir = self.data_root / "daily_refresh" / "industry_pit"
        overlays = sorted(overlay_dir.glob("trade_date=*.parquet")) if overlay_dir.exists() else []
        if not path.exists() and not overlays:
            return self._empty("industry_pit"), [], ["source_missing"]
        columns = ["trade_date", "stock_code", "ts_code", "industry", "l2_name"]
        point_request = bool(request.start and request.end and request.start == request.end)
        filters = [("trade_date", "<=", pd.Timestamp(request.end))] if point_request else None
        frames = []
        paths: list[Path] = []
        if path.exists():
            frames.append(pd.read_parquet(path, columns=columns, filters=filters))
            paths.append(path)
        for overlay in overlays:
            overlay_frame = pd.read_parquet(overlay)
            overlay_frame["trade_date"] = pd.to_datetime(overlay_frame["trade_date"], errors="coerce")
            if point_request:
                overlay_frame = overlay_frame.loc[overlay_frame["trade_date"].le(pd.Timestamp(request.end))]
            else:
                overlay_frame = self._date_filter(overlay_frame, request)
            if not overlay_frame.empty:
                frames.append(overlay_frame)
                paths.append(overlay)
        frame = pd.concat(frames, ignore_index=True, sort=False)
        if "stock_code" not in frame:
            frame["stock_code"] = frame["ts_code"].map(normalize_stock_code)
        else:
            frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
        frame["industry_l2"] = frame.get("industry_l2", frame.get("l2_name")).fillna(frame.get("l2_name")).fillna(frame.get("industry"))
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
            frame["trade_date"] = target
            issues = ["industry_membership_carried_forward"] if (
                frame["industry_source_trade_date"] < target
            ).any() else []
            keep = ["stock_code", "trade_date", "industry_l2", "industry_source_trade_date"]
            return frame[keep], paths, issues if not frame.empty else ["no_rows"]
        frame = self._date_filter(frame, request)
        if request.stock_codes:
            frame = frame[frame["stock_code"].isin(set(request.stock_codes))]
        return frame[["stock_code", "trade_date", "industry_l2"]], paths, []

    def _option_pcr(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        path = self.data_root / "cross_asset" / "option_pcr.parquet"
        if not path.exists():
            return self._empty("option_pcr"), [], ["source_missing"]
        frame = self._date_filter(pd.read_parquet(path), request)
        result = frame.dropna(subset=["trade_date", "pcr_volume"]).groupby("trade_date", as_index=False).agg(pcr_volume=("pcr_volume", "mean"))
        return result, [path], ["source_publish_time_assumed"]

    def _lhb_detail_summary(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        _mtimes = []
        directory = self.data_root / "tushare" / "lhb_detail"
        start_year = pd.Timestamp(request.start).year if request.start else None
        end_year = pd.Timestamp(request.end).year if request.end else None
        paths = []
        if directory.exists() and start_year is not None:
            for year in range(start_year, (end_year or start_year) + 1):
                path = directory / f"lhb_detail_{year}.parquet"
                if path.exists():
                    paths.append(path)
            full = directory / "lhb_detail_full.parquet"
            if not paths and full.exists():
                paths = [full]
        elif directory.exists():
            paths = sorted(directory.glob("*.parquet"))
        if not paths:
            fallback = self.data_root / "lhb_full.parquet"
            paths = [fallback] if fallback.exists() else []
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

        keep = ["stock_code", "trade_date", "event_id", "net_buy_cny", "float_mv_cny", "inst_hint",
                "net_buy_ratio", "reason_text", "pct_change", "net_amount_ratio", "turnover_rate",
                "source_download_batch", "source_attempt_id", "source_payload_sha256"]
        if frames:
            raw = pd.concat(frames, ignore_index=True)
            raw["trade_date"] = pd.to_datetime(raw.get("上榜日"), errors="coerce")
            raw["stock_code"] = raw.get("代码", pd.Series("", index=raw.index)).map(normalize_stock_code)
            raw["net_buy_ratio"] = pd.to_numeric(raw.get("净买额占总成交比"), errors="coerce")
            raw["reason_text"] = raw.get("上榜原因", pd.Series(pd.NA, index=raw.index))
            raw["pct_change"] = pd.to_numeric(raw.get("涨跌幅"), errors="coerce")
            raw["net_amount_ratio"] = pd.to_numeric(raw.get("净买额占总成交比"), errors="coerce")
            raw["net_buy_cny"] = pd.to_numeric(raw.get("龙虎榜净买额"), errors="coerce")
            raw["float_mv_cny"] = pd.to_numeric(raw.get("流通市值"), errors="coerce")
            raw["turnover_rate"] = pd.to_numeric(raw.get("换手率"), errors="coerce")
            raw["source_download_batch"] = raw.get("下载批次月", pd.Series(pd.NA, index=raw.index))
            raw["source_attempt_id"] = pd.NA
            raw["source_payload_sha256"] = pd.NA
            text = raw.get("解读", pd.Series("", index=raw.index)).astype(str)
            raw["inst_hint"] = text.str.contains("机构买入", na=False)
            # Legacy aggregates do not contain a stable event identifier. Keep all
            # rows and make the fallback unique without collapsing distinct reasons.
            raw["event_id"] = "legacy:" + raw.index.astype(str)
            legacy = raw[keep].dropna(subset=["trade_date", "stock_code"]).copy()
        else:
            legacy = pd.DataFrame(columns=keep)

        overlay_frames = [pd.read_parquet(path) for path in overlays]
        overlay = pd.concat(overlay_frames, ignore_index=True) if overlay_frames else pd.DataFrame(columns=keep)
        # The date in the overlay filename is authoritative even when its
        # parquet has zero rows.  Such a file is a tombstone proving the feed
        # was queried and the correct result was "no events"; it must suppress
        # legacy rows cached for the same date.
        overlay_dates = {
            pd.Timestamp(path.stem.removeprefix("trade_date="))
            for path in overlays
        }
        if overlay_dates:
            legacy = legacy.loc[~legacy["trade_date"].isin(overlay_dates)]
        if not overlay.empty:
            overlay["trade_date"] = pd.to_datetime(overlay["trade_date"], errors="coerce")
            overlay["stock_code"] = overlay["stock_code"].map(normalize_stock_code)
            overlay = overlay[[column for column in keep if column in overlay.columns]].dropna(subset=["trade_date", "stock_code"])
        result = pd.concat([legacy, overlay], ignore_index=True)
        result = self._date_filter(result, request)
        if request.stock_codes:
            result = result[result["stock_code"].isin(set(request.stock_codes))]
        if "net_buy_ratio" in result.columns and result["net_buy_ratio"].isna().all():
            result["net_buy_ratio"] = (
                pd.to_numeric(result.get("net_buy_cny"), errors="coerce")
                / result["float_mv_cny"].replace(0, pd.NA) * 100.0
            )
        all_paths = paths + overlays
        return result, all_paths, ["source_publish_time_assumed"]

    def _e5c_factor_cache(self, request: DataRequest) -> tuple[pd.DataFrame, list[Path], list[str]]:
        if self.factor_cache_root is None or not self.factor_cache_root.exists():
            return self._empty("e5c_factor_cache"), [], ["source_missing"]
        paths = sorted(self.factor_cache_root.rglob("factors.parquet"))
        cols = ["date", "symbol", "factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20"]
        frames = []
        used = []
        for path in paths:
            try:
                piece = pd.read_parquet(path, columns=cols)
            except Exception:
                continue
            piece["trade_date"] = pd.to_datetime(piece["date"], errors="coerce")
            piece = self._date_filter(piece.rename(columns={"symbol": "stock_code"}), request)
            piece["stock_code"] = piece["stock_code"].map(normalize_stock_code)
            if request.stock_codes:
                piece = piece[piece["stock_code"].isin(set(request.stock_codes))]
            if not piece.empty:
                frames.append(piece[["stock_code", "trade_date", *cols[2:]]])
                used.append(path)
        if not frames:
            return self._empty("e5c_factor_cache"), used, ["no_rows"]
        return pd.concat(frames, ignore_index=True), used, ["external_factor_cache"]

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
        try:
            frame = pd.read_parquet(path, columns=keep, filters=filters or None)
        except (TypeError, ValueError):
            # Backward-compatible diagnostic path for pre-1.1 local files. The
            # contract validation below will report missing PIT evidence fields.
            frame = pd.read_parquet(path)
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
        issues = ["announcement_date_pit", "forward_filled_between_announcements"]
        if frame.get("top10_herfindahl", pd.Series(dtype=float)).isna().all():
            issues.append("top10_pit_unavailable")
        return frame[[c for c in keep if c in frame.columns]], [path], issues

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
        if frame.empty:
            return self._empty("fina_indicator"), paths, issues or ["no_valid_pub_dates"]
        if request.start:
            frame = frame[frame["pub_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            frame = frame[frame["pub_date"].le(pd.Timestamp(request.end))]
        frame = frame.sort_values(["stock_code", "pub_date"])
        keep = ["stock_code", "pub_date", "stat_date", "roe_waa",
                "netprofit_yoy", "ocf_to_profit", "grossprofit_margin"]
        return frame[[c for c in keep if c in frame.columns]], paths, issues

    def _per_stock(self, relative_dir: str, request: DataRequest, *, source: str, aggregate_name: str | None = None) -> tuple[pd.DataFrame, list[Path]]:
        directory = self.data_root / relative_dir
        overlay_directory = self.data_root / "daily_refresh" / source
        codes = sorted({normalize_stock_code(code) for code in request.stock_codes if normalize_stock_code(code)})
        existing: list[Path] = []
        # Priority fast path: aggregated file exists → load once instead of N files
        if aggregate_name and (directory / aggregate_name).exists():
            existing = [directory / aggregate_name]
            if codes:
                self._missing_by_source[source] = (0, len(codes))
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
        # authoritative guard for legacy or malformed names.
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
        frames: list[pd.DataFrame] = []
        for path in paths_to_read:
            # Build row-group filters for aggregate parquet to avoid full-table scan
            filters = None
            if aggregate_name and path.name == aggregate_name:
                pa_filters = []
                if request.start:
                    pa_filters.append(("trade_date", ">=", pd.Timestamp(request.start)))
                if request.end:
                    pa_filters.append(("trade_date", "<=", pd.Timestamp(request.end)))
                if codes:
                    pa_filters.append(("stock_code", "in", codes))
                if pa_filters:
                    filters = pa_filters
            try:
                piece = pd.read_parquet(path, filters=filters)
            except Exception:
                # Fallback if row-group filtering fails (e.g. large_string vs timestamp
                # type mismatch). The in-memory filter still runs below.
                piece = pd.read_parquet(path)
            if "stock_code" not in piece.columns:
                piece["stock_code"] = normalize_stock_code(path.stem)
            else:
                piece["stock_code"] = piece["stock_code"].map(normalize_stock_code)
            # Legacy aggregates and refresh overlays may encode the same
            # logical date respectively as string and Timestamp.  Normalize
            # before forming replacement keys, otherwise an overlay cannot
            # supersede its legacy row and the later contract check sees a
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
        # An overlay replaces only a matching legacy row.  Do not deduplicate
        # legacy rows here: the data contract must still expose a corrupted
        # legacy primary key to its validator.
        if {"stock_code", "trade_date", "_daily_refresh_overlay"}.issubset(result.columns):
            overlays_frame = result[result["_daily_refresh_overlay"]].copy()
            legacy_frame = result[~result["_daily_refresh_overlay"]].copy()
            if not overlays_frame.empty:
                overlay_keys = pd.MultiIndex.from_frame(overlays_frame[["stock_code", "trade_date"]])
                legacy_keys = pd.MultiIndex.from_frame(legacy_frame[["stock_code", "trade_date"]])
                legacy_frame = legacy_frame[~legacy_keys.isin(overlay_keys)]
            result = pd.concat([legacy_frame, overlays_frame], ignore_index=True)
            result = result.drop(columns=["_daily_refresh_overlay"])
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

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
