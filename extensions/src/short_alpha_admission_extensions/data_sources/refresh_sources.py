from __future__ import annotations

from dataclasses import dataclass
import time
import pandas as pd

@dataclass
class TushareDailySource:
    """Thin, injectable adapter over the date-scoped Tushare endpoints."""

    pro: object
    source_id: str = "tushare_pro"
    max_retries: int = 3
    retry_delay_seconds: float = 1.0

    def _call_with_retry(self, fn):
        last_exc: Exception | None = None
        for attempt in range(max(1, int(self.max_retries))):
            try:
                return fn()
            except Exception as exc:
                last_exc = exc
                if attempt + 1 >= max(1, int(self.max_retries)):
                    raise
                time.sleep(self.retry_delay_seconds * (attempt + 1))
        raise last_exc  # pragma: no cover

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        target = pd.Timestamp(trade_date)
        date = target.strftime("%Y%m%d")
        if dataset_id == "industry_pit":
            classes = self._call_with_retry(lambda: self.pro.index_classify(src="SW2021"))
            if classes is None or classes.empty:
                return pd.DataFrame()
            target = pd.Timestamp(trade_date)
            frames = []
            for row in classes.loc[classes["level"].eq("L1")].itertuples(index=False):
                for is_new in ("Y", "N"):
                    members = self._call_with_retry(
                        lambda l1=row.index_code, flag=is_new: self.pro.index_member_all(l1_code=l1, is_new=flag)
                    )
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
            "benchmark_zz500": lambda: self.pro.index_daily(ts_code="000905.SH", trade_date=date),
            "trade_calendar": lambda: self.pro.trade_cal(
                exchange="SSE", start_date=date,
                end_date=(target + pd.Timedelta(days=21)).strftime("%Y%m%d"),
            ),
        }
        if dataset_id not in calls:
            raise KeyError(f"unsupported Tushare daily dataset: {dataset_id}")
        frame = self._call_with_retry(calls[dataset_id])
        return frame.copy() if isinstance(frame, pd.DataFrame) else pd.DataFrame()

@dataclass
class AksharePCRSource:
    """Date-scoped SSE option PCR source."""

    source_id: str = "akshare_sse_option_stats"

    def fetch(self, dataset_id: str, trade_date: str) -> pd.DataFrame:
        if dataset_id != "option_pcr":
            raise KeyError(dataset_id)
        import akshare as ak
        raw = ak.option_daily_stats_sse(date=pd.Timestamp(trade_date).strftime("%Y%m%d"))
        if raw is None or raw.empty:
            return pd.DataFrame()
        return pd.DataFrame({
            "trade_date": pd.Timestamp(trade_date),
            "option_symbol": raw.get("合约标的代码", pd.Series("", index=raw.index)).astype(str),
            "option_name": raw.get("合约标的名称", pd.Series("", index=raw.index)).astype(str),
            "pcr_volume": pd.to_numeric(raw.get("认沽/认购", pd.Series(index=raw.index)), errors="coerce"),
            "call_volume": pd.to_numeric(raw.get("认购成交量", pd.Series(index=raw.index)), errors="coerce"),
            "put_volume": pd.to_numeric(raw.get("认沽成交量", pd.Series(index=raw.index)), errors="coerce"),
            "total_volume": pd.to_numeric(raw.get("总成交量", pd.Series(index=raw.index)), errors="coerce"),
        })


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
