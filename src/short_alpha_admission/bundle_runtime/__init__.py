"""SAA-owned StrategyBundle admission receipt gate (formerly in quant_core.runtime)."""

from __future__ import annotations

from .kernel import LoadedStrategy, RuntimeKernel
from .receipts import (
    AdmissionReceipts,
    BundleIdentity,
    ReceiptGate,
    RuntimeAdmissionError,
    RuntimeExecutionError,
    RuntimeLoadError,
)

__all__ = [
    "AdmissionReceipts",
    "BundleIdentity",
    "LoadedStrategy",
    "ReceiptGate",
    "RuntimeAdmissionError",
    "RuntimeExecutionError",
    "RuntimeKernel",
    "RuntimeLoadError",
]