"""SAA application composition for the shared runtime kernel.

SAA owns its signal/alpha protocol, T+1 and holding-period semantics, data
providers, paper workflow, and lifecycle. This module only connects a
consumer-normalized SAA adapter to quant-core's receipt gate and invocation
wrapper.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from short_alpha_admission.bundle_runtime import (
    AdmissionReceipts,
    BundleIdentity,
    LoadedStrategy,
    RuntimeKernel,
)


SAAAdapter = Callable[[Any, Any], Any]


def load_admitted_strategy(
    identity: BundleIdentity,
    adapter_loader: Callable[[], SAAAdapter],
    receipts: AdmissionReceipts,
) -> LoadedStrategy[SAAAdapter]:
    """Verify the two receipts before loading an SAA adapter."""

    return RuntimeKernel().load(identity, adapter_loader, receipts)


def execute_admitted_strategy(
    loaded: LoadedStrategy[SAAAdapter],
    request: Any,
    context: Any,
) -> Any:
    """Execute an SAA adapter with SAA-owned request/context/result objects."""

    return RuntimeKernel().execute(loaded, request, context)


__all__ = ["SAAAdapter", "execute_admitted_strategy", "load_admitted_strategy"]
