"""Stable non-CLI entry points for the admission runtime."""

__all__ = ["exit_code_for_run", "run_registered", "integrate_admission_features"]


def __getattr__(name: str):
    if name in {"exit_code_for_run", "run_registered"}:
        from . import runner
        return getattr(runner, name)
    if name == "integrate_admission_features":
        from .runner_integration import integrate_admission_features
        return integrate_admission_features
    raise AttributeError(name)
