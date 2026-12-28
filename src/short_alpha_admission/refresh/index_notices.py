"""Record verified quiet days from the CSI issuer's dated public notice index.

The list is not a constituent file. A rebalance notice requires the normal
dated event import and its own publication evidence before orders are allowed.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ

from short_alpha_admission.infrastructure.files import atomic_write_text
from short_alpha_admission.refresh.receipts import append_receipt, receipt_file_lock, receipt_for

URL = "https://www.csindex.com.cn/csindex-home/announcement/queryAnnouncementByVo"
DATASET = "index_rebalance_announcements_pit"


def _fetch() -> bytes:
    if urlparse(URL).scheme not in {"http", "https"}:
        raise ValueError(f"Disallowed URL scheme: {URL}")
    query = {"lang": "cn", "classlist": [], "indexlist": [], "related_topics": [], "typelist": [],
             "page": {"desc": "", "key": "", "page": 1, "rows": 50}}
    request = Request(URL, data=json.dumps(query, allow_nan=False).encode(), headers={
        "Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (compatible; SAA-Paper/1.0)",
    })
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                return response.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("CSI notice request failed")


def _quiet_day(raw: bytes, day: str) -> bool:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("Invalid CSI notice JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("CSI notice payload must be a JSON object")
    rows = payload.get("data")
    total = payload.get("total")
    page_size = payload.get("pageSize")
    if (payload.get("success") is not True or str(payload.get("code")) != "200"
            or payload.get("currentPage") != 1 or not isinstance(rows, list) or not rows
            or not isinstance(total, int) or not isinstance(page_size, int)
            or len(rows) != min(total, page_size)):
        raise ValueError("Incomplete CSI notice page")
    dates = [date.fromisoformat(row["publishDate"]) for row in rows]
    if dates != sorted(dates, reverse=True) or dates[-1] >= date.fromisoformat(day):
        raise ValueError("CSI notice page does not cover the requested session")
    for row in rows:
        if not row.get("id") or not row.get("title") or not row.get("noticeType"):
            raise ValueError("Malformed CSI notice")
        if row["publishDate"] != day:
            continue
        title = row["title"]
        relevant = any(key in title for key in ("沪深300", "中证1000", "000300", "000852"))
        if (relevant or (row["theme"] == "指数调样" and "定期调整" in title)
                or ("样本" in title and "调整" in title and "等指数" in title)):
            return False
    return True


def check_index_notices(root: Path, day: str) -> str:
    """Never attest an event file using the absence of an announcement."""
    day = str(day).strip()
    try:
        parsed_day = date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError(f"Invalid trade_date for CSI notice check: {day!r}") from exc
    if parsed_day.isoformat() != day:
        raise ValueError(f"Invalid trade_date for CSI notice check: {day!r}")
    ledger = root / "source_publish_times.json"
    with receipt_file_lock(ledger):
        receipts = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {}
        if not isinstance(receipts, dict):
            raise ValueError("source_publish_times.json must be a JSON object")
        existing = receipt_for(receipts, DATASET, day)
    if existing and existing.get("status") == "PASS":
        return "RECEIPT_EXISTS"
    now = datetime.now(timezone.utc)
    local = now.astimezone(SHANGHAI_TZ)
    if day > local.date().isoformat() or (day == local.date().isoformat() and local.hour < 20):
        raise ValueError("CSI checks require a completed after-close session")
    raw = _fetch()
    digest = hashlib.sha256(raw).hexdigest()
    evidence = root / "orthogonal" / "notices" / day / f"{digest}.json"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(evidence, raw.decode("utf-8"))
    if not _quiet_day(raw, day):
        return "ANNOUNCEMENT_REQUIRES_IMPORT"
    receipt = {
        "trade_date": day, "published_at": now.isoformat(), "source_id": URL,
        "status": "PASS", "row_count": 0, "symbol_count": 0, "attempt_id": digest,
        "artifact_sha256": digest, "published_artifacts": [str(evidence.relative_to(root))],
    }
    with receipt_file_lock(ledger):
        receipts = json.loads(ledger.read_text(encoding="utf-8")) if ledger.exists() else {}
        if not isinstance(receipts, dict):
            raise ValueError("source_publish_times.json must be a JSON object")
        existing = receipt_for(receipts, DATASET, day)
        if existing and existing.get("status") == "PASS":
            return "RECEIPT_EXISTS"
        atomic_write_text(ledger, json.dumps(append_receipt(receipts, DATASET, receipt), ensure_ascii=False, allow_nan=False))
    return "CHECKED_NO_EVENTS"
