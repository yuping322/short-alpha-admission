from __future__ import annotations

import re
import hashlib

import pandas as pd

from short_alpha_admission.data import is_a_share_stock_code


EMPTY_COLUMNS = {
    "trade_calendar": ["exchange", "trade_date", "is_open", "pretrade_date"],
    "stock_daily": ["stock_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "pct_change", "vwap"],
    "stk_limit": ["stock_code", "trade_date", "pre_close", "up_limit", "down_limit"],
    "daily_basic": ["stock_code", "trade_date", "close", "pe", "pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate_f"],
    "moneyflow": ["stock_code", "trade_date", "net_mf_amount"],
    "benchmark_csi1000": ["trade_date", "close", "daily_return"],
    "benchmark_zz500": ["trade_date", "close", "daily_return"],
    "option_pcr": ["trade_date", "option_symbol", "pcr_volume"],
    "industry_pit": ["stock_code", "trade_date", "industry_l2"],
    "repurchase": ["stock_code", "trade_date", "repurchase_amount", "proc"],
}


def canonical_code(value: object) -> str:
    text = str(value).strip()
    if "." in text:
        left, right = text.split(".", 1)
        if right.upper() in {"SH", "SZ", "BJ"}:
            return f"{right.lower()}.{left.zfill(6)}"
        if left.lower() in {"sh", "sz", "bj"}:
            return f"{left.lower()}.{right.zfill(6)}"
    digits = re.sub(r"\D", "", text)[-6:]
    if len(digits) != 6:
        return ""
    return ("bj" if digits.startswith(("4", "8")) else "sh" if digits.startswith(("5", "6", "9")) else "sz") + "." + digits


def _stock_day(frame: pd.DataFrame, dataset_id: str) -> pd.DataFrame:
    out = frame.copy()
    if "ts_code" in out:
        out["stock_code"] = out["ts_code"].map(canonical_code)
    elif "stock_code" in out:
        out["stock_code"] = out["stock_code"].map(canonical_code)
    out["trade_date"] = pd.to_datetime(out.get("trade_date"), errors="coerce")
    if dataset_id == "stock_daily":
        out = out.rename(columns={"vol": "volume", "pct_chg": "pct_change"})
        volume = pd.to_numeric(out.get("volume"), errors="coerce")
        amount = pd.to_numeric(out.get("amount"), errors="coerce")
        if "vwap" not in out:
            out["vwap"] = amount.where(amount > 0) / volume.where(volume > 0)
        cols = ["stock_code", "trade_date", "open", "high", "low", "close", "volume", "amount", "pct_change", "vwap", "pre_close"]
    elif dataset_id == "stk_limit":
        cols = ["stock_code", "trade_date", "pre_close", "up_limit", "down_limit"]
    elif dataset_id == "daily_basic":
        cols = ["stock_code", "trade_date", "close", "pe", "pe_ttm", "pb", "ps", "ps_ttm", "total_mv", "circ_mv", "turnover_rate", "turnover_rate_f", "volume_ratio", "free_share", "limit_status"]
    elif dataset_id == "moneyflow":
        cols = ["stock_code", "trade_date", "buy_lg_vol", "sell_lg_vol", "buy_lg_amount", "sell_lg_amount", "buy_elg_amount", "sell_elg_amount", "buy_elg_vol", "sell_elg_vol", "buy_sm_vol", "sell_sm_vol", "buy_md_vol", "sell_md_vol", "net_mf_vol", "net_mf_amount", "trade_count"]
    else:
        raise KeyError(dataset_id)
    return out[[column for column in cols if column in out.columns]].dropna(subset=["stock_code", "trade_date"])


def normalize(dataset_id: str, frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty and dataset_id != "lhb_detail_summary":
        try:
            return pd.DataFrame(columns=EMPTY_COLUMNS[dataset_id])
        except KeyError as exc:
            raise KeyError(f"unsupported refresh dataset: {dataset_id}") from exc
    if dataset_id in {"stock_daily", "stk_limit", "daily_basic", "moneyflow"}:
        return _stock_day(frame, dataset_id)
    if dataset_id == "industry_pit":
        out = frame.copy()
        out["trade_date"] = pd.to_datetime(out.get("trade_date"), errors="coerce")
        out["stock_code"] = out.get("ts_code", out.get("stock_code", pd.Series("", index=out.index))).map(canonical_code)
        if "l1_name" in out.columns:
            out["industry_l1"] = out["l1_name"]
        out["industry_l2"] = out.get("l2_name", out.get("industry_l2", pd.Series(index=out.index))).fillna(
            out.get("l1_name", pd.Series(index=out.index))
        )
        return out[["stock_code", "trade_date", "industry_l2"]].dropna(subset=["stock_code", "trade_date", "industry_l2"])
    if dataset_id == "lhb_detail_summary":
        out = frame.copy()
        if out.empty:
            return pd.DataFrame(columns=[
                "stock_code", "trade_date", "event_id", "amount_cny", "net_buy_cny", "float_mv_cny", "inst_hint",
                "net_buy_ratio", "reason_text", "pct_change", "net_amount_ratio", "turnover_rate",
                "source_download_batch", "source_attempt_id", "source_payload_sha256",
            ])
        out["trade_date"] = pd.to_datetime(out.get("上榜日", out.get("trade_date")), errors="coerce")
        source_codes = out.get("代码", out.get("stock_code", pd.Series("", index=out.index)))
        out = out.loc[source_codes.map(is_a_share_stock_code)].copy()
        out["stock_code"] = source_codes.loc[out.index].map(canonical_code)
        out["amount_cny"] = pd.to_numeric(out.get("龙虎榜成交额", out.get("amount_cny")), errors="coerce")
        out["net_buy_cny"] = pd.to_numeric(out.get("龙虎榜净买额", out.get("net_buy_cny")), errors="coerce")
        out["float_mv_cny"] = pd.to_numeric(out.get("流通市值", out.get("float_mv_cny")), errors="coerce")
        out["net_buy_ratio"] = pd.to_numeric(out.get("净买额占总成交比", out.get("net_buy_ratio")), errors="coerce")
        out["reason_text"] = out.get("上榜原因", out.get("reason_text", pd.Series("", index=out.index))).fillna("").astype(str)
        out["pct_change"] = pd.to_numeric(out.get("涨跌幅", out.get("pct_change")), errors="coerce")
        out["net_amount_ratio"] = out["net_buy_ratio"]
        out["turnover_rate"] = pd.to_numeric(out.get("换手率", out.get("turnover_rate")), errors="coerce")
        text = out.get("解读", pd.Series("", index=out.index)).fillna("").astype(str)
        out["inst_hint"] = out.get("inst_hint", text.str.contains("机构买入", na=False)).fillna(False).astype(bool)
        out["source_download_batch"] = out.get("下载批次月", pd.Series(pd.NA, index=out.index))
        out["source_attempt_id"] = out.get("source_attempt_id", pd.Series(pd.NA, index=out.index))
        out["source_payload_sha256"] = out.get("source_payload_sha256", pd.Series(pd.NA, index=out.index))
        # Eastmoney can return multiple independent listing reasons for one
        # stock on the same day.  The provider contract is event-level, so do
        # not collapse those rows into a stock/day key.  Exact duplicate
        # payloads, however, must not become distinct synthetic events.
        identity_columns = [
            "stock_code", "trade_date", "reason_text", "net_buy_cny", "float_mv_cny",
            "net_buy_ratio", "pct_change", "turnover_rate",
        ]
        identity_values = out[identity_columns].apply(
            lambda column: column.map(lambda value: "" if pd.isna(value) else str(value))
        )
        identity = identity_values.agg(lambda row: "\x1f".join(row.tolist()), axis=1)
        out = out.loc[~identity.duplicated(keep="first")].copy()
        identity = identity.loc[out.index]
        digest = identity.map(lambda value: hashlib.sha256(value.encode("utf-8")).hexdigest()[:20])
        out["event_id"] = "akshare:" + digest
        columns = [
            "stock_code", "trade_date", "event_id", "amount_cny", "net_buy_cny", "float_mv_cny", "inst_hint",
            "net_buy_ratio", "reason_text", "pct_change", "net_amount_ratio", "turnover_rate",
            "source_download_batch", "source_attempt_id", "source_payload_sha256",
        ]
        return out[columns].dropna(subset=["stock_code", "trade_date"])
    out = frame.copy()
    if dataset_id == "trade_calendar":
        out = out.rename(columns={"cal_date": "trade_date"})
        out["trade_date"] = pd.to_datetime(out.get("trade_date"), errors="coerce")
        return out[[column for column in ["exchange", "trade_date", "is_open", "pretrade_date"] if column in out.columns]].dropna(subset=["trade_date", "is_open"])
    out["trade_date"] = pd.to_datetime(out.get("trade_date"), errors="coerce")
    if dataset_id in {"benchmark_csi1000", "benchmark_zz500"}:
        out = out.rename(columns={"pct_chg": "pct_change", "vol": "volume"})
        if "daily_return" not in out:
            out["daily_return"] = pd.to_numeric(out.get("pct_change"), errors="coerce") / 100.0
        return out[[column for column in ["ts_code", "trade_date", "close", "open", "high", "low", "pre_close", "change", "pct_change", "volume", "amount", "daily_return"] if column in out.columns]].dropna(subset=["trade_date", "close"])
    if dataset_id == "repurchase":
        out = frame.copy()
        if out.empty:
            return pd.DataFrame(columns=EMPTY_COLUMNS["repurchase"])
        raw_codes = out.get("ts_code", out.get("stock_code", pd.Series("", index=out.index)))
        out = out.loc[raw_codes.map(is_a_share_stock_code)].copy()
        if out.empty:
            return pd.DataFrame(columns=EMPTY_COLUMNS["repurchase"])
        out["stock_code"] = raw_codes.loc[out.index].map(canonical_code)
        out["trade_date"] = pd.to_datetime(out.get("ann_date", out.get("trade_date")), errors="coerce")
        out["repurchase_amount"] = (
            pd.to_numeric(out.get("amount", out.get("repurchase_amount")), errors="coerce")
            .fillna(0.0)
            .clip(lower=0.0)
        )
        out["proc"] = out.get("proc", pd.Series("", index=out.index)).fillna("").astype(str)
        out = out.dropna(subset=["stock_code", "trade_date"])
        if out.empty:
            return pd.DataFrame(columns=EMPTY_COLUMNS["repurchase"])
        grouped = (
            out.groupby(["stock_code", "trade_date"], as_index=False)
            .agg({"repurchase_amount": "sum", "proc": "last"})
        )
        return grouped[["stock_code", "trade_date", "repurchase_amount", "proc"]]
    if dataset_id == "option_pcr":
        return out.dropna(subset=["trade_date", "option_symbol"])
    raise KeyError(dataset_id)
