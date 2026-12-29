"""Review exported strategy cards without inferring missing trials or lockbox access."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from short_alpha_admission.infrastructure.files import atomic_write_csv


def dates(value):
    if pd.isna(value):
        return None
    start, end = str(value).split(" 至 ")
    return date.fromisoformat(start), date.fromisoformat(end)


def audit(roster, cards, through):
    for frame in (roster, cards):
        if frame.策略ID.isna().any() or not frame.策略ID.is_unique:
            raise ValueError("missing or duplicate strategy")
    if not set(cards.策略ID) <= set(roster.策略ID):
        raise ValueError("unknown strategy")
    joined = roster[["策略ID"]].merge(
        cards[["策略ID", "尝试数", "入选数", "研究", "验证", "锁箱"]],
        how="left",
        on="策略ID",
        indicator=True,
    )

    def inspect(row):
        if row["_merge"] == "left_only":
            return "no_card"
        try:
            spans = [dates(row[k]) for k in ("研究", "验证", "锁箱")]
        except ValueError:
            return "bad_date"
        if None in spans:
            return "incomplete"
        a, b, c = spans
        if not a[0] <= a[1] < b[0] <= b[1] < c[0] <= c[1]:
            return "overlap_or_reversed"
        return "pending" if c[1] > through else "ordered"

    joined["windows"] = joined.apply(inspect, axis=1)
    n = pd.to_numeric(joined.尝试数, errors="coerce")
    k = pd.to_numeric(joined.入选数, errors="coerce")
    joined["counts_valid"] = (n % 1 == 0) & (k % 1 == 0) & n.gt(0) & k.ge(0) & k.le(n)
    joined["lockbox_access_verified"] = False
    return joined.drop(columns="_merge")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("roster", "cards", "output"):
        p.add_argument("--" + field, type=Path, required=True)
    p.add_argument("--through", type=date.fromisoformat, required=True)
    args = p.parse_args()
    result = audit(pd.read_csv(args.roster), pd.read_csv(args.cards), args.through)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as staging:
        path = Path(staging) / "review.csv"
        atomic_write_csv(result, path, encoding="utf-8-sig")
        # Publish only complete bytes, without overwriting a concurrent review.
        args.output.hardlink_to(path)
