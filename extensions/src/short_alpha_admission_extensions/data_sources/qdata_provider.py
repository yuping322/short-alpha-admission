"""qdata-first read-only provider for SAA with switchable LocalTushare fallback."""

from __future__ import annotations

import os
import re
import time as _time_module
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.market_data.contracts import (
    DataContractError,
    DataRequest,
    canonical_dataset_id,
    validate_contract,
)

from short_alpha_admission.qdata_snapshot import open_snapshot, publication, query_frame

from .local_tushare import LocalTushareProvider, FinancialHistoryRequest, request_contract

ENV_QDATA_ROOT = "QDATA_ROOT"
ENV_QDATA_MARKET_DATA_DIR = "QDATA_MARKET_DATA_DIR"
_LAKE_SUBDIRS = ("", "daily", "quarterly", "financial", "meta", "event", "macro")
_YEAR_RE = re.compile(r"(19\d{2}|20\d{2})")

_FINANCIAL_PIT_DATASETS = frozenset({"fina_indicator", "financial_balance", "financial_income"})

_FINANCIAL_COLUMN_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "fina_indicator": {
        "stock_code": ("ts_code", "symbol"),
        "pub_date": ("f_ann_date", "ann_date", "announce_date"),
        "stat_date": ("end_date", "report_date"),
        "roe_waa": ("roe",),
        "ocf_to_profit": ("ocf_to_or",),
        "netprofit_yoy": ("net_profit_yoy", "q_profit_yoy"),
    },
    "financial_balance": {
        "stock_code": ("ts_code", "symbol"),
        "pub_date": ("f_ann_date", "ann_date", "announce_date"),
        "stat_date": ("end_date", "report_date"),
        "inventory": ("inventories",),
        "accounts_receivable": ("accounts_receiv",),
    },
    "financial_income": {
        "stock_code": ("ts_code", "symbol"),
        "pub_date": ("f_ann_date", "ann_date", "announce_date"),
        "stat_date": ("end_date", "report_date"),
        "operating_revenue": ("revenue", "total_revenue"),
    },
}

_BENCHMARKS = {"benchmark_csi1000": "000852.SH", "benchmark_zz500": "000905.SH"}
_WEIGHT_SERIES = {
    "universe_csi1000_pit": "000852.SH",
    "universe_csi500_pit": "000905.SH",
    "universe_csi300_pit": "000300.SH",
}

_SAA_TO_QDATA_TABLES: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(_BENCHMARKS, ("index_daily",)),
    **dict.fromkeys(_WEIGHT_SERIES, ("index_weight",)),
    "option_pcr": ("option_stats",),
    "stock_daily": ("stock_daily",),
    "daily_basic": ("daily_basic", "stock_valuation"),
    "daily_basic.turnover_rate_f": ("daily_basic", "stock_valuation"),
    "stk_limit": ("stk_limit_price", "stk_limit"),
    "moneyflow": ("money_flow", "moneyflow"),
    "lhb_detail_summary": ("dragon_tiger_detail", "dragon_tiger"),
    "repurchase": ("repurchase",),
    "stock_basic": ("stock_info", "stock_basic", "fulla_stock_info"),
    "st_flags_pit": ("name_history", "st_history"),
    "fina_indicator": ("fina_indicator", "finance_indicators"),
    "fina.indicator": ("fina_indicator", "finance_indicators"),
    "financial_balance": ("financial_balance",),
    "pit.financial_balance": ("financial_balance",),
    "financial_income": ("financial_income",),
    "pit.financial_income": ("financial_income",),
    "trade_calendar": ("trading_calendar",),
    "etf_daily": ("etf_hist",),
}


def resolve_qdata_root(
    qdata_root: str | Path | None = None,
    *,
    data_root: Path | None = None,
) -> Path | None:
    """Resolve qdata root from explicit path, QDATA_ROOT, QDATA_MARKET_DATA_DIR, or data_root."""
    if qdata_root is not None:
        raw = str(qdata_root).strip()
        if raw:
            return Path(raw).expanduser()
    env_val = os.environ.get(ENV_QDATA_ROOT) or os.environ.get(ENV_QDATA_MARKET_DATA_DIR)
    if env_val and env_val.strip():
        return Path(env_val.strip()).expanduser()
    if data_root is not None and any((data_root / d).is_dir() for d in ("market_data", "canonical", "snapshots")):
        return data_root
    return None


def _resolve_qdata_table(qdata_root: Path, table_name: str) -> Path | None:
    for base in (qdata_root / "market_data", qdata_root):
        for sub in _LAKE_SUBDIRS:
            cand = base / sub / table_name if sub else base / table_name
            if cand.is_dir() and any(cand.glob("*.parquet")):
                return cand
            pfile = cand.with_suffix(".parquet")
            if pfile.is_file():
                return pfile
    return None


def _prune_year_files(files: list[Path], start: str | None, end: str | None) -> list[Path]:
    lo = pd.Timestamp(start).year if start else None
    hi = pd.Timestamp(end).year if end else None
    if lo is None and hi is None:
        return files
    kept: list[Path] = []
    for path in files:
        yrs = [int(y) for y in _YEAR_RE.findall(path.stem)]
        if not yrs:
            kept.append(path)
            continue
        yr_min, yr_max = min(yrs), max(yrs)
        if lo is not None and yr_max < lo - 1:
            continue
        if hi is not None and yr_min > hi:
            continue
        kept.append(path)
    return kept or files


def _apply_column_aliases(frame: pd.DataFrame, aliases: dict[str, tuple[str, ...]]) -> pd.DataFrame:
    out = frame.copy()
    for canon, alts in aliases.items():
        if canon not in out.columns:
            for alt in alts:
                if alt in out.columns:
                    out[canon] = out[alt]
                    break
        else:
            for alt in alts:
                if alt in out.columns and out[canon].isna().any():
                    out[canon] = out[canon].combine_first(out[alt])
    return out


class StockDailyUnitError(DataContractError):
    """A stock_daily bar violates the raw-price or shares/CNY contract."""


def _validate_stock_daily_units(frame: pd.DataFrame) -> None:
    """Check the delivered VWAP and independently recompute it from turnover.

    A legacy import can label lots and thousands of yuan as shares and yuan.
    Its VWAP still agrees with turnover/volume, but not with the day's prices.
    Never infer a multiplier here: native v2 data is already normalized.
    """
    if frame.empty:
        return
    if "adjust" in frame and not frame["adjust"].eq("none").fillna(False).all():
        raise StockDailyUnitError("stock_daily requires unadjusted prices")

    def numeric(name: str) -> np.ndarray:
        return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)

    volume, amount = numeric("volume_shares"), numeric("amount_cny")
    traded = volume > 0
    invalid = ~np.isfinite(volume) | (volume < 0)
    invalid |= (volume == 0) & ~np.isnan(amount) & (amount != 0)
    if traded.any():
        low, high, vwap = numeric("low"), numeric("high"), numeric("vwap")
        shares = np.where(traded, volume, 1.0)
        implied = amount / shares
        # Allow one cent in quoted prices and half a yuan in rounded turnover.
        tolerance = 0.01000001 + 0.5 / shares
        invalid |= traded & (
            ~np.isfinite(low) | ~np.isfinite(high) | (low <= 0) | (high < low)
            | ~np.isfinite(amount) | (amount <= 0)
            | ~np.isfinite(vwap) | (vwap <= 0)
            | (vwap < low - tolerance) | (vwap > high + tolerance)
            | (implied < low - tolerance) | (implied > high + tolerance)
            | (np.abs(implied - vwap) > tolerance)
        )
    if invalid.any():
        row = frame.iloc[np.flatnonzero(invalid)[0]]
        raise StockDailyUnitError(
            f"stock_daily inconsistent VWAP, amount_cny/volume_shares or price range: "
            f"{int(invalid.sum())} rows, first {row['stock_code']} {row['trade_date']}"
        )


class QDataProvider(LocalTushareProvider):
    """Default qdata-backed provider for SAA with optional fallback to LocalTushareProvider."""

    provider_id = "qdata"
    api_version = "1.0"

    def __init__(
        self,
        root: Path,
        *,
        qdata_root: str | Path | None = None,
        strict: bool = True,
        fallback_to_local_tushare: bool = True,
        legacy_valuation_cap_unit: str = "100m_CNY",
    ) -> None:
        super().__init__(root, strict=strict)
        self.qdata_root = resolve_qdata_root(qdata_root, data_root=self.data_root)
        self.qdata_manifest = publication(self.qdata_root)
        self._v2 = open_snapshot(self.qdata_manifest) if self.qdata_manifest else None
        if self._v2:
            self.qdata_root = self._v2.root
        self.fallback_to_local_tushare = bool(fallback_to_local_tushare)
        if legacy_valuation_cap_unit not in {"CNY", "10k_CNY", "100m_CNY"}:
            raise ValueError("Unknown legacy stock_valuation market cap unit")
        self.legacy_valuation_cap_unit = legacy_valuation_cap_unit
        self._qdata_datasets: set[str] = set()
        self._fallback_datasets: set[str] = set()

    def _v2_source(self, candidates: tuple[str, ...]) -> tuple[str, list[Path]] | None:
        if self._v2 is None:
            return None
        for table in candidates:
            parts = self._v2.catalog.snapshot_partitions(self._v2.resolved_snapshot_id, table)
            if parts:
                files = [Path(part["path"]) for part in parts]
                return table, [path / "data.parquet" if path.is_dir() else path for path in files]
        return None

    def source_files(self, logical_name: str) -> list[Path]:
        if self.qdata_root is not None and self.qdata_root.is_dir():
            canonical = canonical_dataset_id(logical_name)
            candidates = _SAA_TO_QDATA_TABLES.get(logical_name) or _SAA_TO_QDATA_TABLES.get(canonical)
            if candidates:
                if self._v2:
                    source = self._v2_source(candidates)
                    if source and canonical not in self._fallback_datasets:
                        return source[1]
                    return super().source_files(logical_name) if self.fallback_to_local_tushare else []
                for table_name in candidates:
                    target = _resolve_qdata_table(self.qdata_root, table_name)
                    if target is not None:
                        if target.is_file():
                            return [target]
                        return sorted(target.glob("*.parquet"))
        return super().source_files(logical_name)

    def _filter_financial_pit(
        self,
        canonical: str,
        frame: pd.DataFrame,
        request: DataRequest,
    ) -> tuple[pd.DataFrame, list[str]]:
        """Enforce strict pub_date PIT cutoff, pub_date >= stat_date guard, and revision dedup."""
        issues: list[str] = []
        if "pub_date" not in frame.columns:
            return frame, issues
        out = frame.copy()
        out["pub_date"] = pd.to_datetime(out["pub_date"], errors="coerce")
        missing_pub = int(out["pub_date"].isna().sum())
        if missing_pub:
            issues.append(f"missing_pub_date:{missing_pub}")
        out = out.dropna(subset=["pub_date"]).copy()
        if "stat_date" in out.columns:
            out["stat_date"] = pd.to_datetime(out["stat_date"], errors="coerce")
            invalid_pub = out["stat_date"].notna() & out["pub_date"].lt(out["stat_date"])
            if invalid_pub.any():
                issues.append(f"pub_before_stat:{int(invalid_pub.sum())}")
                out = out.loc[~invalid_pub].copy()
        if out.empty:
            return out, issues or ["no_valid_pub_dates"]
        if request.start:
            out = out[out["pub_date"].ge(pd.Timestamp(request.start))]
        if request.end:
            out = out[out["pub_date"].le(pd.Timestamp(request.end))]
        if out.empty:
            return out, issues or ["no_rows"]
        if canonical in {"financial_balance", "financial_income"}:
            out = out.dropna(subset=["stat_date"]).copy()
        if not isinstance(request, FinancialHistoryRequest) and "stock_code" in out.columns and "stat_date" in out.columns:
            out = (
                out.sort_values(["stock_code", "stat_date", "pub_date"])
                .drop_duplicates(["stock_code", "stat_date"], keep="last")
            )
        return out.reset_index(drop=True), issues

    def _try_read_qdata(
        self,
        canonical: str,
        request: DataRequest,
    ) -> tuple[pd.DataFrame, list[Path], list[str]] | None:
        if self.qdata_root is None or not self.qdata_root.is_dir():
            return None
        candidates = _SAA_TO_QDATA_TABLES.get(canonical)
        if not candidates:
            return None
        # Include the last prior constituent observation and the prior benchmark
        # price before applying the requested window. Never borrow a later weight.
        lower = None if canonical in _BENCHMARKS or canonical in _WEIGHT_SERIES else request.start
        if self._v2:
            source = self._v2_source(candidates)
            if not source:
                return None
            table_name, paths = source
            frame = query_frame(self._v2, table_name, lower, request.end)
        else:
            target: Path | None = None
            for table_name in candidates:
                target = _resolve_qdata_table(self.qdata_root, table_name)
                if target is not None:
                    break
            if target is None:
                return None

            if target.is_file():
                paths = [target]
                frame = pd.read_parquet(target)
            else:
                all_files = sorted(target.glob("*.parquet"))
                paths = _prune_year_files(all_files, lower, request.end)
                frame = pd.concat([pd.read_parquet(p) for p in paths], ignore_index=True)

        if frame.empty:
            return frame, paths, ["no_rows"]

        if canonical in _BENCHMARKS or canonical in _WEIGHT_SERIES:
            code = _BENCHMARKS.get(canonical) or _WEIGHT_SERIES[canonical]
            if not {"index_code", "date"} <= set(frame):
                raise DataContractError(f"{canonical} missing index identity")
            frame = frame[frame.index_code.eq(code)].copy()
            if frame.empty:
                return None
            dates = pd.to_datetime(frame.date, errors="raise")
            if dates.isna().any():
                raise DataContractError(f"{canonical} missing effective dates")
            if canonical in _WEIGHT_SERIES:
                if not {"weight", "symbol"} <= set(frame):
                    raise DataContractError(f"{canonical} missing weights")
                frame["snapshot_date"] = dates
                frame["stock_code"] = frame.symbol.map(normalize_stock_code)
                lower_date = pd.Timestamp(request.start) if request.start else dates.min()
                prior = dates[dates < lower_date].max()
                upper = pd.Timestamp(request.end) if request.end else dates.max()
                selected = dates.between(prior if pd.notna(prior) else lower_date, upper)
                out = frame.loc[selected, ["snapshot_date", "stock_code", "weight"]].copy()
                out["weight"] = pd.to_numeric(out.weight, errors="raise")
                totals = out.groupby("snapshot_date").weight.sum()
                if out.weight.isna().any() or out.weight.lt(0).any() or not totals.between(98, 102).all():
                    raise DataContractError(f"{canonical} incomplete or incorrectly scaled weights")
                return out.sort_values(["snapshot_date", "stock_code"]).reset_index(drop=True), paths, []
            if "close" not in frame or dates.duplicated().any():
                raise DataContractError(f"{canonical} invalid daily closes")
            frame = frame.assign(trade_date=dates).sort_values("trade_date")
            prices = pd.to_numeric(frame.close, errors="raise")
            if not np.isfinite(prices).all() or not prices.gt(0).all():
                raise DataContractError(f"{canonical} invalid daily closes")
            frame["daily_return"] = prices.pct_change(fill_method=None)
            frame = self._date_filter(frame, request)
            return frame.reset_index(drop=True), paths, [] if not frame.empty else ["no_rows"]

        if canonical == "option_pcr":
            # Preserve the local adapter's equal-weight mean across underlyings.
            fields = {"date", "underlying_code", "call_volume", "put_volume", "pcr_volume"}
            if not fields <= set(frame):
                return None
            frame = frame.assign(trade_date=pd.to_datetime(frame.date, errors="raise"))
            frame = self._date_filter(frame, request).copy()
            keys = ["trade_date", "underlying_code"]
            if frame[keys].isna().any().any() or frame.duplicated(keys).any():
                raise DataContractError("option_pcr invalid underlying keys")
            call = pd.to_numeric(frame.call_volume, errors="raise")
            put = pd.to_numeric(frame.put_volume, errors="raise")
            ratio = pd.to_numeric(frame.pcr_volume, errors="raise")
            if not (np.isfinite(call) & np.isfinite(put) & call.ge(0) & put.ge(0)).fillna(False).all():
                raise DataContractError("option_pcr invalid observed volumes")
            expected = put.div(call.where(call.gt(0)))
            if not np.allclose(ratio.to_numpy(float, na_value=np.nan),
                               expected.to_numpy(float, na_value=np.nan), equal_nan=True):
                raise DataContractError("option_pcr volume mismatch")
            out = frame.assign(pcr_volume=ratio).dropna(subset=["pcr_volume"]).groupby(
                "trade_date", as_index=False
            ).agg(pcr_volume=("pcr_volume", "mean"), pcr_underlying_count=("underlying_code", "nunique"))
            return out, paths, ["cross_sectional_mean_across_underlyings"] if len(out) else ["no_rows"]

        if canonical in _FINANCIAL_COLUMN_ALIASES:
            frame = _apply_column_aliases(frame, _FINANCIAL_COLUMN_ALIASES[canonical])

        rename_map: dict[str, str] = {}
        if "trade_date" not in frame.columns:
            if "date" in frame.columns:
                rename_map["date"] = "trade_date"
            elif canonical == "repurchase":
                for col in ("announce_date", "ann_date"):
                    if col in frame.columns:
                        rename_map[col] = "trade_date"
                        break
        if "stock_code" not in frame.columns:
            for col in ("symbol", "ts_code", "etf_code"):
                if col in frame.columns:
                    rename_map[col] = "stock_code"
                    break
        if canonical == "stk_limit":
            if "up_limit" not in frame.columns and "limit_up_price" in frame.columns:
                rename_map["limit_up_price"] = "up_limit"
            if "down_limit" not in frame.columns and "limit_down_price" in frame.columns:
                rename_map["limit_down_price"] = "down_limit"
        if canonical == "stock_daily":
            if "volume_shares" not in frame.columns:
                if "volume" in frame.columns:
                    rename_map["volume"] = "volume_shares"
                elif "vol" in frame.columns:
                    # Raw Tushare vol is in lots. QData volume is already shares.
                    frame["volume_shares"] = pd.to_numeric(frame.pop("vol"), errors="raise") * 100.0
            if "amount_cny" not in frame.columns:
                if "amount" in frame.columns:
                    rename_map["amount"] = "amount_cny"
                elif "amt" in frame.columns:
                    rename_map["amt"] = "amount_cny"
        else:
            if "volume" not in frame.columns and "vol" in frame.columns:
                rename_map["vol"] = "volume"
            if "amount" not in frame.columns and "amt" in frame.columns:
                rename_map["amt"] = "amount"
        if rename_map:
            frame = frame.rename(columns=rename_map)

        if canonical == "trade_calendar":
            if "exchange" not in frame.columns:
                # qdata publishes a single mainland exchange calendar.
                frame["exchange"] = "SSE"
            if "is_open" not in frame.columns and "is_trading_day" in frame.columns:
                frame["is_open"] = frame["is_trading_day"].astype("boolean").fillna(False).astype(int)

        if canonical == "daily_basic":
            if "pb" not in frame and "pb_ratio" in frame:
                frame["pb"] = frame["pb_ratio"]
            # QData daily_basic uses fractions. Legacy FullA valuation retains the
            # vendor's extra free-float field in points. Ordinary turnover has a
            # different denominator and cannot supply this field.
            if "turnover_rate_f_pct" not in frame and "turnover_rate_f" in frame:
                scale = 100.0 if table_name == "daily_basic" else 1.0
                frame["turnover_rate_f_pct"] = pd.to_numeric(frame["turnover_rate_f"], errors="raise") * scale
            for target, cny, wan in (
                ("circ_mv_cny", "circulating_market_cap", "circ_mv"),
                ("total_mv_cny", "market_cap", "total_mv"),
            ):
                if target not in frame:
                    if cny in frame:
                        # Only unversioned legacy valuation files use the old 亿元 default.
                        factor = 1.0
                        if self._v2 is None and table_name == "stock_valuation":
                            factor = {"CNY": 1, "10k_CNY": 1e4, "100m_CNY": 1e8}[self.legacy_valuation_cap_unit]
                        frame[target] = pd.to_numeric(frame[cny], errors="raise") * factor
                    elif wan in frame:
                        frame[target] = pd.to_numeric(frame[wan], errors="raise") * 10_000.0
            if "close" in frame.columns:
                frame = frame.drop(columns=["close"])

        if canonical == "moneyflow" and table_name == "money_flow":
            if "net_mf_amount_cny" not in frame and "net_inflow" in frame:
                frame["net_mf_amount_cny"] = pd.to_numeric(frame["net_inflow"], errors="raise")

        if canonical == "repurchase":
            if "repurchase_amount" not in frame.columns:
                for col in ("amount", "amt"):
                    if col in frame.columns:
                        frame = frame.rename(columns={col: "repurchase_amount"})
                        break
            for status_col in ("status", "proc"):
                if status_col in frame.columns:
                    cancelled = frame[status_col].astype(str).str.strip().isin({"停止", "撤回", "撤销", "终止"})
                    frame = frame.loc[~cancelled].copy()

        if canonical == "stock_daily" and "vwap" not in frame.columns:
            if "amount_cny" in frame.columns and "volume_shares" in frame.columns:
                vol = pd.to_numeric(frame["volume_shares"], errors="coerce")
                amt = pd.to_numeric(frame["amount_cny"], errors="coerce")
                close = pd.to_numeric(frame.get("close"), errors="coerce")
                frame["vwap"] = amt.div(vol.where(vol > 0)).fillna(close)
            elif "close" in frame.columns:
                frame["vwap"] = pd.to_numeric(frame["close"], errors="coerce")

        if "stock_code" in frame.columns:
            frame["stock_code"] = frame["stock_code"].map(normalize_stock_code)
            if request.stock_codes:
                wanted = {normalize_stock_code(s) for s in request.stock_codes}
                frame = frame[frame["stock_code"].isin(wanted)]

        if canonical == "stock_basic":
            if "stock_code" in frame.columns:
                if "fetch_date" in frame.columns:
                    frame = frame.assign(_fd=pd.to_datetime(frame["fetch_date"], errors="coerce"))
                    frame = frame.sort_values(["stock_code", "_fd"]).drop_duplicates("stock_code", keep="last").drop(columns=["_fd"])
                else:
                    frame = frame.drop_duplicates("stock_code", keep="last")
            if "is_st_static" not in frame.columns:
                if "name" in frame.columns:
                    frame["is_st_static"] = frame["name"].astype(str).str.upper().str.contains("ST", na=False)
                else:
                    frame["is_st_static"] = False

        issues: list[str] = []
        if canonical in _FINANCIAL_PIT_DATASETS:
            frame, pit_issues = self._filter_financial_pit(canonical, frame, request)
            issues.extend(pit_issues)
        elif "trade_date" in frame.columns:
            frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce")
            frame = self._date_filter(frame, request)

        if canonical == "repurchase" and not frame.empty and {"stock_code", "trade_date", "repurchase_amount"}.issubset(frame.columns):
            frame = frame.copy()
            frame["repurchase_amount"] = pd.to_numeric(frame["repurchase_amount"], errors="coerce").fillna(0.0).clip(lower=0.0)
            if frame.duplicated(["stock_code", "trade_date"]).any():
                other_cols = [c for c in frame.columns if c not in {"stock_code", "trade_date", "repurchase_amount"}]
                agg_map: dict[str, str] = {"repurchase_amount": "sum"}
                agg_map.update({c: "last" for c in other_cols})
                frame = frame.groupby(["stock_code", "trade_date"], as_index=False, sort=True).agg(agg_map)

        if frame.empty and "no_rows" not in issues:
            issues.append("no_rows")

        return frame.reset_index(drop=True), paths, issues

    def read(self, dataset_id: str, request: DataRequest) -> pd.DataFrame:
        canonical = canonical_dataset_id(dataset_id)
        key = (canonical, request.start, request.end, tuple(sorted(request.stock_codes)), tuple(request.columns), isinstance(request, FinancialHistoryRequest))
        if key in self._cache:
            return self._cache[key].copy()

        qdata_hit = self._try_read_qdata(canonical, request)
        if qdata_hit is not None:
            frame, paths, issues = qdata_hit
            contract = request_contract(canonical, request)
            missing_cols = sorted(set(contract.required_columns) - set(frame.columns))
            if missing_cols:
                if not self.fallback_to_local_tushare:
                    raise DataContractError(
                        f"{canonical} missing required canonical columns: {missing_cols}"
                    )
                # Schema mismatch on an unadapted qdata table: allow fallback to legacy provider.
            else:
                # Fail closed on PK nulls/duplicates or integrity errors even when fallback is enabled.
                validate_contract(frame, contract, canonical)
                if canonical == "stock_daily":
                    _validate_stock_daily_units(frame)
                self._fetched_at[canonical] = _time_module.time()
                self._record_source_file_mtimes(canonical, paths)
                self._qdata_datasets.add(canonical)
                self._record(canonical, request, frame, paths, issues)
                self._cache[key] = frame
                return frame.copy()

        if not self.fallback_to_local_tushare:
            raise DataContractError(
                f"qdata table unavailable for dataset={canonical!r} under {self.qdata_root} "
                "(enable fallback_to_local_tushare or switch provider to 'local_tushare')"
            )
        self._fallback_datasets.add(canonical)
        return super().read(dataset_id, request)

    def snapshot(self) -> dict[str, object]:
        payload = super().snapshot()
        payload["provider_id"] = self.provider_id
        payload["qdata_snapshot_id"] = self.qdata_manifest.stem if self.qdata_manifest else None
        payload["legacy_valuation_cap_unit"] = self.legacy_valuation_cap_unit
        payload["qdata_root"] = str(self.qdata_root) if self.qdata_root else None
        payload["fallback_to_local_tushare"] = self.fallback_to_local_tushare
        payload["qdata_datasets"] = sorted(self._qdata_datasets)
        payload["fallback_datasets"] = sorted(self._fallback_datasets)
        return payload
