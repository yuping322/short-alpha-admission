from __future__ import annotations

import re

import numpy as np
import pandas as pd


def require_unique(frame: pd.DataFrame, keys: list[str], source: str) -> pd.DataFrame:
    """Fail before a many-to-many join can silently inflate holdings or PnL."""
    if frame.empty:
        return frame
    duplicate_count = int(frame.duplicated(keys).sum())
    if duplicate_count:
        raise ValueError(f"{source} has {duplicate_count} duplicate rows on {keys}")
    return frame


def normalize_stock_code(value: object) -> str:
    """Return the one canonical exchange-prefixed A-share stock code."""
    text = str(value).strip()
    if "." in text:
        left, right = text.split(".", 1)
        if left.lower() in {"sh", "sz", "bj"}:
            digits = right.zfill(6)
            exchange = "bj" if digits.startswith("92") else left.lower()
            return f"{exchange}.{digits}"
        if right.upper() in {"SH", "SZ", "BJ"}:
            return f"{right.lower()}.{left.zfill(6)}"
    digits = re.sub(r"\D", "", text)[-6:]
    if len(digits) != 6:
        return ""
    exchange = "bj" if digits.startswith(("4", "8", "92")) else "sh" if digits.startswith(("5", "6", "9")) else "sz"
    return f"{exchange}.{digits}"


def zscore(values: pd.Series) -> pd.Series:
    std = values.std(ddof=0)
    if not np.isfinite(std) or std == 0:
        return pd.Series(0.0, index=values.index)
    return (values - values.mean()) / std


__all__ = ["normalize_stock_code", "require_unique", "zscore"]
