"""Stable market-data namespace under the data package.

Concrete providers remain extension-owned; this namespace exposes the core
contracts and provider factory without duplicating implementations.
"""
# ruff: noqa: F401,F403
from short_alpha_admission.market_data import *
