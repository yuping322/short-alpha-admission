from pathlib import Path

import pandas as pd

from short_alpha_admission_extensions.strategies.rfscore7_pb10 import salience_str

ROOT = Path(__file__).resolve().parents[1]


def _parquet(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(data).to_parquet(path, index=False)






def test_salience_is_invariant_to_appended_returns():
    returns = pd.DataFrame({"a": [0., .05, .01, -.02, .03], "b": [.01, -.01, .02, .01, -.02]})
    scored = salience_str(returns, window=3)
    assert scored.iloc[2, 0] > 0
    pd.testing.assert_frame_equal(scored.iloc[:4], salience_str(returns.iloc[:4], window=3))
