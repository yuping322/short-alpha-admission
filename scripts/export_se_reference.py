"""Package approved same-window engine returns, PIT factors and an index for SE."""

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import atomic_write_parquet, atomic_write_text
from short_alpha_admission.reporting.reference_bundle_export import (
    export_live_reference_bundle,
)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def export(output, *, live, factors, benchmark, market, feeds, version, snapshot):
    frames = [pd.read_parquet(p) for p in (live, factors, benchmark)]
    engines, five, index = frames
    if not version.strip() or not snapshot.strip() or snapshot == "latest":
        raise ValueError("pin bundle version and validation snapshot")
    if not feeds or any(not s.strip() for s in feeds) or len(feeds) != len(set(feeds)):
        raise ValueError("explicit production feeds required")
    if len(five.columns) != 6 or len(engines.columns) < 2:
        raise ValueError("need date, engine returns and five PIT series")
    if (
        set(index.columns) != {"date", "benchmark", "net_return"}
        or not index.benchmark.eq("CSI800").fillna(False).all()
    ):
        raise ValueError("expected CSI800 net_return series")
    market_sha = sha(market)
    days = (
        pd.DatetimeIndex(pd.read_parquet(market, columns=["date"]).date)
        .unique()
        .sort_values()
    )
    if (
        days.empty
        or days.hasnans
        or not days.equals(days.normalize())
        or days.tz is not None
        or sha(market) != market_sha
    ):
        raise ValueError("invalid market sessions")
    for frame in frames:
        if not pd.DatetimeIndex(frame.date).equals(days):
            raise ValueError("misaligned validation sessions")
        data = frame.drop(columns=["date", "benchmark"] if frame is index else ["date"])
        if (
            not all(t.kind in "iuf" for t in data.dtypes)
            or not np.isfinite(data.to_numpy(dtype=float)).all()
        ):
            raise ValueError("incomplete returns")
        if frame is not five and (data < -1).any().any():
            raise ValueError("invalid return")
    output.mkdir(parents=True, exist_ok=False)
    export_live_reference_bundle(
        output,
        live_engine_returns=engines,
        pit_factors_5f=five,
        bundle_version=version,
        production_feeds=feeds,
    )
    atomic_write_parquet(index, output / "benchmark.parquet")
    receipt = {
        "schema": "se-validation/v1",
        "version": version,
        "snapshot_id": snapshot,
        "market_sha256": market_sha,
        "start": str(days[0].date()),
        "through": str(days[-1].date()),
        "benchmark": "CSI800",
        "files": {p.name: sha(p) for p in sorted(output.iterdir())},
    }
    path = output / "validation.json"
    atomic_write_text(
        path, json.dumps(receipt, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8"
    )
    return sha(path)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("live", "factors", "benchmark", "market", "output"):
        p.add_argument("--" + field, type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--feed", dest="feeds", action="append", required=True)
    print(export(**vars(p.parse_args())))
