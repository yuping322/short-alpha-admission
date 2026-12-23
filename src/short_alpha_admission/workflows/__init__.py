"""Thin orchestration entry points for the online paper-execution runtime."""

__all__ = ["PreflightIssue", "PreflightReport", "evaluate_preflight"]


def __getattr__(name: str):
    if name in {"PreflightIssue", "PreflightReport", "evaluate_preflight"}:
        from .preflight import PreflightIssue, PreflightReport, evaluate_preflight
        return {"PreflightIssue": PreflightIssue, "PreflightReport": PreflightReport,
                "evaluate_preflight": evaluate_preflight}[name]
    raise AttributeError(name)
