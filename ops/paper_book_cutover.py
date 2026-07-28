#!/usr/bin/env python3
from __future__ import annotations

"""Close predecessor paper books explicitly at a runtime cutover."""

import argparse
import json
from pathlib import Path

from short_alpha_admission.paper_book import close_book_at_cutover


def close_prefix(
    root: Path,
    previous_prefix: str,
    successor_prefix: str,
    cutover_trade_date: str,
) -> list[dict]:
    results = []
    for previous in sorted(root.glob(f"{previous_prefix}_*")):
        if not previous.is_dir() or not (previous / "book_config.json").is_file():
            continue
        suffix = previous.name.removeprefix(previous_prefix + "_")
        successor = root / f"{successor_prefix}_{suffix}"
        if not (successor / "book_config.json").is_file():
            raise FileNotFoundError(f"successor paper book is missing: {successor}")
        results.append(close_book_at_cutover(
            previous,
            successor_book=successor.name,
            cutover_trade_date=cutover_trade_date,
        ))
    if not results:
        raise FileNotFoundError(f"no predecessor books match {previous_prefix}_* under {root}")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", type=Path)
    parser.add_argument("--successor-book")
    parser.add_argument("--book-root", type=Path)
    parser.add_argument("--previous-prefix")
    parser.add_argument("--successor-prefix")
    parser.add_argument("--cutover-trade-date", required=True)
    args = parser.parse_args()
    single = args.book is not None or args.successor_book is not None
    batch = args.book_root is not None or args.previous_prefix is not None or args.successor_prefix is not None
    if single == batch:
        parser.error("use either --book/--successor-book or the three prefix arguments")
    if single:
        if args.book is None or not args.successor_book:
            parser.error("--book and --successor-book are both required")
        results = [close_book_at_cutover(
            args.book,
            successor_book=args.successor_book,
            cutover_trade_date=args.cutover_trade_date,
        )]
    else:
        if args.book_root is None or not args.previous_prefix or not args.successor_prefix:
            parser.error("--book-root, --previous-prefix, and --successor-prefix are required")
        results = close_prefix(
            args.book_root.expanduser().resolve(),
            args.previous_prefix,
            args.successor_prefix,
            args.cutover_trade_date,
        )
    print(json.dumps({
        "status": "PASS",
        "closed_book_count": len(results),
        "cancelled_order_count": sum(int(item.get("cancelled_order_count", 0)) for item in results),
        "books": [item.get("book") for item in results],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
