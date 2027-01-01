"""Prepare a pinned SE bundle from approved net ledger rows and observed daily sources."""

import argparse
import hashlib
import io
import json
from pathlib import Path

import pandas as pd

from scripts.export_se_reference import export, sha
from short_alpha_admission.infrastructure.files import atomic_write_text
from short_alpha_admission.market_data.contracts import contract_for, validate_contract


def read_pinned(path, digest):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"Changed source: {path.name}")
    return raw


def build(folder, approval_pin, output):
    from tempfile import TemporaryDirectory

    approval = json.loads(read_pinned(folder / "approval.json", approval_pin))
    if (
        approval["schema"] != "se-source-approval/v1"
        or approval["approved"] is not True
        or approval["benchmark"] != "CSI800"
        or not approval["benchmark_basis"]
        or not approval["reviewer"]
        or not approval["engines"]
        or not approval["feeds"]
        or len(set(approval["factors"])) != 5
        or not approval["source_version"]
    ):
        raise ValueError("Incomplete source authority")
    # The policy predates the holdout. File hashes are approved only after collection.
    policy = json.loads(read_pinned(folder / "policy.json", approval["policy_sha256"]))
    if policy != {
        k: approval[k]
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
    }:
        raise ValueError("Reference policy changed")
    paths = approval["files"]

    def read(name):
        return pd.read_parquet(
            io.BytesIO(read_pinned(folder / (name + ".parquet"), paths[name]))
        )

    days = pd.DatetimeIndex(read("market").date).unique().sort_values()
    approved = pd.Timestamp(approval["approved_at"])
    if (
        approved.tzinfo is None
        or days.empty
        or len(days) < 100
        or str(days[0].date()) != approval["start"]
        or str(days[-1].date()) != approval["through"]
        or approved.tz_convert("Asia/Shanghai").date() >= days[0].date()
    ):
        raise ValueError("Reference policy must precede the independent window")

    def observed(name):
        frame = read(name)
        frame["date"] = pd.to_datetime(frame.date)
        stamps = pd.to_datetime(frame.pop("known_at"))
        if (
            stamps.dt.tz is None
            or stamps.isna().any()
            or (
                stamps.dt.tz_convert("Asia/Shanghai")
                > frame.date.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=20)
            ).any()
        ):
            raise ValueError("Late or unverified source: " + name)
        return frame

    live = observed("net_ledger")
    if (
        not live.status.eq("COMPLETE").fillna(False).all()
        or not live.net_of_costs.eq(True).fillna(False).all()
        or live.strategy_version.isna().any()
        or not live.strategy_id.map(approval["engines"])
        .eq(live.strategy_version)
        .fillna(False)
        .all()
    ):
        raise ValueError("Invalid engine version, status or costs")
    engines = live.pivot(index="date", columns="strategy_id", values="net_return")
    if set(engines) != set(approval["engines"]) or engines.isna().any().any():
        raise ValueError("Missing engine observation")
    factors = observed("factors")
    if set(factors) != {"date", *approval["factors"]}:
        raise ValueError("Unexpected PIT series")
    index = observed("benchmark")
    from short_alpha_admission_extensions.admitted_panel import EvaluationPanel

    provider = EvaluationPanel(
        folder / "market.parquet", pin=paths["market"], factor_id=approval["factor_id"]
    )
    provider.use_verified_feeds(folder, approval_pin)
    market = read("market")
    for feed in approval["feeds"]:
        contract = contract_for(feed)
        data = read(feed)
        validate_contract(data, contract, feed)
        if set(pd.to_datetime(data.trade_date)) != set(days):
            raise ValueError("Wrong production feed calendar")
        if feed in ("stock_daily", "industry_l1_pit", "admitted_factor_pit"):
            from short_alpha_admission.data import normalize_stock_code

            keys = pd.MultiIndex.from_arrays(
                [
                    pd.to_datetime(data.trade_date),
                    data.stock_code.map(normalize_stock_code),
                ]
            )
            expected = pd.MultiIndex.from_arrays(
                [pd.to_datetime(market.date), market.symbol.map(normalize_stock_code)]
            )
            if not keys.is_unique or not keys.sort_values().equals(
                expected.sort_values()
            ):
                raise ValueError("Incomplete production stock coverage")
            if (
                feed == "admitted_factor_pit"
                and not data.factor_id.eq(approval["factor_id"]).fillna(False).all()
            ):
                raise ValueError("Unapproved factor feed")
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        for name, data in (
            ("live", engines.reset_index()),
            ("factors", factors),
            ("benchmark", index),
        ):
            data.to_parquet(work / (name + ".parquet"), index=False)
        (work / "market.parquet").write_bytes(
            read_pinned(folder / "market.parquet", paths["market"])
        )
        export(
            output,
            live=work / "live.parquet",
            factors=work / "factors.parquet",
            benchmark=work / "benchmark.parquet",
            market=work / "market.parquet",
            feeds=approval["feeds"],
            version=approval["version"],
            snapshot=approval["snapshot_id"],
        )
    path = output / "validation.json"
    record = json.loads(path.read_bytes())
    record["source_approval_sha256"] = approval_pin
    record["sources"] = approval
    atomic_write_text(
        path,
        json.dumps(record, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return sha(path)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--approval-pin", required=True)
    p.add_argument("--output", type=Path, required=True)
    print(build(**vars(p.parse_args())))
