"""Versioned control policies supplied by the extension project.

Adding ``policies/<policy_id>.py`` is sufficient to make a new policy
discoverable; the stable core only knows the catalog contract.
"""

from importlib import import_module


class PolicyCatalog:
    plugin_api_version = "1"
    catalog_id = "short_alpha_admission_extensions"
    version = "0.1.0"

    @staticmethod
    def resolve_policy(policy_id: str):
        module_name = f"short_alpha_admission_extensions.policies.{policy_id}"
        try:
            return import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name != module_name:
                raise
            raise KeyError(f"unknown policy extension: {policy_id}") from exc


plugin = PolicyCatalog()
