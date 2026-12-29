from datetime import time
from pathlib import Path
import json
import numpy as np
import pandas as pd
import pytest

from test_paper_review import fixture as make_sessions
from short_alpha_admission_extensions.research.ab_review.__main__ import publish
from short_alpha_admission_extensions.research.ab_review.experiments import (
    ARMS,
    BRAR,
    PV,
    SIDS,
    registry,
    run_studies,
)
from short_alpha_admission_extensions.research.ab_review.gates import (
    earliest,
    order_window,
    reconcile_path,
    gated,
    digest,
)
from short_alpha_admission_extensions.research.ab_review.selection import (
    run_panel,
    seasonal_eps,
)
from short_alpha_admission_extensions.research.ab_review.portfolio import (
    exposures,
    pressure,
    paired,
)
from short_alpha_admission_extensions.research.ab_review.validation import (
    rolling_selection,
    paired_daily,
)
from short_alpha_admission_extensions.research.paper_review.replay import replay, Case

ROOT = Path(__file__).resolve().parents[1]
ARMS_PATH = ROOT / "docs/operations/INTEGRITY_PAIRS.csv"


def test_submit_cutoff_and_missing_clock():
    stamp = pd.Timestamp("2026-12-18 09:24:59+08:00")
    day = "2026-12-18"
    assert earliest([stamp] * 3 + [None], 0) is None
    assert order_window(earliest([stamp] * 4, 1), day, "next_open")[0] == "late"
    assert order_window(stamp, day, "next_open", internal=time(9, 24))[0] == "late"
    assert order_window(stamp, day, "next_vwap")[0] == "timely_model"
    assert order_window(stamp, day, "minute")[0] == "missing_minutes"
    noon = stamp.replace(hour=12)
    assert order_window(stamp, day, "minute", minutes=[stamp, noon, noon.ceil("h")])[
        1
    ] == noon.ceil("h")
    with pytest.raises(ValueError):
        earliest([stamp] * 4, -1)


def test_proof_before_filter_and_no_grant():
    sessions, _, _ = make_sessions()
    s = sessions[0]
    for session in sessions:
        session.orders["entry_model"] = "next_vwap"
        for r in session.meta["resolved_config"]["allocations"]:
            r.update(version="v1", enabled=True)
    s.meta.update(
        config_sha256="a" * 64,
        code_revision="b" * 40,
        data_release_id="c" * 64,
        data_snapshot={"snapshot_sha256": "d" * 64},
        book_kind="REHEARSAL",
    )
    assert gated(sessions)[0][0].orders.empty
    s.scope = "full"
    s.artifact_sha256 = "sha256:" + "1" * 64
    plans, checks = gated(sessions)
    assert len(plans[0].orders) == 2 and not checks[0]["forward_clock_only"]
    assert checks[0]["kept"] == 2 and checks[0]["clock_result"] == "timing_only"
    s.meta["data_snapshot"] = {}
    assert gated(sessions)[1][0]["clock_result"] == "incomplete_identity"
    s.meta["data_snapshot"] = {"snapshot_sha256": "d" * 64}
    s.orders.loc[1, "decision_at"] = None
    assert gated(sessions)[0][0].orders.empty
    assert len(s.orders) == 2


def test_asof_and_daily_overlap():
    positions = pd.DataFrame(
        [
            dict(
                book=b,
                strategy_id="s",
                stock_code=c,
                industry="I",
                portfolio_weight=w,
                trade_date="2026-12-12",
            )
            for b, c, w in [("a", "x", 0.2), ("a", "y", 0.3), ("b", "x", 0.25)]
        ]
    )
    style = pd.DataFrame(
        dict(
            stock_code=["x", "y", "x"],
            asof=["2026-12-10"] * 2 + ["2026-12-13"],
            pb_q=[0.1, 0.9, 0.9],
            vol20_q=[0.2, 0.2, 0.2],
            circ_rank=[150, 950, 200],
        )
    )
    out, overlap = exposures(positions, style, 2)
    assert out[0]["value_lowvol"] == pytest.approx(0.4)
    assert (
        overlap[0]["equity_overlap"] == 0.2 and overlap[0]["normalized_overlap"] == 0.4
    )
    assert np.isnan(exposures(positions, style, 1)[0][0]["value_lowvol"])


def test_exit_reconciliation_and_failed_cash():
    sessions, bars, days = make_sessions()
    result = replay(sessions, bars, days, Case("intent"))
    assert any(t["action"] == "SELL" for t in result["trades"])
    assert all(r["balanced"] for r in reconcile_path(result, 100000))
    result["paths"][-1]["cash_cny"] += 10
    with pytest.raises(ValueError, match="unbalanced"):
        reconcile_path(result, 100000)
    with pytest.raises(ValueError, match="unpaired"):
        paired(result["paths"], result["paths"][:-1])
    with pytest.raises(ValueError, match="market"):
        pressure(result["paths"], pd.Series(dtype=float))


def panel_fixture(study):
    sessions, bars, days = make_sessions()
    sid = sorted(SIDS[study])[0]
    budget = {sid: 0.4} if study != "atk" else {BRAR: 0.25, PV: 0.15}
    for s in sessions:
        s.meta["resolved_config"]["allocations"] = [
            dict(strategy_id=k, allocation=a, version="v1") for k, a in budget.items()
        ]
    more = bars[bars.stock_code.eq("sh.600000")].copy()
    frames = [bars]
    for n in (1, 2):
        frames.append(more.assign(stock_code="sh.60000" + str(n)))
    bars = pd.concat(frames, ignore_index=True)
    old = bars[bars.trade_date.eq(days[0])].copy()
    bars = pd.concat(
        [bars]
        + [
            old.assign(trade_date=days[0] - pd.Timedelta(days=i), amount_cny=1e8 + i)
            for i in range(1, 21)
        ],
        ignore_index=True,
    )
    frame = []
    for i, code in enumerate(bars.stock_code.unique()):
        strategy = [BRAR, PV, "risk_reference", PV][i] if study == "atk" else sid
        frame.append(
            dict(
                signal_date=days[0],
                stock_code=code,
                strategy_id=strategy,
                strategy_version="v1",
                tranche_id=str(i),
                industry="I",
                hold_days=4,
                target_weight=0.2,
                score=i + 1.0,
                known_at="2026-12-18T18:00:00+08:00",
                roe=i,
                assets=1.0,
                cashflow_ttm=4.0 - i,
                cashflow_period="2026Q3",
                assets_period="2026Q3",
                event_rank=i / 4,
                event_gate=i > 0,
                size_rank=i / 4,
                value_rank=0.4,
                reversal_rank=0.3,
                plan_id="rep" + str(i),
                risk60=0.1,
                index60=0.2,
                eps_sue=i,
                yoy_fallback=i,
                ocf_to_profit=i + 1,
                pe_ttm=10.0 + i,
                pb=1.0 + i,
                amt20_med=1e9,
                amt5_med=9e8,
                ret60_skip5=i,
            )
        )
    meta = dict(
        sha256="0" * 64,
        study=study,
        book="test",
        top_n=2,
        exit_rank=3,
        plans=[s.digest for s in sessions],
        pool_counts={
            str(day.date()): 4 if i == 0 else 0 for i, day in enumerate(days[:-1])
        },
        decision_at={"2026-12-18": "2026-12-18T21:00:00+08:00"},
    )
    return meta, pd.DataFrame(frame), sessions, bars, days


@pytest.mark.parametrize(
    "study,arm", [(s, a) for s, v in ARMS.items() for a in v.split()]
)
def test_all_registered_arms_use_account_and_exit(study, arm):
    cases = registry(ARMS_PATH)
    row = next(cases[cases.study.eq(study) & cases.arm.eq(arm)].itertuples())
    data = panel_fixture(study)
    result = run_panel(*data, row)
    assert len(result["paths"]) == 6
    assert {x["action"] for x in result["trades"]} == {"BUY", "SELL"}
    assert all(r["balanced"] for r in reconcile_path(result, 100000))


def test_panel_deadline_is_exclusive_after_submission_delay():
    meta, frame, sessions, bars, days = panel_fixture("repair")
    meta["decision_at"]["2026-12-18"] = f"{sessions[1].day.date()}T09:19:00+08:00"
    row = next(registry(ARMS_PATH).itertuples())
    with pytest.raises(ValueError, match="unavailable"):
        run_panel(meta, frame, sessions, bars, days, row, delay=60, cutoff=time(9, 20))


def test_missing_panel_and_mixed_history(tmp_path):
    from collections import defaultdict

    table = defaultdict(list)
    reg = registry(ARMS_PATH)
    run_studies(reg, None, {}, None, None, table, {})
    assert len(table["experiments"]) == 27 and {
        r["status"] for r in table["experiments"]
    } == {"missing_panel"}
    meta, frame, sessions, bars, days = panel_fixture("repair")
    path = tmp_path / "repair.parquet"
    frame.to_parquet(path)
    meta["sha256"] = digest(path)
    (tmp_path / "repair.json").write_text(json.dumps(meta))
    run_studies(reg, tmp_path, {"test": sessions}, bars, days, table, {})
    assert len(table["experiment_paths"]) == 18
    sessions[0].digest = "changed"
    with pytest.raises(ValueError, match="mixed baseline"):
        run_studies(reg, tmp_path, {"test": sessions}, bars, days, table, {})
    frame["known_at"] = "2026-12-19T22:00:00+08:00"
    with pytest.raises(ValueError, match="unavailable"):
        run_panel(meta, frame, sessions, bars, days, next(reg.itertuples()))


def test_revisions_and_scale():
    dates = pd.date_range("2021-03-31", periods=13, freq="QE")
    f = pd.DataFrame(
        dict(
            stock_code="x",
            published_at=(dates + pd.Timedelta(days=30)).tz_localize("Asia/Shanghai"),
            stat_date=dates,
            quarter_eps=np.arange(13) ** 2,
        )
    )
    cut = "2024-06-30T15:00:00+08:00"
    old = seasonal_eps(f, cut)
    assert len(old) == 1
    changed = pd.concat(
        [
            f,
            f.iloc[[4]].assign(
                quarter_eps=900, published_at=pd.Timestamp("2024-07-03T15:00:00+08:00")
            ),
        ]
    )
    pd.testing.assert_series_equal(old, seasonal_eps(changed, cut))
    assert seasonal_eps(f.assign(quarter_eps=1), cut).empty


def test_prespecified_validation_and_sealed_directory(tmp_path):
    idx = pd.bdate_range("2019-01-01", periods=1500)
    values = pd.DataFrame(dict(a=np.tile([0.002, 0.004], 750), b=0.0), index=idx)
    folds = [(idx[:700], idx[750:950], idx[1000:])]
    chosen = rolling_selection(values, folds, threshold=0)
    assert chosen and chosen[0]["variant"] == "a"
    paths = {
        arm: pd.DataFrame(dict(trade_date=idx, net_return=values[k])).to_dict("records")
        for arm, k in [("original", "b"), ("screen_cash", "a")]
    }
    result = paired_daily(paths)
    assert result.iloc[0, 0] == 0.002
    paths["screen_cash"].pop()
    with pytest.raises(ValueError, match="missing paired day"):
        paired_daily(paths)
    target = tmp_path / "audit"
    publish(target, {"checks": result}, {})
    with pytest.raises(FileExistsError):
        publish(target, {}, {})
    assert (
        digest(target / "checks.csv")
        == json.loads((target / "summary.json").read_text())["results"]["checks.csv"]
    )
