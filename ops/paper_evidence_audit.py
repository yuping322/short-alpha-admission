#!/usr/bin/env python3
from __future__ import annotations

"""Classify immutable paper sessions without rewriting their manifests."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from short_alpha_admission.artifacts import write_json
from short_alpha_admission.infrastructure.files import sha256_file
from short_alpha_admission.paper.evidence import session_evidence_class


def classify_book(book: Path, *, write_sidecars: bool = False) -> dict:
    counts: dict[str, int] = {}
    rows = []
    sessions = sorted((book / "sessions").glob("trade_date=*")) if (book / "sessions").exists() else []
    for session in sessions:
        value = session_evidence_class(session)
        counts[value] = counts.get(value, 0) + 1
        manifest = session / "manifest.json"
        if write_sidecars and manifest.is_file():
            write_json(session / "evidence_classification.json", {
                "schema_version": "paper_session_evidence/1.0",
                "trade_date": session.name.removeprefix("trade_date=")[:10],
                "evidence_class": value,
                "session_manifest_sha256": sha256_file(manifest),
                "classified_at": datetime.now(timezone.utc).isoformat(),
                "classification_basis": "manifest_created_at_vs_trade_date",
            })
        rows.append({"session": session.name, "evidence_class": value})
    return {"book": book.name, "session_count": len(sessions), "evidence_class_counts": counts, "sessions": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--book", type=Path)
    parser.add_argument("--book-root", type=Path)
    parser.add_argument("--prefix")
    parser.add_argument("--write-sidecars", action="store_true")
    args = parser.parse_args()
    if (args.book is None) == (args.book_root is None):
        parser.error("use exactly one of --book or --book-root")
    if args.book_root is not None and not args.prefix:
        parser.error("--book-root requires --prefix")
    books = [args.book.expanduser().resolve()] if args.book else sorted(
        path for path in args.book_root.expanduser().resolve().glob(f"{args.prefix}_*") if path.is_dir()
    )
    results = [classify_book(book, write_sidecars=args.write_sidecars) for book in books]
    totals: dict[str, int] = {}
    for result in results:
        for key, value in result["evidence_class_counts"].items():
            totals[key] = totals.get(key, 0) + int(value)
    print(json.dumps({
        "status": "PASS", "book_count": len(results), "evidence_class_counts": totals, "books": results,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
