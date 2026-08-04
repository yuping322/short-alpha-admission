"""Stable non-CLI entry points for the admission runtime."""

__all__ = ["run_registered", "integrate_admission_features"]


def __getattr__(name: str):
    if name == "run_registered":
        from .runner import run_registered
        return run_registered
    if name == "integrate_admission_features":
        from .runner_integration import integrate_admission_features
        return integrate_admission_features
    raise AttributeError(name)
