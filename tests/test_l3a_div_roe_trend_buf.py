"""Unit & causality tests for QSearch L3a V3.0 SAA extension (l3a_div_roe_trend_buf_v1)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.market_data.provider import DataRequest, MarketDataProvider
from short_alpha_admission_extensions.data_sources.local_tushare import LocalTushareProvider
from short_alpha_admission_extensions.registry import build_registry
from short_alpha_admission_extensions.strategies.l3a_div_roe_trend_buf import (
    STRATEGY_ID,
    build_l3a_div_roe_trend_buf,
    compute_l3a_factor_panels,
    score_l3a_cross_section,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _SyntheticL3aProvider(MarketDataProvider):
    """Deterministic synthetic PIT provider for L3a unit & causality verification."""

    def __init__(self, *, n_stocks: int = 36, n_days: int = 160, perturb_after: str | None = None, bank_top: bool = False):
        self.dates = pd.bdate_range("2024-06-03", periods=n_days)
        self.codes = [f"{600000 + i:06d}.SH" if i < n_stocks // 2 else f"{1 + i:06d}.SZ" for i in range(n_stocks)]
        rng = np.random.default_rng(202612)

        daily_rows = []
        basic_rows = []
        for idx, code in enumerate(self.codes):
            # Make first 10 stocks strong high-dividend/high-ROE/uptrend candidates
            drift = 0.0018 if idx < 10 else (-0.0005 if idx >= 26 else 0.0004)
            px = 10.0 * np.cumprod(1.0 + drift + rng.normal(0.0, 0.01, size=n_days))
            dv_val = 15.0 if idx == 0 else (6.5 if idx < 10 else 1.5)  # idx=0 tests 10% cap
            pe_val = 8.0 if idx < 10 else 28.0
            pb_val = 1.6 if idx < 10 else 2.2
            turn_val = 0.8 if idx < 10 else 4.5
            for d_i, dt in enumerate(self.dates):
                d_str = dt.strftime("%Y-%m-%d")
                c_val = float(px[d_i])
                dv_cur = dv_val
                pe_cur = pe_val
                if perturb_after is not None and d_str > perturb_after:
                    c_val *= 3.5 if idx >= 20 else 0.4
                    dv_cur = 9.9 if idx >= 20 else 0.0
                    pe_cur = 5.0 if idx >= 20 else 99.0
                daily_rows.append({
                    "stock_code": code,
                    "trade_date": d_str,
                    "open": c_val,
                    "high": c_val * 1.01,
                    "low": c_val * 0.99,
                    "close": c_val,
                    "volume_shares": 1_000_000.0,
                    "amount_cny": c_val * 1_000_000.0,
                    "vwap": c_val,
                    "adj_factor": 1.0,
                    "pct_change": 0.0,
                    "pre_close": c_val,
                })
                basic_rows.append({
                    "stock_code": code,
                    "trade_date": d_str,
                    "pe_ttm": pe_cur,
                    "pe": pe_cur,
                    "pb": pb_val,
                    "dv_ttm": dv_cur,
                    "turnover_rate_f_pct": turn_val,
                    "circ_mv_cny": 8e9,
                })

        self._stock_daily = pd.DataFrame(daily_rows)
        self._daily_basic = pd.DataFrame(basic_rows)

        # Industry map: if bank_top=True, top 10 stocks are all "银行" to test 20% (4/20) cap
        ind_rows = []
        for idx, code in enumerate(self.codes):
            ind = "银行" if (bank_top and idx < 10) else f"IND_{idx % 12}"
            ind_rows.append({
                "stock_code": code,
                "name": f"STK{idx:02d}",
                "industry": ind,
                "list_date": "2018-01-01",
            })
        self._stock_basic = pd.DataFrame(ind_rows)

        half = len(self.codes) // 2
        snap_date = self.dates[0].strftime("%Y-%m-%d")
        self._u500 = pd.DataFrame({"snapshot_date": snap_date, "stock_code": self.codes[:half], "weight": 1.0 / half})
        self._u1000 = pd.DataFrame({"snapshot_date": snap_date, "stock_code": self.codes[half:], "weight": 1.0 / (len(self.codes) - half)})

    def read(self, dataset: str, request: DataRequest) -> pd.DataFrame:
        if dataset == "stock_daily":
            df = self._stock_daily
        elif dataset == "daily_basic":
            df = self._daily_basic
        elif dataset == "stock_basic":
            return self._stock_basic.copy()
        elif dataset in ("universe_csi500_pit", "universe.csi500_pit"):
            return self._u500.copy()
        elif dataset in ("universe_csi1000_pit", "universe.csi1000_pit"):
            return self._u1000.copy()
        else:
            return pd.DataFrame()
        if request.stock_codes:
            df = df.loc[df["stock_code"].isin(request.stock_codes)]
        if request.start:
            df = df.loc[df["trade_date"] >= request.start]
        if request.end:
            df = df.loc[df["trade_date"] <= request.end]
        return df.copy()

    def universe_history(self, pool: str, start: str, end: str | None = None) -> pd.DataFrame:
        del start, end
        if pool == "csi500":
            return self._u500.copy()
        if pool == "csi1000":
            return self._u1000.copy()
        return pd.concat([self._u500, self._u1000], ignore_index=True)

    def known_at(self, datasets: list[str], dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.strftime("%Y-%m-%d") + "T18:00:00+08:00"


def test_l3a_registered_and_card_valid() -> None:
    registry = build_registry(PROJECT_ROOT)
    assert STRATEGY_ID in registry
    spec = registry[STRATEGY_ID]
    assert spec.hold_days == 30
    assert spec.card_path.exists()

    cfg = run_config("l3a_div_roe_trend_research", project_root=PROJECT_ROOT)
    ids = [a.strategy_id for a in cfg.allocations]
    assert STRATEGY_ID in ids
    row = next(a for a in cfg.allocations if a.strategy_id == STRATEGY_ID)
    assert row.allocation == 0.0
    assert row.enabled is True
    assert row.observe_when_zero is True


def test_l3a_factor_math_and_dv_cap_10pct() -> None:
    prov = _SyntheticL3aProvider()
    req = DataRequest.build(start="2024-06-03", end="2025-01-31", stock_codes=prov.codes)
    panel = prov.read("stock_daily", req).merge(
        prov.read("daily_basic", req), on=["stock_code", "trade_date"], how="left"
    )
    fps = compute_l3a_factor_panels(panel)
    assert set(fps.keys()) == {"dv", "ep", "roe", "low_turn20", "str120"}
    # Stock 0 had dv_ttm=15.0 -> must be clipped to 10.0
    assert float(fps["dv"][prov.codes[0]].max()) == 10.0
    # ROE_TTM = pb / pe_ttm = 1.6 / 8.0 = 0.20
    assert abs(float(fps["roe"][prov.codes[0]].iloc[-1]) - 0.20) < 1e-6

    last_day = fps["str120"].index[-1]
    sc = score_l3a_cross_section(fps, last_day, prov.codes)
    assert len(sc) == len(prov.codes)
    # High-quality/dividend/uptrend stocks (0..9) should dominate top ranks
    assert len(set(sc.head(10).index) & set(prov.codes[:10])) >= 8


def test_l3a_industry_20pct_cap_and_weight_conservation() -> None:
    prov = _SyntheticL3aProvider(bank_top=True)
    start = prov.dates[125].strftime("%Y-%m-%d")
    end = prov.dates[-1].strftime("%Y-%m-%d")
    signals, daily = build_l3a_div_roe_trend_buf(
        PROJECT_ROOT, start, end, data_provider=prov, top_n=20, exit_rank=80, max_industry_weight=0.20
    )
    assert not signals.empty
    assert not daily.empty
    ind_map = prov._stock_basic.set_index("stock_code")["industry"].to_dict()

    for dt, grp in signals.groupby("signal_date"):
        assert abs(float(grp["target_weight"].sum()) - 1.0) < 1e-6, f"weights do not sum to 1 on {dt}"
        bank_w = float(grp.loc[grp["stock_code"].map(ind_map) == "银行", "target_weight"].sum())
        assert bank_w <= 0.2001, f"industry cap breached on {dt}: bank_w={bank_w}"


def test_l3a_strict_causality_zero_future_leakage() -> None:
    prov_clean = _SyntheticL3aProvider()
    cutoff = prov_clean.dates[135].strftime("%Y-%m-%d")
    prov_perturbed = _SyntheticL3aProvider(perturb_after=cutoff)
    start = prov_clean.dates[125].strftime("%Y-%m-%d")
    end = prov_clean.dates[-1].strftime("%Y-%m-%d")

    sig_a, _ = build_l3a_div_roe_trend_buf(PROJECT_ROOT, start, end, data_provider=prov_clean)
    sig_b, _ = build_l3a_div_roe_trend_buf(PROJECT_ROOT, start, end, data_provider=prov_perturbed)

    a_pre = sig_a.loc[sig_a["signal_date"] <= cutoff].sort_values(["signal_date", "stock_code"]).reset_index(drop=True)
    b_pre = sig_b.loc[sig_b["signal_date"] <= cutoff].sort_values(["signal_date", "stock_code"]).reset_index(drop=True)
    pd.testing.assert_frame_equal(
        a_pre[["signal_date", "stock_code", "target_weight", "score_raw"]],
        b_pre[["signal_date", "stock_code", "target_weight", "score_raw"]],
    )


def test_local_tushare_daily_basic_passes_dv_ttm(tmp_path: Path) -> None:
    db_dir = tmp_path / "tushare" / "daily_basic"
    db_dir.mkdir(parents=True)
    pd.DataFrame([
        {
            "stock_code": "600000.SH",
            "trade_date": "2025-01-02",
            "pb": 0.6,
            "pe": 6.0,
            "pe_ttm": 5.8,
            "dv_ttm": 5.42,
            "dv_ratio": 5.10,
            "circ_mv": 1000000.0,
            "total_mv": 1000000.0,
            "turnover_rate_f": 0.45,
        }
    ]).to_parquet(db_dir / "all_daily_basic.parquet", index=False)

    provider = LocalTushareProvider(tmp_path)
    out = provider.read("daily_basic", DataRequest.build(start="2025-01-01", end="2025-01-05"))
    assert "dv_ttm" in out.columns
    assert abs(float(out["dv_ttm"].iloc[0]) - 5.42) < 1e-6


def test_review_calendar_tranches_and_restore_from_anchor():
    from short_alpha_admission_extensions.research.paper_review.candidate import build_candidate
    from short_alpha_admission_extensions.strategies.review_calendar import ReviewCalendar

    class ReviewProvider(_SyntheticL3aProvider):
        def read(self, dataset, request):
            if dataset == "industry_pit":
                return self._stock_basic.rename(columns={"industry": "industry_l2"}).assign(
                    trade_date=self.dates[120]
                )
            return super().read(dataset, request)

    prov = ReviewProvider()
    cal = ReviewCalendar(prov.dates, prov.dates[125])
    signals, _, params = build_candidate(PROJECT_ROOT, STRATEGY_ID, prov, cal, prov.dates[-1])
    assert params["n_tranches"] == 3 and params["rebal_step"] == 10
    assert list(pd.to_datetime(signals.signal_date.unique())) == list(prov.dates[125::10])
    assert signals.tranche_divisor.eq(3).all()
    prefix, _, _ = build_candidate(PROJECT_ROOT, STRATEGY_ID, prov, cal, prov.dates[146])
    columns = ["stock_code", "signal_date", "target_weight"]
    pd.testing.assert_frame_equal(
        signals.loc[signals.signal_date <= prov.dates[146], columns].reset_index(drop=True),
        prefix[columns].reset_index(drop=True),
    )

    # Identical underlying data at two window lengths must preserve the
    # selection buffer, basket weights and execution dates after warm-up.
    long = ReviewProvider(n_days=291)
    cal = ReviewCalendar(long.dates, long.dates[250])
    full, _, _ = build_candidate(PROJECT_ROOT, STRATEGY_ID, long, cal, long.dates[-1])
    for frame in (long._stock_daily, long._daily_basic):
        frame.drop(frame.index[frame.trade_date < str(long.dates[5].date())], inplace=True)
    short, _, _ = build_candidate(PROJECT_ROOT, STRATEGY_ID, long, cal, long.dates[-1])
    assert not full.empty
    pd.testing.assert_frame_equal(full[columns], short[columns])


def test_isolated_trend_candidate_requires_both_pit_pools():
    import pytest
    from short_alpha_admission_extensions.research.paper_review.candidate import build_candidate
    from short_alpha_admission_extensions.research.paper_review.evidence import TREND
    from short_alpha_admission_extensions.strategies.review_calendar import ReviewCalendar

    class TrendProvider(_SyntheticL3aProvider):
        missing = False

        def universe_history(self, pool, start, end=None):
            assert pool in ("csi300", "csi500")
            if self.missing and pool == "csi300":
                return pd.DataFrame()
            codes = self.codes[:16] if pool == "csi300" else self.codes[16:32]
            return pd.concat([pd.DataFrame({"snapshot_date": date, "stock_code": codes})
                              for date in self.dates[::15]])

        def read(self, dataset, request):
            if dataset == "industry_pit":
                return self._stock_daily[["trade_date", "stock_code"]].assign(
                    industry_l2=self._stock_daily.stock_code.map(
                        self._stock_basic.set_index("stock_code").industry
                    )
                )
            frame = super().read(dataset, request)
            if dataset == "stock_daily":
                frame["amount_cny"] *= 10
            return frame

    prov = TrendProvider()
    cal = ReviewCalendar(prov.dates, prov.dates[125])
    signals, _, _ = build_candidate(PROJECT_ROOT, TREND, prov, cal, prov.dates[-1])
    assert not signals.empty
    assert set(signals.stock_code) <= set(prov.codes[:32])
    prov.missing = True
    with pytest.raises(ValueError, match="missing index membership"):
        build_candidate(PROJECT_ROOT, TREND, prov, cal, prov.dates[-1])
