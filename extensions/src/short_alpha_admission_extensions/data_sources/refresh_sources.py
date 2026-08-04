from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol
import subprocess

import pandas as pd


class DailySource(Protocol):
    source_id: str

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame: ...


@dataclass
class RoutedSource:
    """Dispatch datasets to independent providers while preserving one receipt."""

    routes: dict[str, DailySource]
    source_id: str = "routed_daily_sources"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        try:
            return self.routes[dataset_id].fetch(dataset_id, trade_date)
        except KeyError as exc:
            raise KeyError(f"no source route for {dataset_id}") from exc

    def set_stage_path(self, stage_path: Path) -> None:
        """Pass an attempt-private staging path to stage-aware sources."""
        seen: set[int] = set()
        for source in self.routes.values():
            if id(source) in seen:
                continue
            seen.add(id(source))
            setter = getattr(source, "set_stage_path", None)
            if callable(setter):
                setter(stage_path)


@dataclass
class TushareDailySource:
    """Thin, injectable adapter over the six date-scoped Tushare endpoints."""

    pro: object
    source_id: str = "tushare_pro"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        target = pd.Timestamp(trade_date)
        date = target.strftime("%Y%m%d")
        if dataset_id == "industry_pit":
            classes = self.pro.index_classify(src="SW2021")
            if classes is None or classes.empty:
                return pd.DataFrame()
            target = pd.Timestamp(trade_date)
            frames = []
            for row in classes.loc[classes["level"].eq("L1")].itertuples(index=False):
                for is_new in ("Y", "N"):
                    members = self.pro.index_member_all(l1_code=row.index_code, is_new=is_new)
                    if members is None or members.empty:
                        continue
                    begin = pd.to_datetime(members.get("in_date"), format="%Y%m%d", errors="coerce")
                    finish = pd.to_datetime(members.get("out_date"), format="%Y%m%d", errors="coerce").fillna(target)
                    frames.append(members.loc[(begin <= target) & (finish >= target)].copy())
            if not frames:
                return pd.DataFrame()
            result = pd.concat(frames, ignore_index=True).drop_duplicates("ts_code", keep="last")
            result["trade_date"] = target
            return result
        calls = {
            "stock_daily": lambda: self.pro.daily(trade_date=date),
            "stk_limit": lambda: self.pro.stk_limit(trade_date=date),
            "daily_basic": lambda: self.pro.daily_basic(trade_date=date),
            "moneyflow": lambda: self.pro.moneyflow(trade_date=date),
            "benchmark_csi1000": lambda: self.pro.index_daily(ts_code="000852.SH", trade_date=date),
            "trade_calendar": lambda: self.pro.trade_cal(
                exchange="SSE", start_date=date,
                end_date=(target + pd.Timedelta(days=21)).strftime("%Y%m%d"),
            ),
        }
        if dataset_id not in calls:
            raise KeyError(f"unsupported Tushare daily dataset: {dataset_id}")
        frame = calls[dataset_id]()
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()


@dataclass
class AksharePCRSource:
    """Date-scoped SSE option PCR source with a Tushare volume fallback."""

    source_id: str = "akshare_sse_option_stats"
    tushare_pro: object | None = None

    def _tushare_volume_pcr(self, trade_date: str) -> pd.DataFrame:
        """Derive SSE put/call volume from the same-day option tape.

        SSE's aggregate endpoint has changed its payload schema several times.
        Tushare's contract-level tape plus option master is a transparent,
        date-scoped fallback; it never carries an older PCR forward.
        """
        if self.tushare_pro is None:
            import tushare as ts

            pro = ts.pro_api()
        else:
            pro = self.tushare_pro
        date = pd.Timestamp(trade_date).strftime("%Y%m%d")
        try:
            daily = pro.opt_daily(exchange="SSE", trade_date=date)
            basic = pro.opt_basic(
                exchange="SSE",
                fields="ts_code,call_put,list_date,delist_date",
            )
        except Exception:
            # A vendor schema/API failure must degrade to an auditable empty
            # source response, not leak a KeyError out of the refresh loop.
            return pd.DataFrame()
        if (
            not isinstance(daily, pd.DataFrame)
            or daily.empty
            or not isinstance(basic, pd.DataFrame)
            or basic.empty
            or not {"ts_code", "vol"}.issubset(daily.columns)
            or not {"ts_code", "call_put"}.issubset(basic.columns)
        ):
            return pd.DataFrame()
        merged = daily.merge(basic[["ts_code", "call_put"]], on="ts_code", how="left")
        volume = pd.to_numeric(merged["vol"], errors="coerce").fillna(0.0)
        kind = merged.get("call_put", pd.Series("", index=merged.index)).astype(str).str.upper()
        call_volume = float(volume.loc[kind.eq("C")].sum())
        put_volume = float(volume.loc[kind.eq("P")].sum())
        if call_volume <= 0.0 or put_volume < 0.0:
            return pd.DataFrame()
        return pd.DataFrame({
            "trade_date": [pd.Timestamp(trade_date)],
            "option_symbol": ["SSE_ALL"],
            "option_name": ["SSE option volume aggregate"],
            "pcr_volume": [put_volume / call_volume],
            "call_volume": [call_volume],
            "put_volume": [put_volume],
            "total_volume": [call_volume + put_volume],
        })

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        if dataset_id != "option_pcr":
            raise KeyError(dataset_id)
        try:
            import akshare as ak
            raw = ak.option_daily_stats_sse(date=pd.Timestamp(trade_date).strftime("%Y%m%d"))
        except Exception:
            raw = pd.DataFrame()
        if raw is not None and not raw.empty:
            out = pd.DataFrame({
                "trade_date": pd.Timestamp(trade_date),
                "option_symbol": raw.get("合约标的代码", pd.Series("", index=raw.index)).astype(str),
                "option_name": raw.get("合约标的名称", pd.Series("", index=raw.index)).astype(str),
                "pcr_volume": pd.to_numeric(raw.get("认沽/认购", pd.Series(index=raw.index)), errors="coerce"),
                "call_volume": pd.to_numeric(raw.get("认购成交量", pd.Series(index=raw.index)), errors="coerce"),
                "put_volume": pd.to_numeric(raw.get("认沽成交量", pd.Series(index=raw.index)), errors="coerce"),
                "total_volume": pd.to_numeric(raw.get("总成交量", pd.Series(index=raw.index)), errors="coerce"),
            })
            if out["pcr_volume"].notna().any():
                return out
        try:
            return self._tushare_volume_pcr(trade_date)
        except Exception:
            return pd.DataFrame()


@dataclass
class AkshareLHBSource:
    """Date-scoped Eastmoney LHB detail source.

    The normalizer owns the provider-facing canonical schema.  This adapter
    deliberately returns the vendor payload intact so source-schema changes
    remain visible to validation instead of being silently fabricated.
    """

    source_id: str = "akshare_eastmoney_lhb_detail"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        if dataset_id != "lhb_detail_summary":
            raise KeyError(dataset_id)
        import akshare as ak

        date = pd.Timestamp(trade_date).strftime("%Y%m%d")
        frame = ak.stock_lhb_detail_em(start_date=date, end_date=date)
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()


@dataclass
class ExistingE5CFactorSource:
    """Validate a factor artifact produced by the pinned analysis_v2 release.

    The factor producer is intentionally external.  This adapter never imports
    analysis_v2 internals or fabricates a factor file when production fails.
    """

    factor_root: Path
    command: tuple[str, ...] | None = None
    workdir: Path | None = None
    source_id: str = "analysis_v2_factor_artifact"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        if dataset_id != "e5c_factor_cache":
            raise KeyError(dataset_id)
        date = pd.Timestamp(trade_date).strftime("%Y-%m-%d")
        if self.command:
            command = [part.format(date=date) for part in self.command]
            if "{date}" not in " ".join(self.command):
                command.extend(["--date", date])
            subprocess.run(command, cwd=self.workdir, check=True, capture_output=True, text=True)
        path = self.factor_root / date[:4] / date / "factors.parquet"
        return pd.read_parquet(path) if path.exists() else pd.DataFrame()


@dataclass
class EmbeddedE5CFactorSource:
    """Build the paper E5c base-factor cache from the project-owned formula.

    The current day's ``stock_daily`` payload must already be staged by
    :class:`DailyRefresh`.  Historical rows are read only from the canonical
    local cache; the staged rows overwrite a same-day retry in memory.  This
    keeps a failed release from leaking incomplete data into a factor file.
    """

    root: Path
    source_id: str = "qsearch_embedded_e5c_v2"
    stage_path: Path | None = None

    def set_stage_path(self, stage_path: Path) -> None:
        self.stage_path = Path(stage_path)

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        if dataset_id != "e5c_factor_cache":
            raise KeyError(dataset_id)

        from short_alpha_admission.market_data import DataRequest, LocalTushareProvider
        from short_alpha_admission_extensions.strategies.e5c import _compute_embedded_factors, _lookback_date

        date = pd.Timestamp(trade_date).normalize()
        stage_path = ((self.stage_path / "stock_daily.parquet") if self.stage_path is not None else (
            Path(self.root) / "data" / ".staging" / "daily_refresh"
            / f"trade_date={date:%Y-%m-%d}" / "stock_daily.parquet"
        ))
        if not stage_path.exists():
            raise FileNotFoundError(f"staged stock_daily is required before E5c build: {stage_path}")

        provider = LocalTushareProvider(Path(self.root), strict=False)
        history = provider.read(
            "stock_daily",
            DataRequest.build(start=_lookback_date(str(date.date())), end=str(date.date())),
        )
        current = pd.read_parquet(stage_path)
        # The canonical provider exposes CNY/share units while the staged raw
        # cache uses local storage units.  The formula only consumes close for
        # these three base factors, so normalize the shared shape explicitly.
        current = current.rename(columns={"volume": "volume_shares", "amount": "amount_cny"})
        current["trade_date"] = pd.to_datetime(current["trade_date"], errors="coerce")
        combined = pd.concat([history, current], ignore_index=True, sort=False)
        combined = (
            combined.drop_duplicates(["stock_code", "trade_date"], keep="last")
            .sort_values(["stock_code", "trade_date"])
            .reset_index(drop=True)
        )
        factors = _compute_embedded_factors(combined)
        columns = [
            "stock_code", "trade_date", "factor_basis_mom_ic",
            "factor_basis_mtrend_lowvol", "factor_basis_ic_sma20",
        ]
        out = factors.loc[factors["trade_date"].eq(date), columns].copy()
        if out.empty:
            return out
        # The on-disk artifact keeps analysis_v2's compatibility schema, while
        # the project provider normalizes it back to stock_code/trade_date.
        return out.rename(columns={"stock_code": "symbol", "trade_date": "date"})


def fetched_at_utc() -> str:
    return datetime.now(timezone.utc).isoformat()
