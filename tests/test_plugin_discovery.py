from __future__ import annotations

from importlib.metadata import EntryPoint

import pytest

import short_alpha_admission.plugins.discovery as discovery
from short_alpha_admission.plugins.discovery import PluginCompatibilityError, load_catalog


def test_missing_metadata_does_not_trigger_source_tree_import(monkeypatch) -> None:
    monkeypatch.setattr(discovery, "entry_points", lambda **_kwargs: ())
    monkeypatch.setattr(
        discovery.importlib,
        "import_module",
        lambda _name: pytest.fail("discovery must not import a checkout fallback"),
    )
    assert discovery.discover("short_alpha_admission.coordination") == ()


def test_installed_extension_metadata_exposes_all_catalogs() -> None:
    expected = {
        "short_alpha_admission.registry",
        "short_alpha_admission.data_sources",
        "short_alpha_admission.policies",
        "short_alpha_admission.coordination",
        "short_alpha_admission.resources",
        "short_alpha_admission.configs",
    }
    assert all(discovery.discover(group) for group in expected)
    assert discovery.discover("short_alpha_admission.integrations") == ()
    assert discovery.discover("short_alpha_admission.commands") == ()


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
