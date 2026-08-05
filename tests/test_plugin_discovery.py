from __future__ import annotations

from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

import short_alpha_admission.plugins.discovery as discovery
from short_alpha_admission.plugins.discovery import PluginCompatibilityError, load_catalog


def test_source_checkout_discovers_coordination_without_installed_metadata(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "entry_points", lambda **_kwargs: ())
    entries = discovery.discover(
        "short_alpha_admission.coordination", project_root=Path(__file__).resolve().parents[1],
    )
    assert len(entries) == 1
    assert entries[0].value.endswith(":coordinate_signals")


def test_incompatible_plugin_api_is_rejected_before_use(monkeypatch) -> None:
    class Catalog:
        plugin_api_version = "999"

        def provider_factory(self):
            raise AssertionError("must not be called")

    monkeypatch.setattr(discovery, "load", lambda _entry: Catalog())
    entry = EntryPoint(
        name="bad", value="example.invalid:plugin", group="short_alpha_admission.data_sources",
    )
    with pytest.raises(PluginCompatibilityError, match="incompatible"):
        load_catalog(entry, kind="data source", required_methods=("provider_factory",))
