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


def test_verified_sources(tmp_path):
    from scripts.build_verified_reference import build

    days = pd.bdate_range("2026-01-02", periods=100)
    raw = pd.DataFrame(dict(date=days, known_at=days.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=19)))
    files = {}
    for name, df in dict(
        market=pd.DataFrame(dict(date=days, symbol="600000.SH")),
        benchmark=raw.assign(benchmark="CSI800", net_return=0.01),
        factors=raw.assign(**{k: days.day * 0.0001 for k in "abcde"}),
        net_ledger=raw.assign(
            net_return=0.02, strategy_id="s", strategy_version="v1", net_of_costs=True, status="COMPLETE"
        ),
        stock_daily=pd.DataFrame(
            dict(
                trade_date=days,
                stock_code="sh.600000",
                open=10.0,
                high=11.0,
                low=9.0,
                close=10.0,
                volume_shares=20.0,
                amount_cny=200.0,
                vwap=10.0,
            )
        ),
    ).items():
        path = tmp_path / (name + ".parquet")
        df.to_parquet(path, index=False)
        files[name] = sha(path)
    approval = tmp_path / "approval.json"
    approval.write_text(
        json.dumps(
            dict(
                schema="se-source-approval/v1",
                approved=True,
                reviewer="test",
                benchmark="CSI800",
                benchmark_basis="price",
                engines={"s": "v1"},
                feeds=["stock_daily"],
                factors=list("abcde"),
                source_version="v1",
                snapshot_id="test",
                version="v1",
                files=files,
                approved_at="2025-12-30T00:00:00Z",
                start=str(days[0].date()),
                through=str(days[-1].date()),
            )
        )
    )
    values = dict(json.loads(approval.read_bytes()), factor_id="fixture")
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                k: values[k]
                for k in (
                    "approved_at",
                    "start",
                    "through",
                    "engines",
                    "factors",
                    "benchmark",
                    "benchmark_basis",
                    "source_version",
                    "feeds",
                    "version",
                    "factor_id",
                )
            }
        )
    )
    approval.write_text(json.dumps(dict(values, policy_sha256=sha(policy))))
    result = build(tmp_path, sha(approval), tmp_path / "out")
    assert sha(tmp_path / "out/validation.json") == result
    (tmp_path / "stock_daily.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed source"):
        build(tmp_path, sha(approval), tmp_path / "bad")
