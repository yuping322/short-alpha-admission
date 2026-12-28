from __future__ import annotations

import re

import numpy as np
import pandas as pd


_A_SHARE_PREFIXES = (
    "000", "001", "002", "003", "300", "301",
    "600", "601", "603", "605", "688", "689",
)
_BEIJING_A_SHARE_PREFIXES = ("43", "83", "87", "88", "92")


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


def is_a_share_stock_code(value: object) -> bool:
    """Return whether *value* identifies an exchange-listed mainland A share.

    LHB feeds also contain convertible bonds, ETFs and B shares.  Their bare
    six-digit codes can otherwise be normalized into plausible-looking stock
    codes and reach the equity settlement pipeline.
    """
    text = str(value).strip()
    if "." in text:
        left, right = text.split(".", 1)
        if left.lower() in {"sh", "sz", "bj"}:
            digits = re.sub(r"\D", "", right)
        elif right.upper() in {"SH", "SZ", "BJ"}:
            digits = re.sub(r"\D", "", left)
        else:
            return False
    else:
        digits = re.sub(r"\D", "", text)
    if len(digits) != 6:
        return False
    # AVIC Chengfei has used this Shenzhen A-share code since 2025-02-17.
    return digits == "302132" or digits.startswith(_A_SHARE_PREFIXES + _BEIJING_A_SHARE_PREFIXES)


def zscore(values: pd.Series) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce").astype(float)
    clean = numeric.replace([np.inf, -np.inf], np.nan)
    with np.errstate(over="ignore", invalid="ignore"):
        std = clean.std(ddof=0)
        mean = clean.mean()
    if not np.isfinite(std) or std == 0 or not np.isfinite(mean):
        return pd.Series(0.0, index=values.index, dtype=float)
    return (clean - mean) / std


__all__ = ["is_a_share_stock_code", "normalize_stock_code", "require_unique", "zscore"]
