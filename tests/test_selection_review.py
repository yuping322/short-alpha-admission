import numpy as np
import pandas as pd
import pytest

from short_alpha_admission_extensions.research.paper_review.selection_review import (
    holm,
    paired_blocks,
    purged_folds,
)


def test_holm_requires_all_registered_trials():
    raw = pd.Series({"a": 0.04, "b": 0.01, "c": 0.012})
    np.testing.assert_allclose(holm(raw, registered=set("abc")), [0.04, 0.03, 0.03])
    with pytest.raises(ValueError, match="incomplete"):
        holm(raw, registered=set("abcd"))


def test_bootstrap_keeps_paired_dates_and_does_not_test_seen_history():
    daily = pd.DataFrame(
        {"a": np.sin(np.arange(61))}, index=pd.bdate_range("2023-12-01", periods=61)
    )
    daily["b"] = -daily.a
    args = dict(block=6, draws=400, seed=20261229)
    diag = paired_blocks(daily, **args)
    assert "holm" not in diag
    assert diag.loc["a", "marginal_low"] == pytest.approx(
        -diag.loc["b", "marginal_high"]
    )
    pd.testing.assert_frame_equal(diag, paired_blocks(daily, **args))
    with pytest.raises(ValueError, match="thresholds"):
        paired_blocks(daily, **args, thresholds=pd.Series({"a": 0}))
    test = paired_blocks(daily, **args, thresholds=pd.Series({"a": 0, "b": 0.0001}))
    assert (test.holm >= test.p_one_sided).all()
    daily.iloc[1, 1] = np.nan
    with pytest.raises(ValueError, match="aligned"):
        paired_blocks(daily, **args)


def test_training_removes_delayed_and_unknown_exits_and_applies_embargo():
    days = pd.bdate_range("2024-01-01", "2024-05-01")
    labels = pd.DataFrame(
        {
            "signal_date": ["2024-01-03"] * 5 + ["2024-02-01"],
            "label_known": [
                "2024-01-04",
                "2024-02-01",
                "2024-01-04",
                "2024-01-04",
                "2024-01-04",
                "2024-02-05",
            ],
            "actual_exit": [
                "2024-01-08",
                "2024-01-08",
                "2024-02-05",
                None,
                "2024-01-31",
                "2024-02-15",
            ],
        }
    )
    assert not list(purged_folds(days, labels, embargo_sessions=1))
    one, two = purged_folds(
        days, labels, embargo_sessions=1, train=1, validation=1, test=1
    )
    assert list(one[0]) == [0]
    assert list(one[1]) == [5]
    assert one[2].max() < two[2].min()
    assert list(two[0]) == [5] and two[1].empty
