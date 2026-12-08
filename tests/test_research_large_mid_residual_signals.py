import importlib
from pathlib import Path

import numpy as np
import pandas as pd
import pytest


def test_residual_reversal_observes_the_recent_shock_without_refitting_trend(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    mod = importlib.import_module("research_large_mid_residual_signals")
    rng = np.random.default_rng(4390)
    dates = pd.bdate_range("2023-01-01", periods=252)
    factors = pd.DataFrame(rng.normal(0, .01, size=(252, 3)), index=dates)
    returns = 0.0004 + factors.to_numpy() @ np.array([.7, .2, .1])
    returns += rng.normal(0, .001, size=252)
    prices = pd.DataFrame({"600001.SH": returns}, index=dates)
    baseline = mod.residual_scores(factors, prices).iloc[0]
    prices.iloc[-21:] -= .012
    shocked = mod.residual_scores(factors, prices).iloc[0]
    assert shocked.residual_momentum == pytest.approx(baseline.residual_momentum)
    assert shocked.residual_reversal > baseline.residual_reversal + 5
