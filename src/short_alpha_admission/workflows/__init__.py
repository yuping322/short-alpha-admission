"""Thin orchestration entry points for the three-stage runtime."""

__all__ = ["PreflightIssue", "PreflightReport", "evaluate_preflight", "integrate_admission_features", "run_registered"]


def __getattr__(name: str):
    if name == "run_registered":
        from .admission import run_registered
        return run_registered
    if name == "integrate_admission_features":
        from .integration import integrate_admission_features
        return integrate_admission_features
    if name in {"PreflightIssue", "PreflightReport", "evaluate_preflight"}:
        from .preflight import PreflightIssue, PreflightReport, evaluate_preflight
        return {"PreflightIssue": PreflightIssue, "PreflightReport": PreflightReport,
                "evaluate_preflight": evaluate_preflight}[name]
    raise AttributeError(name)
