#!/usr/bin/env python3
"""Resolve the immutable history start for a paper book."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def resolve_history_start(book: Path, default: str) -> str:
    config_path = book / "book_config.json"
    if not config_path.exists():
        return default
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read paper book config: {config_path}: {exc}") from exc
    history_start = str(payload.get("history_start") or "").strip()[:10]
    if not history_start:
        raise RuntimeError(f"paper book does not freeze history_start: {config_path}")
    return history_start


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--book", type=Path, required=True)
    parser.add_argument("--default", required=True)
    args = parser.parse_args()
    print(resolve_history_start(args.book, args.default))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
