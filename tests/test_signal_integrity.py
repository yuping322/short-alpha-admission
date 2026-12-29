"""Synthetic as-of fixtures. No vendor access, paper writes or economic backtest."""

from pathlib import Path
import pandas as pd
import numpy as np
import pytest
from short_alpha_admission.market_data.contracts import DataRequest, DataContractError
from short_alpha_admission_extensions.strategies import high_attack_spear as spear
from short_alpha_admission_extensions.strategies import csi500_micro_brar_gate_30d as br
from short_alpha_admission_extensions.strategies.right_trend_quality_mom_20d import (
    build_right_trend_quality_mom_20d as trend,
)
from short_alpha_admission_extensions.strategies.review_calendar import ReviewCalendar
from short_alpha_admission_extensions.data_sources import (
    QDataProvider,
    LocalTushareProvider,
)


class Feed:
    def __init__(self):
        self.days = pd.bdate_range("2025-01-01", periods=150)
        rows = []
        for code in ["sh.600001", "sh.600002", "sh.600003"]:
            for i, day in enumerate(self.days):
                up = i % 2 == 0
                rows.append(
                    dict(
                        stock_code=code,
                        trade_date=day,
                        close=10 + i * 0.01 + 0.1 * up,
                        volume_shares=10000 if up == (code == "sh.600002") else 100,
                        amount_cny=5e7,
                    )
                )
        daily = pd.DataFrame(rows)
        keys = daily[["trade_date", "stock_code"]]
        self.tables = dict(
            stock_daily=daily,
            daily_basic=keys.assign(pe_ttm=10, circ_mv_cny=2e9),
            industry_pit=keys.assign(industry_l2="industry"),
            universe_csi300_pit=pd.DataFrame(
                {"snapshot_date": [self.days[-6]], "stock_code": ["sh.600001"]}
            ),
            universe_csi500_pit=pd.DataFrame(
                {
                    "snapshot_date": [self.days[-5], self.days[-2]],
                    "stock_code": ["sh.600002", "sh.600003"],
                }
            ),
        )

    def read(self, name, request):
        return self.tables.get(name, pd.DataFrame()).copy()

    def universe_history(self, pool, start, end):
        return self.read(f"universe_{pool}_pit", None)

    def known_at(self, datasets, dates):
        return pd.to_datetime(dates).dt.strftime("%Y-%m-%d") + "T18:00:00+08:00"

    def run(self, **kw):
        return trend(
            Path(),
            str(self.days[-5].date()),
            str(self.days[-1].date()),
            data_provider=self,
            rebalance_sessions=1,
            **kw,
        )[0]


@pytest.mark.parametrize("anchor", [False, True])
def test_trend_warm_then_rank_and_change_membership(anchor):
    f = Feed()
    cal = ReviewCalendar(f.days, f.days[-5]) if anchor else None
    x = f.run(review_calendar=cal)
    first = x[x.signal_date == f.days[-5]].set_index("stock_code")
    assert set(first.index) == {"sh.600001", "sh.600002"}
    assert first.loc["sh.600002", "score"] > first.loc["sh.600001", "score"]
    assert set(x[x.signal_date == f.days[-1]].stock_code) == {"sh.600001", "sh.600003"}
    f.tables["stock_daily"] = f.tables["stock_daily"].sample(frac=1, random_state=7)
    pd.testing.assert_frame_equal(x, f.run(review_calendar=cal))
    for field, factor in [("volume", 1), ("vol", 100)]:
        f2 = Feed()
        a = f2.tables["stock_daily"]
        a[field] = a.pop("volume_shares") / factor
        pd.testing.assert_frame_equal(x, f2.run(review_calendar=cal), check_like=True)


def test_no_silent_fallback():
    f = Feed()
    f.tables.pop("universe_csi300_pit")
    with pytest.raises(ValueError, match="membership"):
        f.run()
    assert f.run(pool="all_a").stock_code.nunique() == 3
    f.tables["stock_daily"].pop("volume_shares")
    with pytest.raises(ValueError, match="volume"):
        f.run(pool="all_a")


@pytest.mark.parametrize("v", [0, np.nan])
def test_invalid_today_cannot_rank(v):
    f = Feed()
    a = f.tables["stock_daily"]
    a.loc[
        (a.stock_code == "sh.600001") & (a.trade_date == f.days[-5]), "volume_shares"
    ] = v
    z = f.run()
    assert set(z.loc[z.signal_date == f.days[-5], "stock_code"]) == {"sh.600002"}


def test_moneyflow_and_lhb_source():
    f = Feed()
    key = f.tables["daily_basic"].iloc[:3].copy()
    mf = key.assign(
        buy_lg_amount=3.0,
        buy_elg_amount=1.0,
        sell_lg_amount=1.0,
        sell_elg_amount=1.0,
        net_mf_amount_cny=-1e6,
        buy_lg_vol=9999999,
    )
    mf.loc[1, "buy_lg_amount"] = np.nan
    f.tables["moneyflow"] = mf
    x, _ = br._attach_moneyflow(key, f, DataRequest())
    assert list(x._mf_net_cny) == [20000, -1e6, 20000]
    assert list(x._mf_source) == ["large", "total_proxy", "large"]
    f.tables["lhb_detail_summary"] = pd.concat(
        [
            key.iloc[:1].assign(amount_cny=500, net_buy_cny=3),
            key.iloc[:2].assign(amount_cny=[700, np.nan], net_buy_cny=[-2, -8]),
        ]
    )
    f.tables["lhb_detail_summary"].attrs["covered_dates"] = key.trade_date.tolist()
    x, _ = br._attach_lhb_amount(key, f, DataRequest())
    assert list(x._lhb_amt_cny) == [1200, 8, 0]
    assert list(x._lhb_source) == ["turnover", "net_proxy", "no_event"]
    f.tables.clear()
    assert (
        br._attach_lhb_amount(key, f, DataRequest())[0]
        ._lhb_source.eq("unavailable")
        .all()
    )


def test_announcement_revisions_and_revenue_source():
    daily = pd.DataFrame(
        dict(
            stock_code="a",
            trade_date=pd.to_datetime(
                ["2025-04-30", "2025-05-02", "2025-08-30", "2025-09-05"]
            ),
        )
    )
    f = pd.DataFrame(
        dict(
            stock_code="a",
            stat_date=["2025-03-31", "2025-03-31", "2025-06-30", "2025-03-31"],
            pub_date=["2025-04-20", "2025-05-01", "2025-08-20", "2025-09-01"],
            netprofit_yoy=[10, 20, 40, 25],
            tr_yoy=[3, 4, 7, 5],
            q_sales_yoy=[None, None, 9, None],
        )
    )
    out, _ = spear._merge_pit_fina_indicator(daily, f.sample(frac=1, random_state=1))
    assert list(out.q_sales_yoy) == [3, 4, 9, 9]
    assert pd.isna(out.d_np_yoy.iloc[1])
    assert list(out.d_np_yoy.iloc[2:]) == [20, 15]
    past, _ = spear._merge_pit_fina_indicator(
        daily[:2], f.iloc[:2].drop(columns="q_sales_yoy")
    )
    assert past.q_sales_yoy.equals(out.q_sales_yoy[:2])
    missing, _ = spear._merge_pit_fina_indicator(
        daily, f.drop(columns=["tr_yoy", "q_sales_yoy"])
    )
    assert missing.q_sales_yoy.isna().all()


def test_spear9_revision_not_retroactive():
    dates = pd.to_datetime(["2025-04-21", "2025-05-20", "2025-06-21"])
    daily = pd.DataFrame(dict(stock_code="a", trade_date=dates))
    b = pd.DataFrame(
        dict(
            stock_code="a",
            pub_date=["2024-04-20", "2025-04-20", "2025-05-10"],
            stat_date=["2024-03-31", "2025-03-31", "2025-03-31"],
            inventory=[10, 20, 30],
            accounts_receivable=2,
        )
    )
    i = b.iloc[:2, :3].assign(operating_revenue=100)
    i = pd.concat([i, i.iloc[0:1].assign(pub_date="2025-06-10", operating_revenue=200)])
    x, _ = spear._merge_pit_balance_income(daily, b, i)
    np.testing.assert_allclose(x.inv_rev_yoy, [0.1, 0.2, 0.25])


def test_local_and_qdata_version_paths(tmp_path):
    from short_alpha_admission_extensions.strategies.high_attack_spear import (
        _financial_history,
    )

    for provider in [
        LocalTushareProvider(tmp_path),
        QDataProvider(tmp_path, qdata_root=tmp_path / "none"),
    ]:
        folder = provider.data_root / "tushare" / "financial_income"
        folder.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            dict(
                stock_code="sh.600001",
                pub_date=["2025-04-20", "2025-05-03"],
                stat_date="2025-03-31",
                operating_revenue=[20, 30],
            )
        ).to_parquet(folder / "sh.600001.parquet")
        req = DataRequest.build(end="2025-05-10")
        assert len(provider.read("financial_income", req)) == 1
        assert len(_financial_history(provider, "financial_income", req)) == 2
        if isinstance(provider, QDataProvider):
            assert "financial_income" in provider.snapshot()["fallback_datasets"]
    strict = QDataProvider(
        tmp_path, qdata_root=tmp_path / "none", fallback_to_local_tushare=False
    )
    with pytest.raises(DataContractError):
        strict.universe_history("csi300", "2025-01-01", None)


def test_gap_requires_subsequent_sessions_and_expiry():
    x = pd.DataFrame({"a": [10.0] * 4 + [11.0] * 22})
    c = x + 0.1
    low = x.copy()
    active = spear._confirmed_gap(x, c, low)
    assert list(active.index[active.a]) == list(range(14, 24))
    low.loc[5, "a"] = 9.0
    assert not spear._confirmed_gap(x, c, low).a.any()


def test_announcement_weekend_and_expiry():
    days = pd.bdate_range("2025-01-02", periods=130)
    d = pd.DataFrame(dict(stock_code="a", trade_date=days))
    rep = pd.DataFrame(
        dict(
            stock_code="a",
            trade_date=["2025-01-04", "2025-01-09", "2025-01-10"],
            proc=["实施", "实施", "撤回"],
            repurchase_amount=[100, 30, 0],
        )
    )
    a = spear._attach_repurchase(d, rep)
    assert a.repurchase_amount.sum() == 130
    assert a.repurchase_amount.iloc[2] == 100
    assert a.repurchase_amount.rolling(60).sum().iloc[62] == 30
    assert a.repurchase_amount.rolling(120).sum().iloc[-1] == 0


@pytest.mark.parametrize("units", [("ns", "us"), ("us", "ns"), ("ns", "ns")])
def test_pit_industry_has_no_backfill(units):
    d = pd.DataFrame(
        dict(stock_code="a", trade_date=pd.bdate_range("2025-01-01", periods=5))
    )
    industry = d.iloc[[1, 3]].assign(industry_l2=["old", "new"])
    d["trade_date"] = d.trade_date.dt.as_unit(units[0])
    industry["trade_date"] = industry.trade_date.dt.as_unit(units[1])
    a = spear._industry_asof(d, industry)
    assert list(a.industry_l2) == ["Unknown", "old", "old", "new", "new"]


def test_spear_report_publication_preserves_intraday_cutoff_across_units():
    daily = pd.DataFrame({"stock_code": ["a", "a"], "trade_date": pd.to_datetime(
        ["2025-01-02 10:00", "2025-01-02 14:00"]
    ).as_unit("us")})
    reports = pd.DataFrame({
        "stock_code": ["a"], "stat_date": ["2024-12-31"],
        "pub_date": [pd.Timestamp("2025-01-02 12:00")], "q_sales_yoy": [42.0],
    })
    out, _ = spear._merge_pit_fina_indicator(daily, reports)
    assert pd.isna(out.q_sales_yoy.iloc[0])
    assert out.q_sales_yoy.iloc[1] == 42.0


def test_refresh_keeps_lhb_turnover():
    from short_alpha_admission_extensions.data_sources.refresh_normalize import (
        normalize,
    )

    raw = pd.DataFrame(
        {
            "上榜日": ["2025-01-10"] * 2,
            "代码": ["600001"] * 2,
            "龙虎榜成交额": [900, 1100],
            "龙虎榜净买额": [2, 3],
            "上榜原因": ["a", "b"],
        }
    )
    assert normalize("lhb_detail_summary", raw).amount_cny.sum() == 2000


def test_raw_lots_and_canonical_amount_in_qdata(tmp_path):
    q = tmp_path / "q"
    q.mkdir()
    frame = pd.DataFrame(
        [
            dict(
                symbol="600001.SH",
                date="2025-01-10",
                close=10,
                high=10,
                low=10,
                open=10,
                vol=10,
                amount_cny=10000,
            )
        ]
    )
    frame.to_parquet(q / "stock_daily.parquet")
    p = QDataProvider(tmp_path, qdata_root=q, fallback_to_local_tushare=False)
    x = p.read("stock_daily", DataRequest())
    assert x.volume_shares.iloc[0] == 1000 and x.vwap.iloc[0] == 10


def test_moneyflow_local_no_double_conversion(tmp_path):
    folder = tmp_path / "tushare" / "moneyflow"
    folder.mkdir(parents=True)
    frame = pd.DataFrame(
        [
            dict(
                stock_code="sh.600001",
                trade_date=pd.Timestamp("2025-01-10"),
                buy_lg_amount=3,
                buy_elg_amount=1,
                sell_lg_amount=1,
                sell_elg_amount=1,
                net_mf_amount_cny=-10000,
                net_mf_volume_shares=1500,
            )
        ]
    )
    frame.to_parquet(folder / "moneyflow_full.parquet")
    p = LocalTushareProvider(tmp_path)
    m = p.read("moneyflow", DataRequest())
    assert (
        m.net_mf_amount_cny.iloc[0] == -10000 and m.net_mf_volume_shares.iloc[0] == 1500
    )
    x, _ = br._attach_moneyflow(frame[["stock_code", "trade_date"]], p, DataRequest())
    assert x._mf_net_cny.iloc[0] == 20000


def test_financial_history_qdata_native_and_ambiguous_day(tmp_path):
    q = tmp_path / "q"
    q.mkdir()
    frame = pd.DataFrame(
        dict(
            symbol="600001.SH",
            f_ann_date=["2025-04-20", "2025-05-03"],
            end_date="2025-03-31",
            revenue=[20, 30],
        )
    )
    path = q / "financial_income.parquet"
    frame.to_parquet(path)
    p = QDataProvider(tmp_path, qdata_root=q, fallback_to_local_tushare=False)
    assert len(spear._financial_history(p, "financial_income", DataRequest())) == 2
    assert len(p.read("financial_income", DataRequest())) == 1
    frame.assign(f_ann_date="2025-04-20").to_parquet(path)
    with pytest.raises(DataContractError, match="duplicate"):
        spear._financial_history(
            QDataProvider(tmp_path, qdata_root=q), "financial_income", DataRequest()
        )


def test_trend_strict_future_stale_and_zero_phase():
    f = Feed()
    with pytest.raises(ValueError, match="stale"):
        f.tables["universe_csi500_pit"]["snapshot_date"] = f.days[0]
        f.run()
    f.tables["universe_csi500_pit"]["snapshot_date"] = f.days[-1]
    with pytest.raises(ValueError, match="membership"):
        f.run()
    f = Feed()
    rows = f.tables["stock_daily"]
    rows.loc[rows.trade_date == f.days[-5], "volume_shares"] = 0
    z = trend(
        Path(),
        str(f.days[-5].date()),
        str(f.days[-1].date()),
        data_provider=f,
        rebalance_sessions=2,
    )[0]
    assert list(z.signal_date.unique()) == list(f.days[[-3, -1]])


def test_repurchase_progress_and_revision_is_not_an_increment_inference():
    days = pd.bdate_range("2025-01-01", periods=6)
    d = pd.DataFrame(dict(stock_code="a", trade_date=days))
    r = d.iloc[[0, 2, 3, 4]].assign(
        proc=["实施", "进度", "修订", "撤回"], repurchase_amount=[20, 50, 45, 0]
    )
    out = spear._attach_repurchase(d, r)
    assert list(out.repurchase_amount) == [20, 0, 50, 45, 0, 0]
    with pytest.raises(ValueError, match="one provider total"):
        spear._attach_repurchase(d, pd.concat([r, r]))


def test_unavailable_returns_do_not_change_on_future_append():
    from short_alpha_admission_extensions.strategies.factor_utils import (
        attach_adjusted_close,
    )

    x = pd.DataFrame(
        dict(
            stock_code="a",
            trade_date=pd.bdate_range("2025-01-01", periods=3),
            close=[20, 10, 11],
            pct_change=[np.nan, np.nan, 10.0],
        )
    )
    pd.testing.assert_frame_equal(
        attach_adjusted_close(x.iloc[:2]), attach_adjusted_close(x).iloc[:2]
    )


def test_refresh_moneyflow_keeps_extra_large_amount():
    from short_alpha_admission_extensions.data_sources.refresh_normalize import (
        normalize,
    )

    row = dict(
        ts_code="600001.SH",
        trade_date="2025-02-01",
        buy_elg_amount=5,
        sell_elg_amount=2,
    )
    assert normalize("moneyflow", pd.DataFrame([row])).buy_elg_amount.iloc[0] == 5


def test_ex_dividend_and_limit_price_precedence():
    dates = pd.bdate_range("2025-01-01", periods=35)
    frame = pd.DataFrame(
        dict(
            stock_code="a",
            trade_date=dates,
            close=[20.0] * 20 + [10.0] * 15,
            open=10.0,
            low=9.0,
            high=21.0,
            amount_cny=5e7,
            circ_mv_cny=1e9,
            up_limit=25.0,
            pct_change=[0.0] * 34 + [10.0],
            _mf_net_cny=0.0,
            _lhb_amt_cny=0.0,
        )
    )
    result = br._compute_features_and_score(frame)
    assert not result._is_lu.any()
    assert result._ret20.iloc[-1] == pytest.approx(0.1)


def test_spear7_missing_earnings_not_an_event():
    frame = Feed().tables["stock_daily"]
    panels = spear.compute_spear_factor_panels(frame)
    assert not panels["spear7_gate"].any().any()
    assert panels["spear7_score"].isna().all().all()


def test_qdata_explicit_universe_fallback(tmp_path):
    provider = QDataProvider(tmp_path, qdata_root=tmp_path / "none")
    path = tmp_path / "tushare" / "index_weight"
    path.mkdir(parents=True)
    for pool in ("csi300", "csi500"):
        pd.DataFrame(
            [dict(snapshot_date="2025-01-01", stock_code="600001.SH", weight=1.0)]
        ).to_parquet(path / (pool + "_pit.parquet"))
        assert (
            provider.universe_history(pool, "2025-01-05").stock_code.iloc[0]
            == "sh.600001"
        )
    assert set(provider.snapshot()["fallback_datasets"]) == {
        "universe_csi300_pit",
        "universe_csi500_pit",
    }


def test_confirmed_empty_overlay_differs_from_missing_feed(tmp_path):
    from short_alpha_admission_extensions.data_sources.refresh_normalize import (
        normalize,
    )

    folder = tmp_path / "daily_refresh" / "lhb_detail_summary"
    folder.mkdir(parents=True)
    normalize("lhb_detail_summary", pd.DataFrame()).to_parquet(
        folder / "trade_date=2025-01-10.parquet"
    )
    x = pd.DataFrame(
        dict(
            stock_code="sh.600001",
            trade_date=pd.to_datetime(["2025-01-09", "2025-01-10"]),
        )
    )
    result, _ = br._attach_lhb_amount(x, LocalTushareProvider(tmp_path), DataRequest())
    assert list(result._lhb_source) == ["unavailable", "no_event"]


def test_future_lhb_does_not_change_earlier_missing_mask():
    f = Feed()
    x = f.tables["daily_basic"].iloc[:2]
    f.tables["lhb_detail_summary"] = x.iloc[1:].assign(amount_cny=10.0)
    assert (
        br._attach_lhb_amount(x, f, DataRequest())[0]._lhb_source.iloc[0]
        == "unavailable"
    )
