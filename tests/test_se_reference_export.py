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
    raw = pd.DataFrame(
        dict(
            date=days,
            known_at=days.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=19),
        )
    )
    files = {}
    for name, df in dict(
        market=raw.assign(
            symbol="600000.SH",
            raw_close=10.0,
            raw_high=11.0,
            raw_low=9.0,
            open=20.0,
            close=20.0,
            vwap=20.0,
            amount=200.0,
            volume=20.0,
            adj_scale=2.0,
            industry="X",
            eligible=True,
            fixture=0.45,
        ),
        industry_l1_pit=raw.assign(
            trade_date=days, stock_code="sh.600000", industry_l1="X"
        ),
        admitted_factor_pit=raw.assign(
            trade_date=days,
            stock_code="sh.600000",
            eligible=True,
            adj_scale=2.0,
            factor_id="fixture",
            factor_value=0.45,
        ),
        benchmark=raw.assign(benchmark="CSI800", net_return=0.01),
        factors=raw.assign(**{k: days.day * 0.0001 for k in "abcde"}),
        net_ledger=raw.assign(
            net_return=0.02,
            strategy_id="s",
            strategy_version="v1",
            net_of_costs=True,
            status="COMPLETE",
        ),
        stock_daily=pd.DataFrame(
            dict(
                trade_date=days,
                known_at=raw.known_at,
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
                feeds=["stock_daily", "industry_l1_pit", "admitted_factor_pit"],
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
    # Even a new external pin cannot turn inconsistent source values into an SE match.
    for name, col, value in [
        ("industry_l1_pit", "industry_l1", "Y"),
        ("stock_daily", "amount_cny", 500.0),
        ("admitted_factor_pit", "factor_value", 0.5),
        ("admitted_factor_pit", "eligible", False),
        (
            "admitted_factor_pit",
            "known_at",
            raw.known_at.iloc[0] + pd.Timedelta(hours=3),
        ),
    ]:
        path = tmp_path / (name + ".parquet")
        original = path.read_bytes()
        different = pd.read_parquet(path)
        different.loc[0, col] = value
        different.to_parquet(path, index=False)
        approval.write_text(
            json.dumps(
                dict(
                    values, policy_sha256=sha(policy), files={**files, name: sha(path)}
                )
            )
        )
        with pytest.raises(ValueError, match="differs from SE|Late PIT"):
            build(tmp_path, sha(approval), tmp_path / "bad")
        path.write_bytes(original)
    approval.write_text(json.dumps(dict(values, policy_sha256=sha(policy))))
    (tmp_path / "stock_daily.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Changed source"):
        build(tmp_path, sha(approval), tmp_path / "bad")
