"""Decision-layer compatibility namespace.

The canonical implementations are split between ``control``, ``execution``,
``review`` and ``plugins``.  This package preserves the cohesive public
namespace proposed for the decision layer without copying those rules.
"""
# ruff: noqa: F401,F403
from short_alpha_admission.review.decision import *
from short_alpha_admission.control.activation import *
from short_alpha_admission.control.allocation import *
from short_alpha_admission.control.regime import *
from short_alpha_admission.control.rotation import *
from short_alpha_admission.execution.risk import *
from short_alpha_admission.plugins.registry import *
