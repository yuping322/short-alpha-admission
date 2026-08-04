"""Public Python entry point for the admission workflow."""

from ..workflows.admission import run_registered

__all__ = ["run_registered"]
