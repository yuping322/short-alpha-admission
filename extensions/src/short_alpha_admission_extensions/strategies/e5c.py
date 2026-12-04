"""E5c strategy — embedded factor computation (方向五：数据基建).

Computes gate/alpha factors directly from daily OHLCV data,
removing dependency on the analysis_v2 factor cache.

Supports multiple variant configurations (方向一：因子配方微调):

    e5c           — Default: double gate (mom_ic + mtrend_lowvol) + 20d Sharpe alpha
    e2_gate       — mom_ic + lowvol_ic + vol_ic
    e6_gate       — iv_lowvol_50 + mtrend_lowvol
    a_plus        — Default gate + A+ alpha: pb_inv, vwap_ratio, turnover_reverse
    weight_equal  — 1/3 equal weight across gate+alpha base factors
    weight_50_25_25 — Gate 50%/alpha 25%/extra 25% (A+ extra factors)

Regime-aware gating (方向二) and industry neutralisation are wired but
optional — they require ``variant`` and ``regime`` to be plumbed from the runner.

Execution parameters (方向三) are controlled through the registry entry in
``registry.py`` and the selected packaged profile.
"""

from __future__ import annotations
import warnings

from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import zscore
from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider
from short_alpha_admission.contracts.signals import normalise_signals
from .tradable_universe import TradableUniversePolicy, apply_tradable_universe
from .small_cap_universe import apply_universe_history, load_universe
from .factor_utils import attach_complete_industry, merge_required_features
from .strategy_utils import calendar_lookback_date

# ── Constants ──────────────────────────────────────────────────────────────

_WARMUP_LOOKBACK = 400  # calendar days of lookback for factor warmup and 60d/250d windows

# Factor-computation windows in trading days
_MOM_WINDOW = 20
_VOL_WINDOW = 20
_TREND_WINDOW = 20
_SHARPE_WINDOW = 20

# ── Variant configurations (方向一) ─────────────────────────────────────────

VARIANTS: dict[str, dict] = {
    # ── Original variants (committed) ──
    "e5c": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Default: double gate + 20d Sharpe alpha",
    },
    "e2_gate": {
        "gate_factors": ["factor_basis_mom_ic", "factor_lowvol_ic", "factor_vol_ic"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E2 gate: mom_ic + lowvol_ic + vol_ic",
    },
    "e2_clean": {
        "gate_factors": ["factor_basis_mom_ic", "factor_lowvol_ic"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E2 clean: mom_ic + lowvol_ic only (removes vol_ic=-lowvol_ic cancellation)",
    },
    "e6_gate": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E6 gate: iv_lowvol_50 + mtrend_lowvol",
    },
    "a_plus": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "Default gate + A+ alpha: pb_inv, vwap_ratio, turnover_reverse",
    },
    "weight_equal": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 1.0 / 3.0,
        "alpha_weight": 2.0 / 3.0,
        "extra_weight": 0.0,
        "description": "1/3 equal weight across mom_ic, mtrend_lowvol, ic_sma20",
    },
    "weight_50_25_25": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": ["pb_inv", "vwap_ratio", "turnover_reverse"],
        "gate_weight": 0.50,
        "alpha_weight": 0.25,
        "extra_weight": 0.25,
        "description": "Gate 50%/alpha 25%/extra 25% (A+ factors)",
    },
    "industry_neutral": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Baseline with within-industry z-score normalisation",
    },
    # ── S2 / Momentum gate variants ──
    "s2_multisource": {
        "gate_factors": ["factor_mom_10", "factor_high_pct_52w", "factor_basis_mom_ic"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "S2 multisource: 3 momentum signals (10d,52w,20d) + 20d Sharpe alpha",
    },
    "e5c_s2_hybrid": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol", "factor_mom_10", "factor_high_pct_52w"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E5c+S2 gate: mom_ic + mtrend_lowvol + 10d_mom + 52w_pct",
    },
    "s2_value_gate": {
        "gate_factors": ["factor_mom_10", "factor_high_pct_52w"],
        "alpha_factors": ["pb_inv", "ps_inv", "pe_inv", "factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "S2 gate + value alpha (pb/ps/pe) + Sharpe alpha",
    },
    # ── E6 weight variants ──
    "e6_gate_60_40": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.60,
        "alpha_weight": 0.40,
        "extra_weight": 0.0,
        "description": "E6 gate 60%/alpha 40%",
    },
    "e6_gate_40_60": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "E6 gate 40%/alpha 60%",
    },
    "e6_plus_extra": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": ["pb_inv", "vwap_ratio", "turnover_reverse", "ps_inv", "pe_inv"],
        "gate_weight": 0.40,
        "alpha_weight": 0.30,
        "extra_weight": 0.30,
        "description": "E6 gate + A+ extra (pb, vwap, turnover, ps, pe)",
    },
    "e6_s4_hybrid": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "gate_weight": 0.40,
        "alpha_weight": 0.40,
        "extra_weight": 0.20,
        "description": "E6 gate + S2 momentum + value extra",
    },
    # ── E6 new variants (方向一: 2026-07-15) ──
    "e6_gate_70_30": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.70,
        "alpha_weight": 0.30,
        "extra_weight": 0.0,
        "description": "E6 gate 70%/alpha 30%: higher conviction gating",
    },
    "e6_alpha_boost": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E6 gate + enhanced alpha: pb_inv, vwap_ratio, turnover_reverse",
    },
    "e6_momentum_blend": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol", "factor_mom_10", "factor_high_pct_52w"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "E6 gate + momentum: gate includes mom_10 + 52w_pct, alpha unchanged",    },

    # ── Turnover + VWAP variant (方向一: 量缩反转) ──
    "e5c_turnover_contraction": {
        "gate_factors": ["factor_basis_mtrend_lowvol", "vwap_ratio"],
        "alpha_factors": ["turnover_reverse", "factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Turnover contraction + VWAP attraction: declining turnover + positive trend",
    },

    # ── Value + Momentum variant (方向一: 价值动量) ──
    "e5c_value_momentum": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Value gate filters cheap stocks, momentum alpha picks upside",
    },

    # ── Pure Low-Vol variant (方向一: 纯粹低波) ──
    "e5c_lowvol_pure": {
        "gate_factors": ["factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.60,
        "alpha_weight": 0.40,
        "extra_weight": 0.0,
        "description": "Pure low-vol gate (no momentum exposure), defensive",
    },

    # ── Max Alpha variant (方向一: 全因子增强) ──
    "e5c_all_season": {
        "gate_factors": ["factor_iv_lowvol_50", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "Max alpha variant: E6 gate + all verified A+/S2 factors combined",
    },

    # ── Value gate variants ──
    "value_gate": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Value gate: pb_inv + ps_inv + pe_inv + Sharpe alpha",
    },
    "value_gate_40_60": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "Value gate 40%/alpha 60%",
    },
    "value_gate_80_20": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.80,
        "alpha_weight": 0.20,
        "extra_weight": 0.0,
        "description": "Value gate 80%/alpha 20%",
    },
    "value_gate_pe_inv": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20", "pe_inv"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Value gate + pe_inv boosted (gate + alpha tiers)",
    },
    "value_plus": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "Default gate + value alpha: pb, ps, pe, vwap, turnover",
    },
    "value_plus_pure": {
        "gate_factors": [],
        "alpha_factors": ["pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.0,
        "alpha_weight": 1.0,
        "extra_weight": 0.0,
        "description": "Pure value (no momentum gate): pb, ps, pe, vwap, turnover",
    },
    "value_momentum_gate": {
        "gate_factors": ["factor_basis_mom_ic", "pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Momentum + value gate: mom_ic + pb/ps/pe + Sharpe alpha",
    },
    "value_defensive": {
        "gate_factors": ["factor_basis_mtrend_lowvol", "pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.60,
        "alpha_weight": 0.40,
        "extra_weight": 0.0,
        "description": "Defensive: lowvol + value gate, reduced alpha weight",
    },
    "value_triple_gate": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv", "factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.60,
        "alpha_weight": 0.40,
        "extra_weight": 0.0,
        "description": "Triple gate: value (pb/ps/pe) + momentum + lowvol",
    },
    "value_vwap_gate": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv", "vwap_ratio"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Value + VWAP gate: pb/ps/pe + vwap ratio + Sharpe alpha",
    },
    "value_heavy": {
        "gate_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["pb_inv", "ps_inv", "pe_inv", "factor_basis_ic_sma20"],
        "extra_factors": ["vwap_ratio", "turnover_reverse"],
        "gate_weight": 0.50,
        "alpha_weight": 0.30,
        "extra_weight": 0.20,
        "description": "Heavy value: value factors in all tiers",
    },
    "value_trend_hybrid": {
        "gate_factors": ["factor_basis_mtrend_lowvol", "pb_inv", "ps_inv", "pe_inv"],
        "alpha_factors": ["factor_basis_ic_sma20", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": ["vwap_ratio", "turnover_reverse"],
        "gate_weight": 0.40,
        "alpha_weight": 0.40,
        "extra_weight": 0.20,
        "description": "Value+trend hybrid: lowvol+value gate + S2 alpha + vwap/turnover",
    },
    # ── Other gate variants ──
    "vwap_momentum": {
        "gate_factors": ["vwap_ratio", "factor_basis_mom_ic"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "VWAP + momentum gate + Sharpe alpha",
    },
    "mom_lowvol_defensive": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": ["pb_inv", "turnover_reverse"],
        "gate_weight": 0.50,
        "alpha_weight": 0.30,
        "extra_weight": 0.20,
        "description": "Defensive: mom+lowvol gate + pb_inv + turnover_reverse extra",
    },
    "s4_value_trend": {
        "gate_factors": ["factor_basis_mtrend_lowvol", "factor_basis_mom_ic"],
        "alpha_factors": ["factor_basis_ic_sma20", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": ["pb_inv", "ps_inv", "pe_inv"],
        "gate_weight": 0.40,
        "alpha_weight": 0.40,
        "extra_weight": 0.20,
        "description": "S4: trend+momentum gate + S2 alpha + value extra (pb/ps/pe)",
    },
    "alpha_blend": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.30,
        "alpha_weight": 0.70,
        "extra_weight": 0.0,
        "description": "Alpha blend: light gate (30%) + all alpha factors (70%)",
    },
    "s4_boosted": {
        "gate_factors": ["factor_basis_mtrend_lowvol", "factor_basis_mom_ic"],
        "alpha_factors": ["factor_basis_ic_sma20", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": [],
        "gate_weight": 0.30,
        "alpha_weight": 0.70,
        "extra_weight": 0.0,
        "description": "S4 boosted: lowvol gate only (30%) + 4 alpha factors (70%)",
    },
    "alpha_concentrated": {
        "gate_factors": [],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse", "factor_mom_10", "factor_high_pct_52w"],
        "extra_factors": [],
        "gate_weight": 0.0,
        "alpha_weight": 1.0,
        "extra_weight": 0.0,
        "description": "Alpha concentrated: no gate, all 8 factors as alpha",
    },
    "a_plus_ps": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20", "pb_inv", "ps_inv", "pe_inv", "vwap_ratio", "turnover_reverse"],
        "extra_factors": [],
        "gate_weight": 0.40,
        "alpha_weight": 0.60,
        "extra_weight": 0.0,
        "description": "A+ with ps_inv and pe_inv: default gate + all value alpha factors",
    },
    "industry_gate_only": {
        "gate_factors": ["factor_basis_mom_ic", "factor_basis_mtrend_lowvol"],
        "alpha_factors": ["factor_basis_ic_sma20"],
        "extra_factors": [],
        "gate_weight": 0.50,
        "alpha_weight": 0.50,
        "extra_weight": 0.0,
        "description": "Industry gate-only: only gate factors get industry z-score",
    },
}



# ── Helpers ────────────────────────────────────────────────────────────────


_DAILY_BASIC_FACTOR_COLUMNS = {
    "pb_inv": "pb",
    "ps_inv": "ps",
    "pe_inv": "pe",
    "turnover_reverse": "turnover_rate_f_pct",
}


def _required_daily_basic_columns(variant_ids: set[str]) -> list[str]:
    factor_names: set[str] = set()
    for variant_id in variant_ids:
        cfg = VARIANTS.get(variant_id)
        if cfg is None:
            raise ValueError(f"Unknown variant {variant_id!r}. Options: {sorted(VARIANTS)}")
        factor_names.update(cfg["gate_factors"])
        factor_names.update(cfg["alpha_factors"])
        factor_names.update(cfg["extra_factors"])
    return sorted(
        raw_column
        for factor_name, raw_column in _DAILY_BASIC_FACTOR_COLUMNS.items()
        if factor_name in factor_names
    )


def _load_raw_data(
    data_provider: MarketDataProvider,
    start: str,
    end: str | None,
    *,
    required_basic_columns: list[str],
) -> pd.DataFrame:
    """Load daily OHLCV and fundamentals with warmup lookback.

    Returns a sorted DataFrame with columns from ``stock_daily`` and
    ``daily_basic`` for the period [warmup_start, end].
    """
    lb_start = calendar_lookback_date(start, _WARMUP_LOOKBACK)
    # E5c used to rank the entire local cache while health gates validated
    # CSI1000.  Read the declared PIT universe from the outset instead.
    codes, _ = load_universe(data_provider, "csi1000", lb_start, end)
    request = DataRequest.build(start=lb_start, end=end, stock_codes=codes)

    daily = data_provider.read("stock_daily", request)
    if daily.empty:
        return pd.DataFrame()

    if required_basic_columns:
        basic = data_provider.read("daily_basic", request)
        daily = merge_required_features(
            daily,
            basic,
            required_basic_columns,
            dataset_id="daily_basic",
            coverage="complete_keys",
        )

    return daily.sort_values(["stock_code", "trade_date"])


# ── Embedded factor computation (方向五) ────────────────────────────────────


def _compute_embedded_factors(panel: pd.DataFrame) -> pd.DataFrame:
    """Compute all E5c factors from raw daily data.

    All factors are **PIT-compliant** — they use only trailing data available
    at ``known_at = T_close`` on the signal date.

    Produced columns
    ----------------
    factor_basis_mom_ic         : z-scored 20-day momentum return
    factor_basis_mtrend_lowvol  : avg(z(-hv_20d), z(-|price_vs_ma20|))
    factor_basis_ic_sma20       : z-scored 20-day rolling Sharpe ratio
    pb_inv                      : z-scored ``-pb``            (when available)
    vwap_ratio                  : z-scored ``close/vwap - 1`` (when available)
    turnover_reverse            : z-scored ``-turnover``      (when available)
    factor_lowvol_ic            : alias → mtrend_lowvol       (E2 gate)
    factor_vol_ic               : -mtrend_lowvol              (E2 gate)
    factor_iv_lowvol_50         : alias → mtrend_lowvol       (E6 gate)
    """
    if panel.empty:
        return panel

    p = panel.copy()

    # ─ Daily return ─
    p["daily_ret"] = p.groupby("stock_code")["close"].transform(
        lambda x: x.pct_change(),
    )

    # ─ factor_basis_mom_ic: z-score of 20-day momentum ─
    p["ret_20d"] = p.groupby("stock_code")["close"].transform(
        lambda x: x / x.shift(_MOM_WINDOW) - 1,
    )
    p["factor_basis_mom_ic"] = (
        p.groupby("trade_date", group_keys=False)["ret_20d"]
        .transform(lambda s: zscore(s.fillna(0)))
    )

    # ─ factor_basis_mtrend_lowvol: low vol + mean reversion ─
    p["hv_20d"] = p.groupby("stock_code")["daily_ret"].transform(
        lambda x: x.rolling(_VOL_WINDOW, min_periods=5).std(),
    )
    p["ma_20"] = p.groupby("stock_code")["close"].transform(
        lambda x: x.rolling(_TREND_WINDOW, min_periods=5).mean(),
    )
    p["price_vs_ma20"] = p["close"] / p["ma_20"].replace(0, np.nan) - 1
    p["mtrend_signal"] = -p["price_vs_ma20"].abs()

    p["z_low_vol"] = p.groupby("trade_date", group_keys=False)["hv_20d"].transform(
        lambda s: zscore(-s.fillna(0)),
    )
    p["z_mtrend"] = p.groupby("trade_date", group_keys=False)["mtrend_signal"].transform(
        lambda s: zscore(s.fillna(0)),
    )
    p["factor_basis_mtrend_lowvol"] = (p["z_low_vol"] + p["z_mtrend"]) / 2.0

    # ─ factor_basis_ic_sma20: z-scored 20-day Sharpe ratio ─
    p["ret_mean_20d"] = p.groupby("stock_code")["daily_ret"].transform(
        lambda x: x.rolling(_SHARPE_WINDOW, min_periods=5).mean(),
    )
    p["ret_std_20d"] = p.groupby("stock_code")["daily_ret"].transform(
        lambda x: x.rolling(_SHARPE_WINDOW, min_periods=5).std(),
    )
    p["sharpe_20d"] = p["ret_mean_20d"] / p["ret_std_20d"].replace(0, np.nan)
    p["factor_basis_ic_sma20"] = (
        p.groupby("trade_date", group_keys=False)["sharpe_20d"]
        .transform(lambda s: zscore(s.fillna(0)))
    )

    # ─ A+ factors (方向一) ─
    if "pb" in p.columns:
        p["pb_inv"] = p.groupby("trade_date", group_keys=False)["pb"].transform(
            lambda s: zscore(-s.fillna(0)),
        )

    if "vwap" in p.columns:
        p["vwap_ratio_raw"] = p["close"] / p["vwap"].replace(0, np.nan) - 1
        p["vwap_ratio"] = (
            p.groupby("trade_date", group_keys=False)["vwap_ratio_raw"]
            .transform(lambda s: zscore(s.fillna(0)))
        )

    if "turnover_rate_f_pct" in p.columns:
        p["turnover_reverse"] = (
            p.groupby("trade_date", group_keys=False)["turnover_rate_f_pct"]
            .transform(lambda s: zscore(-s.fillna(0)))
        )

    if "ps" in p.columns:
        p["ps_inv"] = p.groupby("trade_date", group_keys=False)["ps"].transform(
            lambda s: zscore(-s.fillna(0)),
        )

    if "pe" in p.columns:
        p["pe_inv"] = p.groupby("trade_date", group_keys=False)["pe"].transform(
            lambda s: zscore(-s.fillna(0)),
        )


    # ─ S2 / momentum factors (方向一) ─
    # factor_mom_10: z-scored 10-day momentum
    p["ret_10d"] = p.groupby("stock_code")["close"].transform(
        lambda x: x / x.shift(10) - 1,
    )
    p["factor_mom_10"] = (
        p.groupby("trade_date", group_keys=False)["ret_10d"]
        .transform(lambda s: zscore(s.fillna(0)))
    )

    # factor_high_pct_52w: z-scored distance from 52-week high (~250 trading days)
    p["high_52w"] = p.groupby("stock_code")["close"].transform(
        lambda x: x.rolling(250, min_periods=50).max(),
    )
    p["pct_52w"] = p["close"] / p["high_52w"].replace(0, np.nan) - 1
    p["factor_high_pct_52w"] = (
        p.groupby("trade_date", group_keys=False)["pct_52w"]
        .transform(lambda s: zscore(s.fillna(0)))
    )

   # ─ E2/E6 aliases (方向一) ─
    p["factor_lowvol_ic"] = p["factor_basis_mtrend_lowvol"]
    p["factor_vol_ic"] = -p["factor_basis_mtrend_lowvol"]
    p["factor_iv_lowvol_50"] = p["factor_basis_mtrend_lowvol"]

    return p


def _recompute_cross_sectional_factors(panel: pd.DataFrame) -> pd.DataFrame:
    """Re-standardise factors after applying the signal-date PIT universe.

    Rolling inputs deliberately retain each stock's pre-membership history,
    because that history was observable when the stock became eligible.  The
    cross-sectional normalisation, however, must only include securities that
    were members on that exact date; otherwise future entrants change an older
    member's score.
    """
    p = panel.copy()

    def _zscore_by_date(column: str, *, negate: bool = False) -> pd.Series:
        values = -p[column] if negate else p[column]
        return values.groupby(p["trade_date"], group_keys=False).transform(
            lambda series: zscore(series.fillna(0)),
        )

    p["factor_basis_mom_ic"] = _zscore_by_date("ret_20d")
    p["z_low_vol"] = _zscore_by_date("hv_20d", negate=True)
    p["z_mtrend"] = _zscore_by_date("mtrend_signal")
    p["factor_basis_mtrend_lowvol"] = (p["z_low_vol"] + p["z_mtrend"]) / 2.0
    p["factor_basis_ic_sma20"] = _zscore_by_date("sharpe_20d")
    if "pb" in p:
        p["pb_inv"] = _zscore_by_date("pb", negate=True)
    if "vwap_ratio_raw" in p:
        p["vwap_ratio"] = _zscore_by_date("vwap_ratio_raw")
    if "turnover_rate_f_pct" in p:
        p["turnover_reverse"] = _zscore_by_date("turnover_rate_f_pct", negate=True)
    if "ps" in p:
        p["ps_inv"] = _zscore_by_date("ps", negate=True)
    if "pe" in p:
        p["pe_inv"] = _zscore_by_date("pe", negate=True)
    p["factor_mom_10"] = _zscore_by_date("ret_10d")
    p["factor_high_pct_52w"] = _zscore_by_date("pct_52w")
    p["factor_lowvol_ic"] = p["factor_basis_mtrend_lowvol"]
    p["factor_vol_ic"] = -p["factor_basis_mtrend_lowvol"]
    p["factor_iv_lowvol_50"] = p["factor_basis_mtrend_lowvol"]
    return p


# ── Scoring ────────────────────────────────────────────────────────────────


def _zscore_factor_by_date(panel: pd.DataFrame, column: str) -> pd.Series:
    return panel.groupby("trade_date", group_keys=False)[column].transform(
        lambda series: zscore(series.fillna(0)),
    )


def _apply_variant_scoring(panel: pd.DataFrame, variant: str) -> pd.Series:
    """Compute composite score from gate / alpha / extra factors."""
    cfg = VARIANTS.get(variant)
    if cfg is None:
        raise ValueError(f"Unknown variant {variant!r}. Options: {sorted(VARIANTS)}")
    if panel.empty:
        return pd.Series(dtype=float, index=panel.index)

    required = [*cfg["gate_factors"], *cfg["alpha_factors"], *cfg["extra_factors"]]
    missing = sorted(set(required).difference(panel.columns))
    if missing:
        raise ValueError(f"variant {variant!r} requires factor columns: {missing}")

    # Gate score
    gate_factors = cfg["gate_factors"]
    gate_score = (
        pd.concat([_zscore_factor_by_date(panel, f) for f in gate_factors], axis=1).mean(axis=1)
        if gate_factors else pd.Series(0.0, index=panel.index)
    )

    # Alpha score
    alpha_factors = cfg["alpha_factors"]
    alpha_score = (
        pd.concat([_zscore_factor_by_date(panel, f) for f in alpha_factors], axis=1).mean(axis=1)
        if alpha_factors else pd.Series(0.0, index=panel.index)
    )

    # Extra score
    extra_factors = cfg["extra_factors"]
    extra_score = (
        pd.concat([_zscore_factor_by_date(panel, f) for f in extra_factors], axis=1).mean(axis=1)
        if extra_factors else pd.Series(0.0, index=panel.index)
    )

    return (cfg["gate_weight"] * gate_score
            + cfg["alpha_weight"] * alpha_score
            + cfg["extra_weight"] * extra_score)


# ── Industry neutralisation (方向二) ────────────────────────────────────────


def _industry_neutralise(panel: pd.DataFrame,
                         industry_col: str = "industry_l2",
                         columns: list[str] | None = None) -> pd.DataFrame:
    """Within-industry z-score for factor columns.

    Requires an ``industry_l2`` column loaded from ``industry_pit``.
    If ``columns`` is provided, only those columns are neutralised; otherwise
    all ``factor_``-prefixed columns are neutralised.
    """
    if industry_col not in panel.columns:
        raise ValueError(f"industry neutralisation requires {industry_col}")

    factor_cols = columns if columns is not None else [c for c in panel.columns if c.startswith("factor_")]
    if not factor_cols:
        return panel

    result = panel.copy()
    group_cols: list[str] | str = ["trade_date", industry_col] if "trade_date" in result.columns else industry_col
    # Within each trade_date and industry group, z-score the raw factor values
    # cross-sectionally without leaking future dates.
    for col in factor_cols:
        result.loc[:, col] = result.groupby(group_cols, group_keys=False)[col].transform(
            lambda s: zscore(s.fillna(0)),
        )
    return result


# ── Main entry point ───────────────────────────────────────────────────────


def build_e5c(
    root: Path, start: str, end: str | None, top_pct: float = 0.25,
    hold_days: int = 10, *,
    data_provider: MarketDataProvider,
    variant: str = "e5c",
    top_n: int | None = None,
    capacity_adaptation: bool = False,
    enforce_industry: bool = False,
   regime_map: dict[str, str] | None = None,
   regime: str | None = None,
    evaluation_mode: str = "factor_research",
    tradable_policy: TradableUniversePolicy | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """E5c strategy with embedded factor computation.

    Parameters
    ----------
    variant : str
        Factor configuration from :data:`VARIANTS`.
    regime : str | None
        Current market regime (``RISK_ON`` / ``STRESS`` / ``NEUTRAL_ROTATION``).
        When provided, adjusts the variant dynamically:

        * ``RISK_ON``          → normal operation (default ``e5c`` variant)
        * ``STRESS``           → switches to ``e6_gate`` (risk temperature)
        * ``NEUTRAL_ROTATION`` → switches to ``a_plus`` (broader alpha)

    Returns
    -------
    signals : pd.DataFrame
        Normalised signal board ready for the execution layer.
    observations : pd.DataFrame
        Daily-aggregated diagnostics.
    """
    # ─ Dynamic variant selection by regime (方向二) ─
    # Defer variant resolution when regime isn't provided explicitly:
    # we need panel data to auto-detect the regime first.
    auto_regime_history = False
    if variant == "e5c" and regime is None and regime_map is None:
        resolved_variant = None  # resolved after panel load + regime detection
    else:
        resolved_variant = _resolve_regime_variant(variant, regime)

    if evaluation_mode not in {"factor_research", "standalone_execution", "portfolio_candidate"}:
        raise ValueError("unsupported E5c evaluation_mode")
    if resolved_variant is None or regime_map is not None:
        possible_variants = {*_REGIME_VARIANT_MAP.values(), "e5c"}
    else:
        possible_variants = {resolved_variant}
    required_basic_columns = _required_daily_basic_columns(possible_variants)
    panel = _load_raw_data(
        data_provider,
        start,
        end,
        required_basic_columns=required_basic_columns,
    )
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = _compute_embedded_factors(panel)

    # The input request uses the union of PIT members for efficient loading,
    # but selection/ranking must still be restricted to the membership known
    # on each individual signal date.  Otherwise a later index entrant leaks
    # into an earlier research cross-section.
    _, universe_history = load_universe(
        data_provider, "csi1000", calendar_lookback_date(start, _WARMUP_LOOKBACK), end,
    )
    panel = apply_universe_history(panel, universe_history)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()
    panel = _recompute_cross_sectional_factors(panel)

    eligibility_audit = pd.DataFrame()
    if evaluation_mode != "factor_research":
        # Ranking and execution must agree on the signal-date eligible pool.
        # Research stays cross-sectional by design and never emits orders.
        policy = tradable_policy or TradableUniversePolicy()
        eligibility_start = calendar_lookback_date(start, _WARMUP_LOOKBACK)
        panel, eligibility_audit = apply_tradable_universe(
            panel, data_provider, eligibility_start, end, policy=policy,
        )
        if panel.empty:
            return pd.DataFrame(), pd.DataFrame()

    # ─ Auto-detect regime without using future observations ─
    # A historical panel must be routed independently on every signal date.
    # Detecting once from the terminal row would leak the final market state
    # backwards through the complete backtest.
    if resolved_variant is None:
        regime_map = detect_regime_history(panel)
        resolved_variant = "e5c"
        auto_regime_history = True

    if capacity_adaptation:
        if "amount_cny" not in panel.columns:
            raise ValueError("capacity adaptation requires stock_daily.amount_cny")
        panel["trailing_avg_amount_20d"] = panel.groupby("stock_code")[
            "amount_cny"
        ].transform(lambda x: x.rolling(20, min_periods=5).mean())

    # Limit to signal dates (warmup data is discarded)
    start_dt = pd.Timestamp(start)
    panel = panel[panel["trade_date"] >= start_dt].copy()
    if capacity_adaptation:
        # A newly listed name can be in the PIT universe before it accumulates
        # the minimum five observations required by the liquidity estimate.
        # Fail that name closed before ranking; one ineligible candidate must
        # not abort the otherwise evidenced strategy cross-section.
        panel = panel.loc[panel["trailing_avg_amount_20d"].notna()].copy()
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Industry neutralisation (方向二) — factor-level within-industry z-score.
    # Only signal-date rows require membership; warmup observations are not
    # candidates and must not turn sparse historical membership into a false
    # coverage failure.
    if resolved_variant == "industry_neutral" or enforce_industry:
        panel = _load_industry(panel, data_provider, start, end)
        panel = _industry_neutralise(panel)

    if regime_map is not None:
        # Per-date variant scoring based on regime_map
        all_scores = []
        for date in sorted(panel["trade_date"].unique()):
            date_str = str(date.date())
            if date_str in regime_map:
                date_variant = _resolve_regime_variant("e5c", regime_map[date_str])
            else:
                date_variant = "e5c"
            mask = panel["trade_date"] == date
            date_panel = panel[mask].copy()
            # Regime-aware scoring with per-date regime override
            date_regime = regime_map.get(date_str)  # None if date not in map
            date_panel["score"] = _apply_variant_scoring_with_regime(date_panel, date_variant, date_regime)
            date_panel["date_variant"] = date_variant
            all_scores.append(date_panel)
        if all_scores:
            panel = pd.concat(all_scores).sort_index()
        else:
            panel[["score", "date_variant"]] = [0.0, "e5c"]
    else:
        # Use regime-aware weights when regime is known, else default
        if regime is not None and regime_map is None:
            panel["score"] = _apply_variant_scoring_with_regime(panel, resolved_variant, regime)
        else:
            panel["score"] = _apply_variant_scoring(panel, resolved_variant)
        panel["date_variant"] = resolved_variant

    if top_n is not None and top_n <= 0:
        raise ValueError("top_n must be positive when provided")

    # Rank and select. The percentile form remains available for research;
    # the frozen forward book uses a fixed Top-N so daily tranches can meet
    # A-share board-lot sizing.
    panel["rank_pct"] = panel.groupby("trade_date")["score"].rank(pct=True)
    if top_n is None:
        selected = panel[panel["rank_pct"].ge(1 - top_pct)].copy()
    else:
        selected = (
            panel.sort_values(["trade_date", "score", "stock_code"], ascending=[True, False, True])
            .groupby("trade_date", group_keys=False)
            .head(top_n)
            .copy()
        )
    if selected.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Equal-weight within each date
    selected["target_weight"] = (
        1.0 / selected.groupby("trade_date")["stock_code"].transform("count")
    )

    # Capacity adaptation (方向三)
    if capacity_adaptation:
        selected = _apply_capacity_adaptation(selected)

    # Industry constraints (方向三)
    if enforce_industry:
        selected = _enforce_industry_constraints(selected)

   # PIT: factors use trailing data → known at T_close
    source_ids = ["stock_daily"]
    if required_basic_columns:
        source_ids.append("daily_basic")
    selected["known_at"] = data_provider.known_at(source_ids, selected["trade_date"])

    # Normalise to signal board
    artifact = f"embedded_e5c_v2_variant_{resolved_variant}"
    signals = normalise_signals(
        selected.rename(columns={"trade_date": "signal_date"}),
        "e5c", "d10_v1", hold_days, "core",
        "embedded_factor_computation", artifact,
    )
    # Remove internal tracking columns that leaked through normalization.
    # score / rank_pct are required by validate_signals (SIGNAL_COLUMNS contract),
    # so keep them. amount / trailing_avg_amount_20d are internal diagnostics
    # not part of the signal-board contract and can be dropped.
    for _col in ("amount", "trailing_avg_amount_20d"):
        if _col in signals.columns:
            signals.pop(_col)
    signals["beta_tag"] = "mom_ic+mtrend_lowvol"
    signals["alpha_tag"] = "ic_sma20"
    # Override with the actual resolved variant. Automatic historical routing
    # is date-specific, so every signal carries its own regime and variant.
    if regime_map is not None:
        date_strs = signals["signal_date"].dt.strftime("%Y-%m-%d")
        mapped_regime = date_strs.map(regime_map)
        date_variant = mapped_regime.map(
            lambda value: _resolve_regime_variant("e5c", value) if pd.notna(value) else "e5c"
        )
        signals["regime"] = mapped_regime.fillna("UNMAPPED")
        signals["e5c_date_variant"] = date_variant
        signals["e5c_variant"] = date_variant if auto_regime_history else "per_date"
        signals["beta_tag"] = date_variant
        signals["alpha_tag"] = date_variant
    elif resolved_variant != "e5c":
        signals["beta_tag"] = resolved_variant
        signals["alpha_tag"] = resolved_variant
    signals["capacity_tag"] = "medium"
    signals["evaluation_mode"] = evaluation_mode
    if evaluation_mode != "factor_research":
        signals["tradable_universe_policy"] = (tradable_policy or TradableUniversePolicy()).policy_id
        signals["eligibility_reason"] = "eligible"
    if regime_map is None:
        signals["e5c_variant"] = resolved_variant
    if regime_map is None and regime:
        signals["regime"] = regime
    elif regime_map is None and variant == "e5c":
        regime_detected = detect_regime(panel)
        signals["regime"] = regime_detected

    # Observations
    daily = selected.groupby("trade_date").agg(
        n_names=("stock_code", "nunique"),
        variant=("date_variant", "first"),
    ).reset_index()
    daily["strategy_id"] = "e5c"
    daily["strategy_version"] = "d10_v1"
    daily["source_quality"] = "embedded_factor_computation"
    daily["evaluation_mode"] = evaluation_mode
    if not eligibility_audit.empty:
        eligible_counts = eligibility_audit.groupby("trade_date", as_index=False).agg(
            eligible_universe_count=("eligible", "sum"),
            rejected_universe_count=("eligible", lambda values: int((~values.astype(bool)).sum())),
        )
        daily = daily.merge(eligible_counts, on="trade_date", how="left", validate="one_to_one")

    return signals, daily


_REGIME_VARIANT_MAP: dict[str, str] = {
    # ═══════════════════════════════════════════════════════════════
    # Evidence base: V3 variant comparison (127 rows across D3/D5/D10).
    # D10 pre-cost T+1 LS returns are used as primary ranking metric.
    # Caveat: value_heavy/value_plus_pure rely on daily_basic (pb/ps/pe)
    # which are T+1 after close; E6 family uses OHLCV fresh at T_close.
    # Update schedule: re-evaluate after cost-adjusted top-5 comparison.
    # ═══════════════════════════════════════════════════════════════
    "RISK_ON": "e6_alpha_boost",
    # RISK_ON: strong positive trend, normal dispersion.
    # e6_alpha_boost (D10 Sharpe 1.10, cost-adj 2025H1 Sharpe 3.15).
    # OHLCV fresh → preferred over value_heavy (3.74 but daily_basic lag).
    # Decision: keep current. Daily_basic staleness untested in this regime.

    "RISK_ON_DIFFUSION": "a_plus",
    # RISK_ON_DIFFUSION: positive trend, low dispersion (stocks move together).
    # Low dispersion → momentum signals are weaker; broader alpha needed.
    # a_plus (D10 Sharpe 1.92) has A+ alpha (pb_inv, vwap_ratio, turn_rev).
    # e6_alpha_boost (1.10) is narrower. Change to a_plus for diffusion.

    "RISK_ON_CONCENTRATED": "value_heavy",
    # RISK_ON_CONCENTRATED: strong trend + high dispersion (leaders pull away).
    # value_heavy (D10 Sharpe 3.74, total_ls 10.05%) — strongest variant overall.
    # T+1 daily_basic lag is less damaging in concentrated uptrends because
    # cheap stocks yesterday are still relatively cheap today.
    # Extra tier (vwap_ratio, turnover_reverse) uses OHLCV → partial freshness.
    # Risk: T+1 lag in daily_basic during a sharp reversal. Monitor in paper.

    "NEUTRAL_ROTATION": "e6_plus_extra",
    # NEUTRAL_ROTATION: choppy, sector rotation, no clear single-factor regime.
    # e6_plus_extra (D10 Sharpe 1.03) has broad factor set: E6 gate 40% +
    # alpha 30% (ic_sma20) + extra 30% (pb, vwap, turnover, ps, pe).
    # Broader factor coverage → more robust in rotating market. Keep current.

    "REPAIR_WINDOW": "e5c_lowvol_pure",
    # REPAIR_WINDOW: recovery after decline, recent improvement.
    # Low vol dominates in early recovery — avoid momentum whipsaw.
    # e5c_lowvol_pure (D10 Sharpe 1.14): pure low-vol gate (mtrend_lowvol)
    # 60% + alpha 40% (ic_sma20, turnover_reverse). No momentum gate.
    # Change from e6_alpha_boost: pure low-vol is more defensive in repair.

    "STRESS": "value_defensive",
    # STRESS: vol spike or sustained decline. Capital preservation priority.
    # value_defensive (D10 Sharpe 0.20, 2026 YTD only positive).
    # Low-vol + value gate (60%) + reduced alpha (40%).
    # Keep current — only variant with positive 2026 YTD return.

    "RECESSION": "value_defensive",
    # RECESSION: sustained decline. Same logic as STRESS.
    # value_defensive: lowvol + value gate preserves capital.
}


def _resolve_regime_variant(variant: str, regime: str | None) -> str:
    """Select the per-regime optimal variant based on backtest evidence.

    When ``variant`` is ``"e5c"`` (the dynamic default) and ``regime`` is known,
    routes to the variant with the best cost-adjusted risk/return profile for
    that regime. The mapping is grounded in the full-period 37-variant comparison
    and the cost-adjusted e6_gate_60_40 run.

    ========================== ================= =============================================
    Regime                     Routed variant    Rationale
    ========================== ================= =============================================
    RISK_ON                    e6_alpha_boost    Bull: OHLCV fresh (cost-adj Sharpe 3.15)
    RISK_ON_DIFFUSION          a_plus            Low-dispersion: broader alpha (D10 S 1.92)
    RISK_ON_CONCENTRATED       value_heavy       Concentrated: strongest variant (D10 S 3.74)
    NEUTRAL_ROTATION           e6_plus_extra     Rotating: broad factor set
    REPAIR_WINDOW              e5c_lowvol_pure   Recovery: pure low-vol gate, defensive
    STRESS / RECESSION         value_defensive   Defense: only +ve 2026 YTD
    ========================== ================= =============================================
    Caveat: value_heavy relies on daily_basic (T+1 after close). The large
    Sharpe gap (3.74 vs 1.10 for e6_alpha_boost) justifies the tradeoff in
    concentrated regimes, but paper monitoring is required to confirm.
    """
    if variant != "e5c":
        return variant
    if regime is None:
       return "e6_gate_60_40"
    return _REGIME_VARIANT_MAP.get(regime, "e6_gate_60_40")


def _load_industry(panel: pd.DataFrame, data_provider: MarketDataProvider,
                   start: str, end: str | None) -> pd.DataFrame:
    """Load complete signal-date industry membership."""
    if "industry_l2" in panel.columns:
        if panel["industry_l2"].isna().any():
            raise ValueError("industry_l2 coverage is incomplete")
        return panel
    request = DataRequest.build(start=start, end=end)
    ind = data_provider.read("industry_pit", request)
    return attach_complete_industry(panel, ind)


# ── Capacity adaptation 方向三 ────────────────────────────────────────────


def _apply_capacity_adaptation(selected: pd.DataFrame) -> pd.DataFrame:
    """Reduce weights of low-liquidity stocks and renormalize per date.

    Uses trailing_avg_amount_20d as the liquidity proxy. Stocks below the
    per-date median get a 50%% weight penalty; the available weight is
    redistributed to above-median stocks proportionally.
    """
    if selected.empty:
        return selected
    if "trailing_avg_amount_20d" not in selected.columns:
        raise ValueError("capacity adaptation requires trailing_avg_amount_20d")
    if selected["trailing_avg_amount_20d"].isna().any():
        raise ValueError("capacity adaptation has insufficient liquidity history")

    adapted = selected.copy()

    # ``transform`` preserves the input index across supported pandas versions.
    median_amt = adapted.groupby("trade_date")["trailing_avg_amount_20d"].transform("median")
    below_median = adapted["trailing_avg_amount_20d"] < median_amt
    adapted["target_weight"] = adapted["target_weight"].where(
        ~below_median, adapted["target_weight"] * 0.5,
    )

    # Renormalize per date
    total = adapted.groupby("trade_date")["target_weight"].transform("sum")
    total = total.replace(0, np.nan)
    adapted["target_weight"] /= total

    return adapted


def _enforce_industry_constraints(
    selected: pd.DataFrame,
    max_industry_weight: float = 0.30,
) -> pd.DataFrame:
    """Cap industry weights and renormalize per date."""
    if selected.empty:
        return selected
    if "industry_l2" not in selected.columns:
        raise ValueError("industry constraints require industry_l2")

    constrained = selected.copy()

    for date in constrained["trade_date"].unique():
        date_mask = constrained["trade_date"] == date
        group = constrained.loc[date_mask].copy()

        ind_weights = group.groupby("industry_l2")["target_weight"].sum()
        over_limit = ind_weights[ind_weights > max_industry_weight]

        if len(over_limit) == 0:
            continue

        over_limit_names = over_limit.index

        # Cap each over-limit industry to max_industry_weight
        weight_vals = group["target_weight"].values.copy()
        for ind in over_limit_names:
            ind_mask = group["industry_l2"].values == ind
            ind_total = weight_vals[ind_mask].sum()
            scale = max_industry_weight / ind_total
            weight_vals[ind_mask] *= scale

        # Redistribute excess to non-capped industries only
        excess = over_limit.sum() - max_industry_weight * len(over_limit_names)
        non_capped = ~group["industry_l2"].isin(over_limit_names)
        nc_mask = non_capped.values
        nc_total = weight_vals[nc_mask].sum()

        if nc_total > 0 and excess > 1e-12:
            weight_vals[nc_mask] *= (nc_total + excess) / nc_total

        constrained.loc[date_mask, "target_weight"] = weight_vals

    return constrained


# ── Signal overlap & merge (方向四) ────────────────────────────────────────


def _compute_overlap_report(
    e5c_signals: pd.DataFrame,
    other_signals: pd.DataFrame,
) -> pd.DataFrame:
    """Build per-date overlap report shared by merge functions."""
    if e5c_signals.empty or other_signals.empty:
        return pd.DataFrame()
    merged = e5c_signals.merge(
        other_signals,
        on=["signal_date", "stock_code"],
        how="inner",
        suffixes=("_e5c", "_other"),
    )
    e5c_counts = e5c_signals.groupby("signal_date").agg(
        e5c_names=("stock_code", "nunique"),
    )
    other_counts = other_signals.groupby("signal_date").agg(
        other_names=("stock_code", "nunique"),
    )
    overlap_counts = merged.groupby("signal_date").agg(
        overlap_names=("stock_code", "nunique"),
        overlap_weight_sum=("target_weight_e5c", "sum"),
    )
    report = e5c_counts.join(other_counts, how="outer").join(overlap_counts, how="outer").fillna(0)
    report["overlap_names"] = report["overlap_names"].astype(int)
    report["overlap_ratio"] = report["overlap_names"] / report["e5c_names"].replace(0, 1)
    report = report.reset_index()
    expected = {"signal_date", "e5c_names", "other_names",
                "overlap_names", "overlap_ratio", "overlap_weight_sum"}
    report = report[[c for c in expected if c in report.columns]]
    return report


def compute_signal_overlap(
    e5c_signals: pd.DataFrame,
    other_signals: pd.DataFrame,
) -> pd.DataFrame:
    """Compute overlap ratio between two signal boards."""
    if e5c_signals.empty or other_signals.empty:
        return pd.DataFrame()
    return _compute_overlap_report(e5c_signals, other_signals)


def merge_strategy_signals(
    e5c_signals: pd.DataFrame,
    other_signals: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Remove overlapping names from e5c signals, renormalize weights."""
    if e5c_signals.empty:
        return pd.DataFrame(), pd.DataFrame()
    if other_signals.empty:
        return e5c_signals, pd.DataFrame()
    report = _compute_overlap_report(e5c_signals, other_signals)
    max_overlap = report["overlap_ratio"].max() if not report.empty else 0.0
    if max_overlap > 0.80:
        warnings.warn(f"Signal overlap ratio {max_overlap:.2%} exceeds 80% threshold")
    overlap_stocks = (
        e5c_signals.merge(other_signals, on=["signal_date", "stock_code"], how="inner")
        [["signal_date", "stock_code"]]
        .drop_duplicates()
    )
    e5c_out = e5c_signals.merge(
        overlap_stocks.assign(_drop=1),
        on=["signal_date", "stock_code"],
        how="left",
        indicator=True,
    )
    e5c_out = e5c_out[e5c_out["_merge"] == "left_only"].drop(columns=["_drop", "_merge"])

    if not e5c_out.empty:
        total_weights = e5c_out.groupby("signal_date")["target_weight"].transform("sum")
        total_weights = total_weights.replace(0, np.nan)
        e5c_out["target_weight"] /= total_weights
    return e5c_out, report


def merge_strategy_signals_diluted(
    e5c_signals: pd.DataFrame,
    other_signals: pd.DataFrame,
    dilution_factor: float = 0.5,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Dilute overlapping name weights instead of removing them."""
    if e5c_signals.empty:
        return pd.DataFrame(), pd.DataFrame()
    if other_signals.empty:
        return e5c_signals, pd.DataFrame()
    report = _compute_overlap_report(e5c_signals, other_signals)
    e5c_out = e5c_signals.copy()
    overlap_map = e5c_out.merge(
        other_signals[["signal_date", "stock_code"]].drop_duplicates(),
        on=["signal_date", "stock_code"],
        how="inner",
        indicator=True,
    )
    overlap_map = overlap_map[overlap_map["_merge"] == "both"][["signal_date", "stock_code"]]
    e5c_out = e5c_out.merge(
        overlap_map.assign(_dilute=True),
        on=["signal_date", "stock_code"],
        how="left",
    ).fillna({"_dilute": False})
    e5c_out.loc[e5c_out["_dilute"], "target_weight"] *= dilution_factor
    e5c_out = e5c_out.drop(columns=["_dilute"])

    if not e5c_out.empty:
        total_weights = e5c_out.groupby("signal_date")["target_weight"].transform("sum")
        total_weights = total_weights.replace(0, np.nan)
        e5c_out["target_weight"] /= total_weights
    return e5c_out, report


# ── Cross-strategy synergy (方向四) ────────────────────────────────────────


def compute_cross_strategy_synergy(
    e5c_signals: pd.DataFrame,
    other_signals: pd.DataFrame,
) -> dict[str, float]:
    """Compute synergy metrics between two strategies''' signal boards."""
    result: dict[str, float] = {"overlap_ratio_mean": 0.0, "weight_correlation": 0.0}
    if e5c_signals.empty or other_signals.empty:
        return result
    e5c_set = set(e5c_signals["stock_code"].unique())
    other_set = set(other_signals["stock_code"].unique())
    overlap = e5c_set & other_set
    result["overlap_ratio_mean"] = len(overlap) / len(e5c_set) if len(e5c_set) > 0 else 0.0
    if len(overlap) >= 2:
        common_dates = set(e5c_signals["signal_date"].unique()) & set(other_signals["signal_date"].unique())
        if common_dates:
            first_date = sorted(common_dates)[0]
            e5c_w = e5c_signals[e5c_signals["signal_date"] == first_date].set_index("stock_code")["target_weight"]
            other_w = other_signals[other_signals["signal_date"] == first_date].set_index("stock_code")["target_weight"]
            shared_codes = sorted(overlap & set(e5c_w.index) & set(other_w.index))
            if len(shared_codes) >= 2:
                e5c_vals = e5c_w[shared_codes].values
                other_vals = other_w[shared_codes].values
                from scipy.stats import pearsonr
                corr, _ = pearsonr(e5c_vals, other_vals)
                result["weight_correlation"] = corr
    return result


# ── Regime detection (方向四) ───────────────────────────────────────────


def detect_regime(panel: pd.DataFrame) -> str:
    """Auto-detect market regime from a panel of close prices.

    Uses cross-sectional volatility, average daily returns, and
    recent trend to classify the regime. Insufficient input is classified as
    RISK_ON by the strategy contract.

    Returns one of RISK_ON, RISK_ON_DIFFUSION, RISK_ON_CONCENTRATED,
    STRESS, NEUTRAL_ROTATION, REPAIR_WINDOW.
    """
    if panel.empty or "close" not in panel.columns:
        return "RISK_ON"

    # Sort and compute daily returns per stock
    df = panel.sort_values(["stock_code", "trade_date"]).copy()
    df["ret"] = df.groupby("stock_code")["close"].pct_change()

    # Cross-sectional vol per day
    cs_vol = df.groupby("trade_date")["ret"].std().dropna()

    if len(cs_vol) < 5:
        return "RISK_ON"

    daily_mean = df.groupby("trade_date")["ret"].mean()
    return _classify_regime(cs_vol, daily_mean)


def _classify_regime(cs_vol: pd.Series, daily_mean: pd.Series) -> str:
    """Classify one point using only the supplied history."""
    if len(cs_vol) < 5:
        return "RISK_ON"

    last_cs_vol = cs_vol.iloc[-1]
    hist_median = cs_vol.median()
    hist_60pct = cs_vol.quantile(0.60)
    hist_80pct = cs_vol.quantile(0.80)

    # Match ``detect_regime`` exactly: return windows are keyed to dates that
    # have a valid cross-sectional volatility observation.
    avg_ret_10d = daily_mean.reindex(cs_vol.index[-10:]).mean()
    avg_ret_15d = daily_mean.reindex(cs_vol.index[-15:]).mean()
    avg_ret_20d = daily_mean.reindex(cs_vol.index[-20:]).mean()
    recent_5d = daily_mean.reindex(cs_vol.index[-5:]).mean()

    # STRESS: vol spike or sustained decline
    if last_cs_vol > hist_80pct or avg_ret_20d < -0.02:
        return "STRESS"

    # RISK_ON: strong positive trend
    if avg_ret_10d > 0.001:
        # Sub-classify by dispersion
        tail_cs = cs_vol.tail(10).mean()
        if tail_cs <= hist_median:
            return "RISK_ON_DIFFUSION"
        elif tail_cs > hist_60pct:
            return "RISK_ON_CONCENTRATED"
        return "RISK_ON"

    # REPAIR_WINDOW: recovering from decline
    if avg_ret_15d < -0.005 and recent_5d > avg_ret_15d:
        return "REPAIR_WINDOW"

    return "NEUTRAL_ROTATION"


def detect_regime_history(panel: pd.DataFrame) -> dict[str, str]:
    """Return a point-in-time regime for every panel date.

    Each classification sees only volatility and returns available on or
    before that date.  This is the historical equivalent of
    :func:`detect_regime` and prevents terminal-regime look-ahead.
    """
    if panel.empty or "close" not in panel.columns:
        return {}
    df = panel.sort_values(["stock_code", "trade_date"]).copy()
    df["ret"] = df.groupby("stock_code")["close"].pct_change()
    cs_vol = df.groupby("trade_date")["ret"].std().dropna().sort_index()
    daily_mean = df.groupby("trade_date")["ret"].mean().sort_index()
    result: dict[str, str] = {}
    for date in pd.DatetimeIndex(pd.to_datetime(df["trade_date"].dropna().unique())).sort_values():
        history = cs_vol.loc[cs_vol.index <= date]
        result[str(pd.Timestamp(date).date())] = _classify_regime(history, daily_mean)
    return result

# ── Variant comparison utility (方向一/六) ─────────────────────────────


def compare_variants_on_panel(
    panel: pd.DataFrame,
    variants: list[str] | None = None,
    top_pct: float = 0.25,
    forward_days: int = 1,
) -> pd.DataFrame:
    """Run all (or selected) variants on a *panel* and return ranked comparison.

    For each variant:
    - Applies embedded factors and variant scoring
    - Selects top *top_pct* by score per date
    - Computes forward *forward_days*-day return for selected stocks
    - Computes IC (score vs forward return), rank IC, and portfolio Sharpe

    Returns a DataFrame indexed by variant name with IC, Sharpe, and weight info.
    """
    if variants is None:
        variants = sorted(VARIANTS.keys())

    if panel is None or panel.empty:
        return pd.DataFrame()

    # Compute embedded factors once (shared across all variants)
    enriched = _compute_embedded_factors(panel.copy())

    # Compute forward returns per stock
    enriched = enriched.sort_values(["stock_code", "trade_date"])
    enriched["fwd_ret"] = enriched.groupby("stock_code")["close"].transform(
        lambda x: x.shift(-forward_days) / x - 1
    )

    results = []
    for vname in variants:
        cfg = VARIANTS.get(vname)
        if cfg is None:
            continue

        # Score
        df = enriched.copy()
        df["score"] = _apply_variant_scoring(df, vname)

        # Rank per date
        df["rank_pct"] = df.groupby("trade_date")["score"].rank(pct=True)
        selected = df[df["rank_pct"].ge(1 - top_pct)].copy()

        if selected.empty:
            results.append({
                "variant": vname, "ic_mean": 0.0, "ic_std": 0.0,
                "rank_ic_mean": 0.0, "sharpe": 0.0, "n_signals": 0,
                "n_dates": 0, "total_return": 0.0,
                "gate_weight": cfg["gate_weight"],
                "alpha_weight": cfg["alpha_weight"],
                "extra_weight": cfg["extra_weight"],
            })
            continue

        # IC: correlation between score and forward return
        valid_ic = selected.dropna(subset=["score", "fwd_ret"])
        if len(valid_ic) < 10:
            ic_mean = 0.0
            rank_ic = 0.0
        else:
            ic_mean = valid_ic["score"].corr(valid_ic["fwd_ret"])
            rank_ic = valid_ic["score"].corr(valid_ic["fwd_ret"], method="spearman")

        # Portfolio: equal-weight selected, compute forward return per date
        w = selected.groupby("trade_date")["stock_code"].transform("count")
        selected["weight"] = 1.0 / w
        port_ret = selected.groupby("trade_date").apply(
            lambda g: (g["fwd_ret"] * g["weight"]).sum(),
            include_groups=False,
        ).dropna()

        sharpe = (port_ret.mean() / port_ret.std() * np.sqrt(252)
                  if len(port_ret) > 1 and port_ret.std() > 0 else 0.0)
        total_ret = port_ret.sum() if len(port_ret) > 0 else 0.0

        results.append({
            "variant": vname,
            "ic_mean": ic_mean,
            "ic_std": valid_ic["score"].std(),
            "rank_ic_mean": rank_ic,
            "sharpe": sharpe,
            "total_return": total_ret,
            "n_signals": len(selected),
            "n_dates": selected["trade_date"].nunique(),
            "gate_weight": cfg["gate_weight"],
            "alpha_weight": cfg["alpha_weight"],
            "extra_weight": cfg["extra_weight"],
        })

    result = pd.DataFrame(results).set_index("variant")
    return result.sort_values("sharpe", ascending=False)


# ── Regime-aware gate weight routing (方向二增强) ──────────────────────


_REGIME_GATE_WEIGHT_MAP: dict[str, dict[str, float]] = {
    # Per-regime gate/alpha/extra weight overrides.
    # Applied on top of the selected variant's default weights.
    # Empty dict = use variant defaults unchanged.
    # Values are raw weights; _resolve_regime_weights renormalizes to 1.0.
    "RISK_ON": {},
    "RISK_ON_DIFFUSION": {"gate_weight": 0.35, "alpha_weight": 0.65},
    "RISK_ON_CONCENTRATED": {"gate_weight": 0.40, "alpha_weight": 0.40, "extra_weight": 0.20},
    "NEUTRAL_ROTATION": {"gate_weight": 0.50, "alpha_weight": 0.35, "extra_weight": 0.15},
    "REPAIR_WINDOW": {"gate_weight": 0.65, "alpha_weight": 0.35},
    "STRESS": {"gate_weight": 0.70, "alpha_weight": 0.30},
    "RECESSION": {"gate_weight": 0.80, "alpha_weight": 0.20},
}


def _resolve_regime_weights(
    variant_cfg: dict, regime: str | None,
) -> dict[str, float]:
    """Resolve gate/alpha/extra weights with regime-aware overrides.

    Starts from the variant's default weights, then overlays per-regime
    adjustments from _REGIME_GATE_WEIGHT_MAP.  Weights are renormalized
    to sum to 1.0 after override.
    """
    weights = {
        "gate_weight": variant_cfg["gate_weight"],
        "alpha_weight": variant_cfg["alpha_weight"],
        "extra_weight": variant_cfg["extra_weight"],
    }
    if regime is None:
        return weights

    overrides = _REGIME_GATE_WEIGHT_MAP.get(regime, {})
    weights.update(overrides)

    # Renormalize to sum = 1.0
    total = weights["gate_weight"] + weights["alpha_weight"] + weights["extra_weight"]
    if total > 0:
        weights["gate_weight"] /= total
        weights["alpha_weight"] /= total
        weights["extra_weight"] /= total

    return weights


def _apply_variant_scoring_with_regime(
    panel: pd.DataFrame, variant: str, regime: str | None = None,
) -> pd.Series:
    """Score panel using a variant with regime-aware weight adjustment.

    Same as _apply_variant_scoring but allows per-regime weight overrides
    via _REGIME_GATE_WEIGHT_MAP.
    """
    cfg = VARIANTS.get(variant)
    if cfg is None:
        raise ValueError(f"Unknown variant {variant!r}. Options: {sorted(VARIANTS)}")
    if panel.empty:
        return pd.Series(dtype=float, index=panel.index)

    required = [*cfg["gate_factors"], *cfg["alpha_factors"], *cfg["extra_factors"]]
    missing = sorted(set(required).difference(panel.columns))
    if missing:
        raise ValueError(f"variant {variant!r} requires factor columns: {missing}")

    weights = _resolve_regime_weights(cfg, regime)

    gate_score = panel[cfg["gate_factors"]].apply(
        lambda col: _zscore_factor_by_date(panel, col.name)
    ).mean(axis=1).fillna(0) if cfg["gate_factors"] else pd.Series(0, index=panel.index)

    alpha_score = panel[cfg["alpha_factors"]].apply(
        lambda col: _zscore_factor_by_date(panel, col.name)
    ).mean(axis=1).fillna(0) if cfg["alpha_factors"] else pd.Series(0, index=panel.index)

    extra_score = panel[cfg["extra_factors"]].apply(
        lambda col: _zscore_factor_by_date(panel, col.name)
    ).mean(axis=1).fillna(0) if cfg["extra_factors"] else pd.Series(0, index=panel.index)

    composite = (
        weights["gate_weight"] * gate_score
        + weights["alpha_weight"] * alpha_score
        + weights["extra_weight"] * extra_score
    )
    return zscore(composite.fillna(0))


# ── Cross-strategy integration (方向四) ────────────────────────────────


def compute_cross_strategy_weights(
    e5c_signals: pd.DataFrame,
    moneyflow_signals: pd.DataFrame | None = None,
    industry_heat_signals: pd.DataFrame | None = None,
    double_gate_mode: str = "e5c_filter",
) -> pd.DataFrame:
    """Combine e5c with moneyflow/industry_heat for cross-strategy synergy.

    Parameters
    ----------
    e5c_signals : pd.DataFrame
        E5c signal board (must have signal_date, stock_code, target_weight).
    moneyflow_signals : pd.DataFrame or None
        Moneyflow signal board for double-gate filtering.
    industry_heat_signals : pd.DataFrame or None
        Industry heat signal board for conditional override.
    double_gate_mode : str
        Either ``e5c_filter`` (use the E5c universe and boost
        moneyflow-confirmed stocks) or ``intersection`` (only stocks in both).

    Returns
    -------
    combined : pd.DataFrame
        Signal board with cross-strategy weights applied.
    """
    if e5c_signals.empty:
        return pd.DataFrame()
    if double_gate_mode not in {"e5c_filter", "intersection"}:
        raise ValueError(f"unsupported double_gate_mode: {double_gate_mode}")

    combined = e5c_signals.copy()

    if moneyflow_signals is not None and not moneyflow_signals.empty:
        mf = moneyflow_signals.copy()

        if double_gate_mode == "e5c_filter":
            # Boost weight for stocks also selected by moneyflow
            overlap_set = set(
                zip(mf["signal_date"], mf["stock_code"])
            )
            date_stock = list(zip(combined["signal_date"], combined["stock_code"]))
            mask = [pair in overlap_set for pair in date_stock]
            combined["moneyflow_overlap"] = mask
            combined.loc[mask, "target_weight"] *= 1.5
            total = combined.groupby("signal_date")["target_weight"].transform("sum")
            combined["target_weight"] /= total.replace(0, np.nan)

        elif double_gate_mode == "intersection":
            combined = combined.merge(
                mf[["signal_date", "stock_code"]].drop_duplicates(),
                on=["signal_date", "stock_code"], how="inner",
            )
            if not combined.empty:
                total = combined.groupby("signal_date")["target_weight"].transform("sum")
                combined["target_weight"] /= total.replace(0, np.nan)

    if industry_heat_signals is not None and not industry_heat_signals.empty:
        # Conditional override: reduce weight for stocks in overheated
        # industries (detected by industry_heat also selecting them)
        ih_set = set(
            zip(industry_heat_signals["signal_date"], industry_heat_signals["stock_code"])
        )
        date_stock = list(zip(combined["signal_date"], combined["stock_code"]))
        mask = [pair in ih_set for pair in date_stock]
        combined["industry_heat_overlap"] = mask
        combined.loc[mask, "target_weight"] *= 0.8
        total = combined.groupby("signal_date")["target_weight"].transform("sum")
        combined["target_weight"] /= total.replace(0, np.nan)

    return combined


def compute_regime_dynamic_weight(
    current_weight: float,
    regime: str | None,
    max_weight: float = 0.45,
    base_weight: float = 0.35,
) -> float:
    """Adjust portfolio weight based on market regime.

    In favourable regimes (RISK_ON, RISK_ON_CONCENTRATED), the strategy
    gets up-weighted toward *max_weight*.  In defensive regimes (STRESS,
    REPAIR_WINDOW), it gets down-weighted below *base_weight*.

    Parameters
    ----------
    current_weight : float
        Current portfolio weight assigned to e5c.
    regime : str or None
        Detected market regime.
    max_weight : float
        Maximum allowed portfolio weight (from strategy card).
    base_weight : float
        Neutral weight.

    Returns
    -------
    float
        Adjusted weight within [0, max_weight].
    """
    if regime is None:
        return current_weight

    multipliers = {
        "RISK_ON": 1.2,
        "RISK_ON_DIFFUSION": 1.1,
        "RISK_ON_CONCENTRATED": 1.3,
        "NEUTRAL_ROTATION": 0.9,
        "REPAIR_WINDOW": 0.7,
        "STRESS": 0.5,
        "RECESSION": 0.3,
    }

    mult = multipliers.get(regime, 1.0)
    adjusted = current_weight * mult
    return min(adjusted, max_weight)
