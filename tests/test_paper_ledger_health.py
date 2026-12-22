from datetime import date

import pytest

from scripts.check_paper_ledgers import check_asset, check_pins, ledger_inventory, previous_session, runtime_pins


def test_ledger_coverage_and_uniqueness():
    inventory = list(ledger_inventory())
    assert {row[2] for row in inventory} >= {
        "paper-state-v0138", "paper-state-v0139", "paper-state-v0140", "paper-state-v0141-b",
        "paper-state-v0142", "paper-state-v0143", "paper-state-atk-v0100",
        "paper-state-atk-v0201", "paper-state-spear-v0100", "paper-state-spear-v0200",
    }
    for column in zip(*inventory):
        assert len(set(column)) == len(inventory)


def test_previous_open_requires_unbroken_calendar():
    dates = [
        {"cal_date": "20261218", "is_open": 1}, {"cal_date": "20261219", "is_open": 0},
        {"cal_date": "20261220", "is_open": 0},
    ]
    assert previous_session(dates, date(2026, 12, 21)) == date(2026, 12, 18)
    with pytest.raises(ValueError):
        previous_session(dates[::2], date(2026, 12, 21))
    with pytest.raises(ValueError):
        previous_session(dates + [{"cal_date": "20261218", "is_open": 0}], date(2026, 12, 21))


def test_backup_check_rejects_missing_corrupt_and_stale_metadata():
    item = {"name": "paper.tar.gz", "state": "uploaded", "digest": "sha256:" + "a" * 64,
            "size": 1234, "label": "2026-12-18"}
    args = ("paper.tar.gz", date(2026, 12, 18), date(2026, 12, 20))
    assert check_asset({"draft": False, "assets": [item]}, *args) == "2026-12-18"
    for change in ({"digest": None}, {"label": "2026-12-17"}, {"label": "2026-12-21"},
                   {"name": "other"}, {"size": 0}, {"state": "pending"}):
        with pytest.raises(ValueError):
            check_asset({"draft": False, "assets": [item | change]}, *args)

def test_runtime_refs_cover_ledgers_and_detect_missing_moved_or_reused_tags():
    assert {f for f, _, _ in runtime_pins()} >= {r[0] for r in ledger_inventory()}
    a, b = "a" * 40, "b" * 40
    pins = [("a", "paper-a", a), ("b", "paper-b", b)]
    refs = f"{a} refs/tags/paper-a\n{a} refs/tags/paper-b\n{b} refs/tags/paper-b^{{}}\n"
    assert not check_pins(pins, refs)
    assert "missing" in check_pins(pins, "")[0]
    assert "expected" in check_pins(pins, refs.replace(b, a))[0]
    assert "duplicate" in check_pins(pins + pins, refs)[0]
    assert check_pins([], refs)
