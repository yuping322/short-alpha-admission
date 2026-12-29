"""Independent paper review. Fixtures use local synthetic bars, never a live ledger."""

from __future__ import annotations

import hashlib
import json

import pandas as pd
import pytest

from short_alpha_admission_extensions.research.paper_review.evidence import (
    REPAIR,
    TREND,
    Session,
    phase,
    read_book,
    FILES,
    local,
)
from short_alpha_admission_extensions.research.paper_review.replay import (
    Case,
    CHANGES,
    replay,
    arrivals,
    restrict,
    contract,
)
from short_alpha_admission_extensions.research.paper_review.reports import (
    batches,
    metrics,
    inspect_book,
)
from short_alpha_admission_extensions.research.paper_review.__main__ import main
from short_alpha_admission_extensions.strategies.review_calendar import (
    ReviewCalendar,
    strict_members,
)

CODE = "sz.002221"


def fixture():
    days = pd.bdate_range("2026-12-18", periods=7)
    cfg = dict(
        primary_scenario="v1",
        scenarios=[dict(scenario_id="v1", entry_model="next_vwap", min_amount_cny=1e6)],
        block_st=True,
        block_suspended=True,
        block_limit_locked=True,
        block_b_share=True,
        block_star_board=False,
        portfolio_risk=dict(max_single_name_weight=0.8),
        allocations=[dict(strategy_id=k, allocation=0.4) for k in [REPAIR, TREND]],
    )
    book = []
    frames = []
    for i, day in enumerate(days):
        meta = dict(
            trade_date=str(day.date()),
            status="COMPLETE",
            account_execution="netted_shares_v1",
            run_id="test",
            created_at=f"{day.date()}T21:00:00+08:00",
            resolved_config=cfg,
            execution_contract=dict(
                total_capital_base_cny=100000.0,
                slippage_mode="fixed",
                fixed_one_way_slippage_bps=5,
            ),
        )
        plan = pd.DataFrame()
        if i in (0, 3):
            plan = pd.DataFrame(
                [
                    dict(
                        strategy_id=sid,
                        stock_code=code,
                        strategy_version="v1",
                        feasible_portfolio_weight=0.1,
                        industry="demo",
                        hold_days=5,
                        capital_base_cny=40000.0,
                        signal_date=day,
                        planned_entry_date=days[i + 1],
                        tranche_id=f"{sid}-{i}",
                        strategy_allocation=0.4,
                        known_at=f"{day.date()}T18:00:00+08:00",
                        decision_at=f"{day.date()}T19:00:00+08:00",
                    )
                    for sid, code in [(REPAIR, CODE), (TREND, "sh.600000")]
                    if i == 0 or sid == REPAIR
                ]
            )
        nav = pd.DataFrame(
            [
                dict(
                    trade_date=day,
                    opening_equity_cny=100000.0,
                    equity_cny=100000.0,
                    cash_cny=100000.0,
                    fees_cny=0.0,
                    net_return=0.0,
                    buy_notional_cny=0.0,
                    sell_notional_cny=0.0,
                )
            ]
        )
        book.append(
            Session(
                meta,
                str(i),
                plan,
                pd.DataFrame(),
                pd.DataFrame(),
                pd.DataFrame(),
                nav,
                pd.DataFrame(),
                local(meta["created_at"]),
            )
        )
        for code in [CODE, "sh.600000"]:
            price = [10.0, 10.0, 9.0, 8.1, 8.3, 8.6, 8.8][i] if code == CODE else 10.0
            frames.append(
                dict(
                    stock_code=code,
                    trade_date=day,
                    open=price,
                    close=price,
                    vwap=price,
                    adj_factor=1.0,
                    volume=1e7,
                    amount_cny=1e8,
                    up_limit=12.0,
                    down_limit=price if code == CODE and i in (2, 3) else price * 0.9,
                    is_st_static=False,
                )
            )
    return book, pd.DataFrame(frames), days


def write_book(path, ss):
    for s in ss:
        d = path / "sessions" / ("trade_date=" + s.meta["trade_date"])
        d.mkdir(parents=True)
        hashes = {}
        for name, frame in zip(
            FILES,
            [s.orders, s.net, s.fills, s.holdings, s.nav, s.attribution],
            strict=True,
        ):
            f = d / (name + ".parquet")
            frame.to_parquet(f, index=False)
            hashes[f.name] = hashlib.sha256(f.read_bytes()).hexdigest()
        (d / "manifest.json").write_text(json.dumps(dict(**s.meta, artifacts=hashes)))


def test_read_only_witness_and_immutable_plan(tmp_path):
    ss, _, _ = fixture()
    p = tmp_path / "book"
    write_book(p, ss)
    session = read_book(p)[0]
    proof = dict(
        **session.identity(), visible_at="2026-12-21T09:29:59+08:00", source="fixture"
    )
    late = dict(proof, visible_at="2026-12-21T09:30:00+08:00")
    assert read_book(p, [late, proof])[0].evidence()["verified_phase"] == "before_open"
    assert read_book(p, [dict(proof, plan_sha256="old")])[0].ready is None
    with pytest.raises(ValueError, match="invalid receipt"):
        read_book(p, [dict(proof, visible_at="2025-01-01T00:00Z")])
    with pytest.raises(ValueError, match="timezone"):
        local("2026-12-21 09:00")
    with pytest.raises(ValueError, match="inside"):
        main(["--book", str(p), "--output", str(p / "review")])
    target = tmp_path / "output"
    main(["--book", str(p), "--output", str(target)])
    assert json.loads((target / "summary.json").read_text())["sessions"] == 7
    with pytest.raises(FileExistsError):
        main(["--book", str(p), "--output", str(target)])
    next(p.rglob("planned_orders.parquet")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest mismatch"):
        read_book(p)


def test_timing_delays_and_supersession():
    ss, _, days = fixture()
    s = ss[0]
    s.visible = local("2026-12-21T09:30:00+08:00")
    assert phase(s.ready, days[1]) == "intraday"
    assert phase("2026-12-21T07:00:00Z", days[1]) == "after_close"
    assert 1 in arrivals(ss, Case("created"))
    assert 1 not in arrivals(ss, Case("skip"))
    assert 2 in arrivals(ss, Case("verified"))
    ss[1].orders = s.orders.assign(signal_date=days[1], planned_entry_date=days[2])
    assert set(arrivals(ss, Case("verified"))[2].source_signal_day) == {days[1]}
    s.visible = None
    assert 1 not in arrivals(ss, Case("verified"))
    s.visible = s.created
    s.orders = s.orders.drop(columns="known_at")
    assert s.ready is None


def test_independent_paths_and_exits():
    ss, bars, days = fixture()
    base = replay(ss, bars, days, Case("verified"))
    assert base == replay(ss, bars, days, Case("verified"))
    assert (
        len(
            [
                t
                for t in base["trades"]
                if t["action"] == "BUY" and t["stock_code"] == CODE
            ]
        )
        == 2
    )
    for change in CHANGES:
        result = replay(ss, bars, days, Case("verified", change))
        if change in ("locked", "loss"):
            assert [x["stock_code"] for x in result["blocked"]] == [CODE]
            assert any(
                x["action"] == "SELL" and x["stock_code"] == CODE
                for x in result["trades"]
            )
        if change == "no_trend":
            assert all(x["stock_code"] == CODE for x in result["trades"])
            m = metrics(result["paths"] + base["paths"], pd.Series(0.01, index=days))
            assert any("increment_vs_index" in x for x in m)
        if change == "trend_lag":
            assert (
                min(
                    x["trade_date"] for x in result["trades"] if x["stock_code"] != CODE
                )
                == days[2]
            )
        if change == "double_cost":
            assert result["paths"][0]["fees_cny"] > base["paths"][0]["fees_cny"]
    with pytest.raises(ValueError, match="calendar"):
        replay(ss, bars, days.delete(2), Case("verified"))
    with pytest.raises(ValueError, match="marks"):
        replay(ss, bars[bars.trade_date != days[2]], days, Case("verified"))


def test_locked_sale_keeps_stock_and_cash():
    ss, bars, days = fixture()
    ss[3].orders = pd.DataFrame()
    locked = (bars.trade_date == days[5]) & (bars.stock_code == CODE)
    bars.loc[locked, "down_limit"] = bars.loc[locked, "close"]
    result = replay(ss, bars, days, Case("verified", "no_trend"))
    assert result["paths"][4]["cash_cny"] == result["paths"][3]["cash_cny"]
    assert result["paths"][4]["post_fill_total_weight"] > 0
    assert result["paths"][5]["post_fill_total_weight"] == 0


def test_liquidity_uses_only_history_and_leaves_other_sleeves():
    ss, bars, days = fixture()
    orders = ss[0].orders.copy()
    orders["stock_code"] = CODE
    orders["source_signal_day"] = days[0]
    bars.loc[bars.trade_date == days[0], "amount_cny"] = 1000
    kept, removed = restrict(
        orders,
        pd.DataFrame(),
        bars,
        days[0],
        contract(ss[0].meta)[0],
        "liquidity",
        {},
        {},
    )
    assert list(kept.strategy_id) == [TREND]
    assert removed[0]["strategy_id"] == REPAIR


def test_calendar_and_pool_stability():
    days = pd.bdate_range("2025-01-01", periods=300).delete(126)
    c = ReviewCalendar(days, days[10])
    short = pd.Series(days[-286:])
    long = pd.Series(days[-291:])
    assert set(short[c.mask(short, 20)]) == set(long[c.mask(long, 20)]) - {days[10]}
    assert c.status(days[30], 20)["next_due"] == days[50]
    assert c.status(days[31], 20)["last_due"] == days[30]
    assert not c.due(days[29], 20)
    ss, _, cal = fixture()
    assert inspect_book(ss, ReviewCalendar(cal, cal[0]))["evidence"]
    panel = pd.DataFrame({"trade_date": [days[30]] * 3, "stock_code": list("abc")})
    a = pd.DataFrame({"snapshot_date": [days[28], days[31]], "stock_code": ["a", "c"]})
    b = pd.DataFrame({"snapshot_date": [days[29]], "stock_code": ["b"]})
    assert set(strict_members(panel, [a, b], days[30:31]).stock_code) == {"a", "b"}
    with pytest.raises(ValueError, match="missing"):
        strict_members(panel, [a, b.iloc[:0]], days[30:31])
    with pytest.raises(ValueError, match="stale"):
        strict_members(panel, [a, b], days[-1:])


def test_deduplicate_completed_market_events():
    days = pd.bdate_range("2026-01-01", periods=60)

    def sample(i, book):
        return dict(
            strategy_id=TREND,
            signal_date=days[i],
            exit_date=days[i + 20],
            book=book,
            orders=1,
            names=CODE,
            complete=True,
            verified_phase="before_open",
        )

    result = batches(
        [sample(0, "one"), sample(0, "two"), sample(10, "one"), sample(21, "one")]
    )
    assert result[0]["books"] == 2 and result[0]["symbols"] == 1
    assert [x["verified_nonoverlap"] for x in result] == [True, False, True]
    early = dict(sample(0, "one"), exit_date=days[2], horizon_end=days[20])
    assert not batches([early, dict(sample(4, "two"), horizon_end=days[24])])[1][
        "verified_nonoverlap"
    ]


def test_cli_parallel_books_read_only_and_reproducible(tmp_path):
    ss, bars, days = fixture()
    book = tmp_path / "frozen"
    write_book(book, ss)
    observed = read_book(book)
    proofs = tmp_path / "receipts.jsonl"
    proofs.write_text(
        "".join(
            json.dumps(
                dict(**s.identity(), visible_at=s.meta["created_at"], source="fixture")
            )
            + "\n"
            for s in observed
        )
    )
    bars.to_csv(tmp_path / "market.csv", index=False)
    pd.DataFrame({"trade_date": days, "is_open": 1, "benchmark_return": 0.001}).to_csv(
        tmp_path / "exchange.csv", index=False
    )
    for name in ["first", "repeat"]:
        main(
            [
                "--book",
                str(book),
                "--output",
                str(tmp_path / name),
                "--calendar",
                str(tmp_path / "exchange.csv"),
                "--anchor",
                str(days[0].date()),
                "--benchmark",
                str(tmp_path / "exchange.csv"),
                "--prices",
                str(tmp_path / "market.csv"),
                "--receipts",
                str(proofs),
            ]
        )
    for f in (tmp_path / "first").iterdir():
        assert f.read_bytes() == (tmp_path / "repeat" / f.name).read_bytes()
    comparison = pd.read_csv(tmp_path / "first" / "comparison.csv")
    assert {
        "created_baseline",
        "verified_baseline",
        "verified_locked",
        "verified_loss",
        "verified_no_trend",
        "skip_baseline",
    } <= set(comparison.case)
    assert [s.digest for s in read_book(book)] == [s.digest for s in observed]


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("observation_only", "observation_only"),
        ("warmup_required", "warmup"),
        ("missing_input", "missing_data"),
        ("gate_blocked", "gate"),
        ("empty_pool", "empty_pool"),
        ("no_current_trade_date_signal", "unexplained"),
    ],
)
def test_diagnostic_does_not_invent_zero_causes(code, expected):
    from short_alpha_admission_extensions.research.paper_review.reports import (
        zero_reason,
    )

    status = {"zero_signal_reason_code": code}
    assert zero_reason(status, {"due": True}) == expected


@pytest.mark.parametrize("partial", [True, False])
def test_archive_checks_bytes_clock_and_incremental_import(
    tmp_path, monkeypatch, partial
):
    import io
    import zipfile
    from short_alpha_admission_extensions.research.paper_review import github

    ss, _, _ = fixture()
    if partial:
        ss[0].meta["run_id"] = "live_low_turnover_50w_v0139"
    book = tmp_path / "book"
    write_book(book, ss[:1])

    def archive(corrupt=False):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for path in book.rglob("*"):
                if not path.is_file() or (
                    partial and path.name == "planned_orders.parquet"
                ):
                    continue
                data = (
                    b"invalid"
                    if corrupt and path.name == "netted_orders.parquet"
                    else path.read_bytes()
                )
                z.writestr(str(path.relative_to(book)), data)
        return buf.getvalue()

    with pytest.raises(ValueError, match="plan content mismatch"):
        github.snapshot(archive(True))
    blob = archive()
    a = dict(
        id=7,
        workflow_run=dict(id=9),
        name="daily-paper-test",
        expired=False,
        digest="sha256:" + hashlib.sha256(blob).hexdigest(),
        created_at="2026-12-20T11:00:00Z",
        updated_at="2026-12-20T11:10:00Z",
    )

    def api(key):
        if key.startswith("artifacts?"):
            return json.dumps({"artifacts": [a]})
        if key == "artifacts/7/zip":
            return blob
        assert key == "runs/9"
        return json.dumps(
            dict(status="completed", id=9, updated_at="2026-12-21T01:30:00Z")
        )

    rows = github.verify(a, api)
    with pytest.raises(ValueError, match="archive digest"):
        github.verify(dict(a, digest="sha256:changed"), api)
    recovered = read_book(book, rows)[0].evidence()
    assert recovered["verified_phase"] == "intraday"
    assert recovered["scope"] == ("net_with_allocation_digest" if partial else "full")
    monkeypatch.setattr(github, "api", api)
    monkeypatch.setattr(github, "collect", lambda _: (rows, "verified"))
    github.main(["--output", str(tmp_path / "first"), "--since", "2026-12-01"])
    monkeypatch.setattr(github, "collect", lambda _: pytest.fail("already collected"))
    prev = tmp_path / "first" / "inventory.csv"
    github.main(
        [
            "--output",
            str(tmp_path / "second"),
            "--since",
            "2026-12-01",
            "--previous",
            str(prev),
        ]
    )
    assert github.previous(tmp_path / "second" / "inventory.csv")[1] == rows
    prev.with_name("receipts.jsonl").write_text("")
    with pytest.raises(ValueError, match="count"):
        github.previous(prev)


def test_daily_vendor_units_and_limits():
    from short_alpha_admission_extensions.research.paper_review.market import prepare

    frame = pd.DataFrame(
        dict(
            date=["2026-12-01"] * 2,
            code=["sh.600001", "sz.300123"],
            open=10,
            high=10.4,
            low=10,
            close=10.2,
            preclose=10.05,
            amount=1020,
            volume=100,
            tradestatus=1,
            isST=0,
            pctChg=1.49,
        )
    )
    result = prepare(frame)
    assert result.vwap.eq(10.2).all()
    assert list(result.up_limit) == [11.06, 12.06]
    assert list(result.down_limit) == [9.05, 8.04]
    with pytest.raises(ValueError, match="turnover units"):
        prepare(frame.assign(amount=10))
    with pytest.raises(ValueError, match="bounds"):
        prepare(frame.assign(high=12))
    with pytest.raises(ValueError, match="limit table"):
        prepare(frame.assign(date="2027-01-04"))
    with pytest.raises(ValueError, match="keys"):
        prepare(pd.concat([frame, frame]))


def test_return_column_and_reproduction_gate(tmp_path):
    ss, bars, days = fixture()
    bars = bars.drop(columns="adj_factor").assign(pct_change=1.0)
    results = replay(ss, bars, days, Case("verified", "no_trend"))
    assert results["blocked"][0]["five_session_mark_return"] == pytest.approx(
        1.01**4 - 1
    )
    ss[1].nav["fees_cny"] = 1
    ss[1].fills = pd.DataFrame(
        [
            dict(
                stock_code=CODE,
                action="BUY",
                filled_shares=0,
                signal_date=days[0],
                strategy_allocations="[]",
                internal_shares=0,
                filled_notional=0,
                fee_cny=1,
                execution_status="REJECTED",
                reject_reason="test",
            )
        ]
    )
    write_book(tmp_path / "book", ss)
    bars.to_csv(tmp_path / "bars.csv", index=False)
    pd.DataFrame(dict(trade_date=days)).to_csv(tmp_path / "calendar.csv", index=False)
    with pytest.raises(ValueError, match="do not reproduce"):
        main(
            [
                "--book",
                str(tmp_path / "book"),
                "--output",
                str(tmp_path / "review"),
                "--prices",
                str(tmp_path / "bars.csv"),
                "--calendar",
                str(tmp_path / "calendar.csv"),
                "--anchor",
                str(days[0].date()),
                "--require-match",
            ]
        )
    assert not (tmp_path / "review").exists()


def test_pending_repair_and_independent_events():
    from short_alpha_admission_extensions.research.paper_review.replay import (
        pending_repair,
        repair_events,
    )
    from short_alpha_admission_extensions.research.paper_review.reports import (
        repair_stats,
    )

    ss, bars, days = fixture()
    ss[3].holdings = pd.DataFrame(
        [
            dict(
                stock_code=CODE,
                exit_due=False,
                shares=100,
                entry_price=10,
                mark_price=8.1,
            )
        ]
    )
    risk = pending_repair(ss[:4], bars)[0]
    assert risk["locked"] and risk["loss"] and not risk["liquidity"]
    legs = [
        dict(
            strategy_id=REPAIR,
            book="book",
            case="locked",
            trade_date=day,
            stock_code=CODE,
        )
        for day in days[[0, 1, 5]]
    ]
    events = repair_events([], [], legs, bars, days, days[-1])
    assert len(events) == 2 and events[0]["blocked"] == 2
    assert events[0]["first_normal_day"] == days[1]
    stats = repair_stats(events)[0]
    assert stats["first_observations"] == 1 and stats["first_worst"] == pytest.approx(
        -0.17
    )
    assert stats["normal_observations"] == 1 and stats[
        "normal_tail_mean"
    ] == pytest.approx(-0.14)


def test_public_quote_request_is_explicit_and_unadjusted(tmp_path):
    from unittest.mock import Mock
    from short_alpha_admission_extensions.research.paper_review.fetch import download

    provider = Mock()
    result = Mock(error_code="0")
    result.get_data.return_value = pd.DataFrame({"rows": [1]})
    provider.login.return_value = provider.query_trade_dates.return_value = (
        provider.query_history_k_data_plus.return_value
    ) = result
    download(
        provider,
        [CODE, CODE],
        "2026-10-01",
        "2026-12-28",
        "2026-12-31",
        tmp_path / "quotes",
        "sh.000906",
    )
    assert provider.query_history_k_data_plus.call_count == 2
    assert provider.query_history_k_data_plus.call_args.kwargs["adjustflag"] == "3"
    provider.logout.assert_called_once()
    assert (tmp_path / "quotes" / (CODE + ".csv")).exists()


def test_strict_proof_and_rehearsal_boundary(tmp_path):
    ss, _, _ = fixture()
    write_book(tmp_path, ss)
    first = read_book(tmp_path)[0]
    proof = dict(
        **first.identity(),
        visible_at="2026-12-21T09:30:00+08:00",
        source="https://github.com/yuping322/short-alpha-admission/actions/runs/1/artifacts/2",
        scope="full",
        artifact_sha256="sha256:" + "1" * 64,
    )
    bad = [
        dict(proof, source="local_read", visible_at=first.created),
        dict(proof, artifact_sha256=""),
        dict(proof, scope="partial"),
    ]
    assert read_book(tmp_path, bad, artifact_only=True)[0].ready is None
    item = read_book(tmp_path, [*bad, proof], artifact_only=True)[0]
    assert item.visible == local(proof["visible_at"])
    item.meta.update(book_kind="REHEARSAL", evidence_class="rehearsal")
    assert item.timing_gate == "rehearsal"
    item.meta.update(
        book_kind="FORWARD",
        evidence_class="same_day_forward",
        created_at="2026-12-18T22:00:00+08:00",
    )
    assert item.timing_gate == "late"
    item.visible = local("2026-12-21T09:29:59+08:00")
    assert item.timing_gate == "timing_only"
    item.meta.update(created_at="2026-12-19T00:00:00+08:00")
    assert item.timing_gate == "catchup"


def test_card_coverage_and_unverifiable_lockbox():
    from short_alpha_admission_extensions.research.paper_review.trials import audit

    ids = pd.DataFrame({"策略ID": ["a", "b", "c"]})
    cards = pd.DataFrame(
        {
            "策略ID": ["a", "b"],
            "尝试数": [4, None],
            "入选数": [1, None],
            "研究": "2024-01-01 至 2024-12-31",
            "验证": ["2025-01-01 至 2025-12-31", "2024-12-31 至 2025-12-31"],
            "锁箱": "2026-01-01 至 2026-12-31",
        }
    )
    result = audit(ids, cards, pd.Timestamp("2026-12-28").date())
    assert result.windows.tolist() == ["pending", "overlap_or_reversed", "no_card"]
    assert result.counts_valid.tolist() == [True, False, False]
    assert not result.lockbox_access_verified.any()
