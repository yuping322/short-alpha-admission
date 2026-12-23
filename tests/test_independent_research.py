from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]


def _write(data, name, payload):
    file = data / name
    file.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(payload).to_parquet(file, index=False)


