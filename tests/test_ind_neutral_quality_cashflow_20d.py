from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import validate_signals
from short_alpha_admission.plugins.configs import run_config
from short_alpha_admission.plugins.registry import resolve_registry
from short_alpha_admission_extensions.strategies.ind_neutral_quality_cashflow_20d import (
    build_ind_neutral_quality_cashflow_20d,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SID = "ind_neutral_quality_cashflow_20d_v1"


class _SyntheticQualityProvider:
    def __init__(self) -> None:
        rng = np.random.default_rng(7)
        dates = pd.bdate_range("2025-01-02", periods=150)
        industries = ["银行", "医药生物", "机械设备", "汽车", "交通运输", "公用事业", "通信"]
        stock_rows, basic_rows, ind_rows, fina_rows = [], [], [], []
        pub = pd.Timestamp("2024-06-30")
        for idx in range(40):
            code = f"sh.{600100 + idx:06d}"
            ind = industries[idx % len(industries)]
            price = 12.0 + idx * 0.2
            for d_i, dt in enumerate(dates):
                ret = rng.normal(0.0004, 0.012)
                price = max(4.0, price * (1.0 + ret))
                stock_rows.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "close": price,
                    "amount_cny": 180_000_000.0 + idx * 2_000_000.0,
                })
                basic_rows.append({
                    "stock_code": code,
                    "trade_date": dt,
                    "pe_ttm": 10.0 + (idx % 6),
                    "pb": 1.0 + (idx % 5) * 0.2,
                })
                if d_i == 0:
                    ind_rows.append({"stock_code": code, "trade_date": dt, "industry_l2": ind})
            fina_rows.append({
                "stock_code": code,
                "pub_date": pub,
                "roe_waa": 0.08 + (idx % 10) * 0.01,
                "roa": 0.05 + (idx % 8) * 0.008,
                "ocf_to_profit": 1.2 + (idx % 5) * 0.05,
                "ocfps": 0.5 + (idx % 4) * 0.1,
                "debt_to_assets": 0.35 + (idx % 6) * 0.02,
            })
        self._stock = pd.DataFrame(stock_rows)
        self._basic = pd.DataFrame(basic_rows)
        self._ind = pd.DataFrame(ind_rows)
        self._fina = pd.DataFrame(fina_rows)

    def read(self, dataset_id: str, request):
        mapping = {
            "stock_daily": self._stock,
            "daily_basic": self._basic,
            "industry_pit": self._ind,
            "fina_indicator": self._fina,
        }
        if dataset_id not in mapping:
            raise KeyError(dataset_id)
        out = mapping[dataset_id].copy()
        if request.start:
            out = out[out["trade_date"] >= pd.Timestamp(request.start)] if "trade_date" in out.columns else out
        if getattr(request, "end", None):
            end = request.end
            if end and "trade_date" in out.columns:
                out = out[out["trade_date"] <= pd.Timestamp(end)]
        if getattr(request, "stock_codes", None) and "stock_code" in out.columns:
            out = out[out["stock_code"].isin(set(request.stock_codes))].copy()
        return out.reset_index(drop=True)

    def known_at(self, _sources, dates: pd.Series) -> pd.Series:
        return pd.to_datetime(dates).dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=16)


def test_ind_neutral_quality_cashflow_registered_in_live_shadow() -> None:
    cfg = run_config("live_low_turnover_v1", project_root=PROJECT_ROOT)
    by_id = {a.strategy_id: a for a in cfg.allocations}
    assert SID in by_id
    assert by_id[SID].allocation == 0.0
    assert by_id[SID].observe_when_zero is True
    specs = resolve_registry(PROJECT_ROOT, [SID])
    assert specs[0].strategy_id == SID
    assert specs[0].hold_days == 20


def test_build_ind_neutral_quality_cashflow_signals_validate() -> None:
    provider = _SyntheticQualityProvider()
    signals, daily = build_ind_neutral_quality_cashflow_20d(
        PROJECT_ROOT,
        "2025-03-01",
        "2025-06-15",
        data_provider=provider,
    )
    assert not signals.empty
    assert signals["strategy_id"].eq(SID).all()
    assert (signals.groupby("signal_date")["target_weight"].transform("sum") - 1.0).abs().max() < 1e-6
    industries_per_day = signals.groupby("signal_date")["stock_code"].count()
    assert industries_per_day.max() <= 30
    validate_signals(signals)
    assert not daily.empty