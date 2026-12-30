import json
import pandas as pd
import pytest

from scripts.export_se_reference import export, sha


def test_export_validation(tmp_path):
    base = pd.DataFrame({"date": pd.bdate_range("2025-01-01", periods=32)})
    paths = {}
    for name, df in {
        "live": base.assign(engine=0.0),
        "factors": base.assign(**{c: 0.1 for c in "abcde"}),
        "market": base,
        "benchmark": base.assign(benchmark="CSI800", net_return=0.01),
    }.items():
        paths[name] = tmp_path / (name + ".parquet")
        df.to_parquet(paths[name])
    out = tmp_path / "bundle"
    args = dict(**paths, version="r1", snapshot="s1", feeds=["stock_daily"])
    pin = export(out, **args)
    assert pin == sha(out / "validation.json")
    obj = json.loads((out / "validation.json").read_bytes())
    assert obj["market_sha256"] == sha(paths["market"])
    assert len(obj["files"]) == 5
    assert all(sha(out / k) == v for k, v in obj["files"].items())
    with pytest.raises(FileExistsError):
        export(out, **args)
    base.iloc[:-1].assign(engine=0.0).to_parquet(paths["live"])
    with pytest.raises(ValueError, match="misaligned"):
        export(tmp_path / "bad", **args)
