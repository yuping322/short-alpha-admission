import json

import pytest

from short_alpha_admission.refresh import index_notices as notices
from short_alpha_admission.refresh.receipts import receipt_for


def _page(title="新指数发布"):
    items = [
        {"id": 11, "publishDate": "2025-11-28", "theme": "公告", "title": title, "noticeType": "announcement"},
        {"id": 10, "publishDate": "2025-11-27", "theme": "公告", "title": "其他", "noticeType": "news"},
    ]
    return json.dumps({"code": "200", "success": True, "currentPage": 1, "pageSize": 50,
                       "total": 2, "data": items}).encode()


def test_only_confirmed_quiet_day_has_receipt(tmp_path, monkeypatch):
    day = "2025-11-28"
    monkeypatch.setattr(notices, "_fetch", lambda: _page("关于沪深300等指数定期调整结果的公告"))
    assert notices.check_index_notices(tmp_path, day) == "ANNOUNCEMENT_REQUIRES_IMPORT"
    path = tmp_path / "source_publish_times.json"
    assert not path.exists()
    monkeypatch.setattr(notices, "_fetch", _page)
    assert notices.check_index_notices(tmp_path, day) == "CHECKED_NO_EVENTS"
    assert notices.check_index_notices(tmp_path, day) == "RECEIPT_EXISTS"
    ledger = json.loads(path.read_text())
    receipt = receipt_for(ledger, notices.DATASET, day)
    assert receipt["row_count"] == 0
    assert (tmp_path / receipt["published_artifacts"][0]).read_bytes() == _page()
    assert receipt_for(ledger, notices.DATASET, "2025-11-27") is None


def test_partial_or_out_of_range_pages_are_not_evidence():
    with pytest.raises(ValueError):
        notices._quiet_day(_page(), "2025-11-27")
    with pytest.raises(ValueError):
        notices._quiet_day(_page().replace(b'"total": 2', b'"total": 3'), "2025-11-28")
