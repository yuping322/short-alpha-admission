from __future__ import annotations

import pytest

pytest.importorskip("quant_core.runtime")

from quant_core.runtime import AdmissionReceipts, BundleIdentity, RuntimeAdmissionError
from short_alpha_admission.runtime import execute_admitted_strategy, load_admitted_strategy


def _identity() -> BundleIdentity:
    return BundleIdentity(
        strategy_id="short_reversal_v1",
        strategy_version="1.0.0",
        bundle_digest="sha256:" + "d" * 64,
        consumer_id="saa",
    )


def _receipts(identity: BundleIdentity) -> AdmissionReceipts:
    return AdmissionReceipts(
        bundle_validation={
            "status": "PASS",
            "strategy_id": identity.strategy_id,
            "strategy_version": identity.strategy_version,
            "bundle_digest": identity.bundle_digest,
        },
        consumer_integration={
            "status": "PASS",
            "consumer_id": identity.consumer_id,
            "strategy_id": identity.strategy_id,
            "strategy_version": identity.strategy_version,
            "bundle_digest": identity.bundle_digest,
        },
    )


def test_saa_adapter_is_loaded_only_after_admission() -> None:
    identity = _identity()
    called = False

    def loader():
        nonlocal called
        called = True
        return lambda request, context: {"signal": request}

    valid = _receipts(identity)
    invalid = AdmissionReceipts(
        bundle_validation={**valid.bundle_validation, "bundle_digest": "sha256:" + "e" * 64},
        consumer_integration=valid.consumer_integration,
    )

    with pytest.raises(RuntimeAdmissionError):
        load_admitted_strategy(identity, loader, invalid)
    assert called is False


def test_saa_adapter_keeps_signal_semantics() -> None:
    identity = _identity()
    request = {"signal_date": "2026-09-10", "hold_days": 5}
    context = {"known_at": "2026-09-10T08:00:00+08:00"}
    loaded = load_admitted_strategy(
        identity,
        lambda: lambda incoming_request, incoming_context: {
            "kind": "saa_alpha_signal",
            "request": incoming_request,
            "context": incoming_context,
        },
        _receipts(identity),
    )

    result = execute_admitted_strategy(loaded, request, context)
    assert result["kind"] == "saa_alpha_signal"
    assert result["request"] is request
    assert result["context"] is context
