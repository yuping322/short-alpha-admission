"""D02. Fixed 20-stock / 160-session counterexample at the registered and paper boundaries."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from short_alpha_admission.paper import main
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission_extensions.strategies import high_attack_spear as spear

ROOT = Path(__file__).resolve().parents[1]
CUTOFF = pd.Timestamp("2025-07-16")
DAYS = pd.bdate_range(CUTOFF - pd.offsets.BDay(139), periods=160)
CODES = [f"sh.{600001 + j}" for j in range(20)]
PROFILES = {
    "live_spear_v0200": [spear.SPEAR1_ID, spear.SPEAR4_ID, spear.SPEAR5_ID],
    "live_spear_v0300": [spear.SPEAR6_ID, spear.SPEAR7_ID],
}
IDS = PROFILES["live_spear_v0200"] + PROFILES["live_spear_v0300"]


class _Provider:
    def __init__(self, *, change_industry=False, cutoff=None, gaps=(127, 147), repurchase_day=110):
        t, j = np.indices((len(DAYS), len(CODES))).reshape(2, -1)
        keys = pd.DataFrame(dict(stock_code=np.array(CODES)[j], trade_date=DAYS[t]))
        close = 10 * np.exp((0.0025 - 0.00008 * j) * t + 0.002 * np.sin(0.8 * t + j))
        for gap in gaps:
            close[t >= gap] *= 1.06
        opens = close * (0.985 + 0.0007 * j)
        opens[np.isin(t, gaps)] = close[np.isin(t, gaps)] * 0.98
        prices = keys.assign(
            open=opens,
            high=close * 1.01,
            close=close,
            low=opens * 0.99,
            vwap=(opens + close) / 2,
            volume_shares=8_000_000,
            amount_cny=(opens + close) * 4_000_000,
            adj_close=close,
            adj_high=close * 1.01,
            adj_low=opens * 0.99,
            adj_open=opens,
        )
        # Four high-ranked names saturate A. Moving only the fifth must bind the cap
        # in the next selection but never change the July 16 portfolio.
        industry = keys.assign(industry_l2=np.where((j >= 2) & (j <= 5), "A", (j % 5).astype(str)))
        if change_industry:
            industry.loc[(j == 6) & (t > 139), "industry_l2"] = "A"
        codes = pd.DataFrame({"stock_code": CODES})
        n = np.arange(len(CODES))
        reports = pd.concat(
            [
                codes.assign(
                    stat_date=pd.Timestamp("2024-12-31"),
                    pub_date=pd.Timestamp("2025-03-23"),
                    q_sales_yoy=20,
                    netprofit_yoy=10,
                ),
                codes.assign(
                    stat_date=pd.Timestamp("2025-03-31"),
                    pub_date=pd.Timestamp("2025-04-20"),
                    q_sales_yoy=65 - n,
                    netprofit_yoy=50 - n,
                ),
            ],
            ignore_index=True,
        )
        self.tables = {
            "stock_daily": prices,
            "daily_basic": keys.assign(
                ps_ttm=1.0 + j / 5, pe_ttm=10 + j, circ_mv_cny=5e9 + j * 3e8, turnover_rate_f_pct=2.0
            ),
            "industry_pit": industry,
            "st_flags_pit": keys.assign(is_st_pit=False),
            "stk_limit": keys.assign(up_limit=close * 1.1, down_limit=close * 0.9),
            "fina_indicator": reports,
            "repurchase": codes.assign(
                trade_date=DAYS[repurchase_day], repurchase_amount=2e8 - n * 5e6, proc="实施"
            ),
        }
        if cutoff is not None:
            for key, table in self.tables.items():
                column = "pub_date" if key == "fina_indicator" else "trade_date"
                self.tables[key] = table.loc[table[column] <= cutoff].copy()

    def read(self, dataset, request):
        if dataset == "trade_calendar":
            return pd.DataFrame({"trade_date": pd.bdate_range(request.start, request.end), "is_open": 1})
        frame = self.tables[dataset]
        dt = frame["pub_date" if dataset == "fina_indicator" else "trade_date"]
        mask = pd.Series(True, index=frame.index)
        if request.start:
            mask &= dt.ge(pd.Timestamp(request.start))
        if request.end and not (dataset == "industry_pit" and not request.start):
            mask &= dt.le(pd.Timestamp(request.end))
        if request.stock_codes:
            mask &= frame.stock_code.isin(request.stock_codes)
        return frame.loc[mask].copy()

    def snapshot(self):
        return {}


def _build(sid, provider, start=CUTOFF, end=DAYS[-1], **kwargs):
    (spec,) = main.resolve_registry(ROOT, [sid])
    return spec.builder(ROOT, str(start.date()), str(end.date()), data_provider=provider, **kwargs)


@pytest.mark.parametrize("sid", IDS)
def test_full_builder_future_industry_change_and_daily_prefixes(sid):
    baseline, _ = _build(sid, _Provider())
    changed, _ = _build(sid, _Provider(change_industry=True))
    assert baseline.groupby("signal_date").size().to_dict() == {CUTOFF: 10, DAYS[-1]: 10}
    assert changed.groupby("signal_date").size().to_dict() == {CUTOFF: 10, DAYS[-1]: 10}
    pd.testing.assert_frame_equal(
        baseline.loc[baseline.signal_date <= CUTOFF],
        changed.loc[changed.signal_date <= CUTOFF],
        check_exact=True,
    )
    # Positive control. The changed membership really does change the next book.
    assert set(baseline.loc[baseline.signal_date > CUTOFF, "stock_code"]) != set(
        changed.loc[changed.signal_date > CUTOFF, "stock_code"]
    )
    for day in DAYS[139:142]:
        prefix, _ = _build(sid, _Provider(change_industry=True, cutoff=day), end=day)
        pd.testing.assert_frame_equal(prefix, changed.loc[changed.signal_date <= day], check_exact=True)


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("model", ["next_open", "next_vwap"])
def test_paper_uses_same_candidates_and_orders_with_future_industry_rows(
    profile, model, tmp_path, monkeypatch
):
    config = run_config(profile, project_root=ROOT)
    scenario = next(s for s in config.scenarios if s.entry_model == model)
    config = replace(config, primary_scenario=scenario.scenario_id)
    monkeypatch.setattr(main, "_source_health", lambda *_: pd.DataFrame())
    monkeypatch.setattr(main, "release_manifest", lambda *_: (None, None))
    snapshots = []
    for name, provider in (
        ("past", _Provider(cutoff=DAYS[140])),
        ("changed", _Provider(change_industry=True)),
    ):
        monkeypatch.setattr(main, "local_provider_from_config", lambda *_: provider)
        options = dict(
            root=tmp_path,
            project_root=ROOT,
            config=config,
            config_id=profile,
            strategy_ids=PROFILES[profile],
            run_id=profile,
            output_root=tmp_path / name,
            history_start=str(CUTOFF.date()),
            account_execution=True,
            capital_base_cny=1_000_000,
        )
        first = main.run_paper_daily(trade_date=str(CUTOFF.date()), **options)
        assert first.parent.name == "sessions"
        saved = [
            pd.read_parquet(first / f"{stem}.parquet")
            for stem in ("pre_sizing_signals", "signals", "planned_orders", "netted_orders")
        ]
        assert set(saved[2].strategy_id) == set(PROFILES[profile])
        assert saved[2].entry_model.eq(model).all()
        assert (saved[3].order_shares > 0).any()
        snapshots.append(saved)
        if name == "past":
            second = main.run_paper_daily(trade_date=str(DAYS[140].date()), **options)
            assert second.parent.name == "sessions"
            fills = pd.read_parquet(second / "fills.parquet")
            assert fills.filled_shares.gt(0).any()
            quotes = provider.tables["stock_daily"].query("trade_date == @DAYS[140]").set_index("stock_code")
            assert quotes.open.ne(quotes.vwap).all()
            column = "open" if model == "next_open" else "vwap"
            np.testing.assert_allclose(fills.model_entry_price, fills.stock_code.map(quotes[column]))
    for past, modified in zip(*snapshots, strict=True):
        pd.testing.assert_frame_equal(past, modified, check_exact=True)


@pytest.mark.parametrize(
    "sid, options",
    [
        (spear.SPEAR4_ID, {"repurchase_day": 80}),  # 60th session at cutoff
        (spear.SPEAR6_ID, {"repurchase_day": 20}),  # 120th session at cutoff
        (spear.SPEAR5_ID, {"gaps": (120,)}),  # final day with confirmed gap
    ],
)
def test_expired_event_does_not_seed_the_next_batch(sid, options):
    provider = _Provider(**options)
    signals, meta = _build(sid, provider)
    assert signals.signal_date.unique().tolist() == [CUTOFF]
    assert meta.loc[meta.trade_date.eq(DAYS[-1]), "review_status"].item() == "no_eligible_selection"
    # Evaluate the first expired session as a review boundary in isolation.
    expired, _ = _build(sid, provider, start=DAYS[140], end=DAYS[140])
    assert expired.empty
    if sid != spear.SPEAR5_ID:
        assert meta.attrs["data_diagnostics"]["repurchase_basis"] == "announcement_amount_not_plan_delta"


@pytest.mark.parametrize("sid", [spear.SPEAR1_ID, spear.SPEAR4_ID, spear.SPEAR7_ID])
def test_late_revision_is_visible_only_after_publication(sid):
    plain, _ = _build(sid, _Provider())
    revised = _Provider()
    reports = revised.tables["fina_indicator"]
    restatement = reports.loc[reports.stat_date.eq("2025-03-31")].copy()
    restatement["pub_date"] = pd.Timestamp("2025-07-19")  # Saturday
    restatement["q_sales_yoy"] = np.arange(len(CODES)) * 10
    restatement["netprofit_yoy"] = np.arange(len(CODES)) * 5
    revised.tables["fina_indicator"] = pd.concat([restatement, reports], ignore_index=True)
    actual, _ = _build(sid, revised)
    pd.testing.assert_frame_equal(
        plain.loc[plain.signal_date.eq(CUTOFF)], actual.loc[actual.signal_date.eq(CUTOFF)], check_exact=True
    )
    cols = ["stock_code", "score", "rank_pct", "target_weight"]
    assert not plain.loc[plain.signal_date.gt(CUTOFF), cols].equals(
        actual.loc[actual.signal_date.gt(CUTOFF), cols]
    )


@pytest.mark.parametrize(
    "sid, missing",
    [
        (spear.SPEAR1_ID, "fina_indicator"),
        (spear.SPEAR4_ID, "repurchase"),
        (spear.SPEAR5_ID, "industry_pit"),
        (spear.SPEAR6_ID, "repurchase"),
        (spear.SPEAR7_ID, "fina_indicator"),
    ],
)
def test_missing_source_never_creates_an_intent_or_a_false_expiry(sid, missing):
    provider = _Provider()
    provider.tables[missing] = provider.tables[missing].iloc[:0]
    signals, observations = _build(sid, provider)
    assert signals.empty
    assert observations.trade_date.tolist() == [CUTOFF, DAYS[-1]]
    assert observations.review_status.eq("missing_inputs").all()
    assert observations.missing_inputs.eq(missing).all()


def test_missing_current_inputs_do_not_renew_or_force_liquidate_a_live_lot():
    from short_alpha_admission.paper.account import plan_account

    provider = _Provider()
    basic = provider.tables["daily_basic"]
    provider.tables["daily_basic"] = basic.loc[basic.trade_date.lt(DAYS[-1])]
    signals, observations = _build(spear.SPEAR6_ID, provider)
    assert signals.signal_date.unique().tolist() == [CUTOFF]
    assert observations.iloc[-1].review_status == "missing_inputs"
    assert observations.iloc[-1].missing_inputs == "daily_basic"
    code = signals.iloc[0].stock_code
    targets = signals.loc[signals.signal_date.eq(DAYS[-1])]
    for due, expected in [(False, "HOLD"), (True, "SELL")]:
        current = pd.DataFrame(
            [
                dict(
                    stock_code=code,
                    industry="A",
                    portfolio_weight=0.04,
                    shares=400,
                    exit_due=due,
                    exit_reason="HOLD_EXPIRY" if due else "",
                )
            ]
        )
        orders = plan_account(
            targets,
            current,
            {code: 10.0},
            equity=100_000,
            signal_date=str(DAYS[-1].date()),
            entry_date=DAYS[-1] + pd.offsets.BDay(),
            block_b_share=True,
            block_star_board=True,
        )
        assert orders.action.tolist() == [expected]
        assert orders.add_shares.tolist() == [0]


@pytest.mark.parametrize("sid", [spear.SPEAR4_ID, spear.SPEAR6_ID])
def test_cancellation_with_carried_amount_cannot_create_a_new_catalyst(sid):
    provider = _Provider()
    announcements = provider.tables["repurchase"]
    cancelled = announcements.assign(proc=np.resize(["撤销", "撤回", "终止"], len(CODES)))
    provider.tables["repurchase"] = cancelled
    signals, meta = _build(sid, provider)
    assert signals.empty
    assert meta.attrs["data_diagnostics"]["repurchase_cancelled_rows"] == len(CODES)
    # No plan ID links a later cancellation to an earlier independent announcement.
    provider.tables["repurchase"] = pd.concat([announcements, cancelled.assign(trade_date=DAYS[125])])
    actual, _ = _build(sid, provider)
    expected, _ = _build(sid, _Provider())
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
