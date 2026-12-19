"""5-day ETF panic sniper strategy (``etf_panic_sniper_5d_v1``).

Strictly causal, low-frequency short-cycle rebound engine operating over the
20-ETF universe (broad-market, sector/thematic, overseas, gold, duration):

Signals (evaluated at T close, zero forward lookahead, zero ``.bfill()``):
  1. ``BIAS_6 <= -5.0%`` -> ``strength = clip((-5.0 - BIAS_6) / 10.0, 0.35, 1.0)``
  2. ``CGO_60 <= -0.08`` AND ``rank_pct_60 <= 0.10`` AND ``vol / ma20_vol <= 0.95``
     -> ``strength = clip((-0.08 - CGO_60) / 0.12, 0.35, 1.0)``

Market-level breadth gate:
  - ``panic_breadth >= 0.20`` (at least 20% of eligible offensive ETFs in panic
    state on day T).

Portfolio construction & idle-cash parking:
  - Up to ``max_slots = 4`` concurrent ETF positions, each capped at
    ``slot_weight = 0.25`` and held for ``hold_days = 5`` trading sessions.
  - Excludes cash-park / bond reserve ETFs from offensive triggers.
  - Filters candidates by lagged 20-day average amount ``>= 50M CNY`` and
    optional premium cap ``<= 3.0%`` (fail-closed when premium exceeds cap).
  - Unused capital (``1.0 - sum(active_weights)``) is parked in the first
    liquid reserve ETF from ``("511880.SH", "511010.SH", "511360.SH")`` or
    ``CASH``, producing ``saa_etf_target/1.0`` compatible target rows.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from short_alpha_admission.etf.defense import CASH
from short_alpha_admission.etf.overnight_c2 import select_trend_ma60_cash_park
from short_alpha_admission.etf.sources import PANIC_SNIPER_CASH_PARK, PANIC_SNIPER_UNIVERSE


STRATEGY_ID = "etf_panic_sniper_5d_v1"
STRATEGY_VERSION = "v1"
TARGET_SCHEMA_VERSION = "saa_etf_target/1.0"

DEFAULT_MAX_SLOTS = 4
DEFAULT_SLOT_WEIGHT = 0.25
DEFAULT_HOLD_DAYS = 5
DEFAULT_PANIC_BREADTH_THRESHOLD = 0.20
DEFAULT_BIAS_THRESHOLD_PCT = -5.0
DEFAULT_CGO_THRESHOLD = -0.08
DEFAULT_RANK_PCT_THRESHOLD = 0.10
DEFAULT_VOL_RATIO_MAX = 0.95
DEFAULT_MIN_ADV20_CNY = 50_000_000.0
DEFAULT_MAX_PREMIUM = 0.03


@dataclass(frozen=True)
class PanicIndicators:
    bias_6: pd.DataFrame
    cgo_60: pd.DataFrame
    rank_pct_60: pd.DataFrame
    vol_ratio_20: pd.DataFrame
    panic_mask: pd.DataFrame
    strength: pd.DataFrame
    panic_breadth: pd.Series


def _rolling_rank_pct(frame: pd.DataFrame, window: int = 60, min_periods: int = 40) -> pd.DataFrame:
    """Strictly causal rolling percentile rank of the latest value in [t-window+1..t]."""
    def _last_rank_pct(arr: np.ndarray) -> float:
        valid = arr[np.isfinite(arr)]
        if len(valid) < min_periods:
            return np.nan
        cur = arr[-1]
        if not np.isfinite(cur):
            return np.nan
        return float(np.mean(valid <= cur))

    return frame.rolling(window, min_periods=min_periods).apply(_last_rank_pct, raw=True)


def compute_etf_panic_indicators(
    closes: pd.DataFrame,
    volumes: pd.DataFrame | None = None,
    *,
    offensive_codes: tuple[str, ...] | list[str] | None = None,
    bias_threshold_pct: float = DEFAULT_BIAS_THRESHOLD_PCT,
    cgo_threshold: float = DEFAULT_CGO_THRESHOLD,
    rank_pct_threshold: float = DEFAULT_RANK_PCT_THRESHOLD,
    vol_ratio_max: float = DEFAULT_VOL_RATIO_MAX,
) -> PanicIndicators:
    """Compute strictly causal BIAS_6, CGO_60, rank_pct_60, vol_ratio_20, and panic breadth."""
    c = closes.sort_index().astype(float)
    ma6 = c.rolling(6, min_periods=6).mean()
    bias_6 = (c - ma6) / ma6.replace(0.0, np.nan) * 100.0

    if volumes is not None and not volumes.empty:
        v = volumes.reindex(index=c.index, columns=c.columns).astype(float)
        vol_pos = v.where(v > 0.0)
        pv_sum = (c * vol_pos).rolling(60, min_periods=40).sum()
        v_sum = vol_pos.rolling(60, min_periods=40).sum().replace(0.0, np.nan)
        ref_cost = pv_sum / v_sum
        ma20_vol = vol_pos.rolling(20, min_periods=10).mean().replace(0.0, np.nan)
        vol_ratio_20 = vol_pos / ma20_vol
    else:
        # Fallback when volume is unavailable: equal-weight 60d reference cost;
        # CGO path requires volume contraction so vol_ratio_20 stays NaN (fail-closed).
        ref_cost = c.rolling(60, min_periods=40).mean()
        vol_ratio_20 = pd.DataFrame(np.nan, index=c.index, columns=c.columns, dtype=float)

    # Strictly causal CGO_60 without any .bfill() warmup leakage.
    cgo_60 = (c - ref_cost) / c.replace(0.0, np.nan)
    rank_pct_60 = _rolling_rank_pct(c, window=60, min_periods=40)

    bias_trig = bias_6.le(float(bias_threshold_pct))
    cgo_trig = (
        cgo_60.le(float(cgo_threshold))
        & rank_pct_60.le(float(rank_pct_threshold))
        & vol_ratio_20.le(float(vol_ratio_max))
    )
    panic_mask = (bias_trig | cgo_trig).fillna(False)

    bias_strength = ((float(bias_threshold_pct) - bias_6) / 10.0).clip(lower=0.35, upper=1.0)
    cgo_strength = ((float(cgo_threshold) - cgo_60) / 0.12).clip(lower=0.35, upper=1.0)
    strength = pd.DataFrame(0.0, index=c.index, columns=c.columns, dtype=float)
    strength = strength.where(~bias_trig.fillna(False), bias_strength.fillna(0.0))
    cgo_better = cgo_trig.fillna(False) & (cgo_strength.fillna(0.0) > strength)
    strength = strength.where(~cgo_better, cgo_strength.fillna(0.0))

    if offensive_codes is not None:
        off_cols = [col for col in offensive_codes if col in c.columns]
    else:
        reserve_set = set(PANIC_SNIPER_CASH_PARK) | {
            code for code, kind in PANIC_SNIPER_UNIVERSE.items() if kind in {"duration", "reserve"}
        }
        off_cols = [col for col in c.columns if col not in reserve_set]

    if not off_cols:
        panic_breadth = pd.Series(0.0, index=c.index, dtype=float)
    else:
        valid_obs = c[off_cols].notna()
        denom = valid_obs.sum(axis=1).replace(0, np.nan)
        panic_breadth = (panic_mask[off_cols] & valid_obs).sum(axis=1).div(denom).fillna(0.0)

    return PanicIndicators(
        bias_6=bias_6,
        cgo_60=cgo_60,
        rank_pct_60=rank_pct_60,
        vol_ratio_20=vol_ratio_20,
        panic_mask=panic_mask,
        strength=strength,
        panic_breadth=panic_breadth,
    )


def _select_cash_park_code(
    day: pd.Timestamp,
    closes: pd.DataFrame,
    adv20: pd.DataFrame,
    cash_park_codes: tuple[str, ...],
    min_adv20_cny: float,
) -> str:
    for code in cash_park_codes:
        if code in closes.columns and pd.notna(closes.at[day, code]) and closes.at[day, code] > 0:
            if code in adv20.columns:
                adv = adv20.at[day, code]
                if pd.notna(adv) and adv >= min_adv20_cny:
                    return code
            else:
                return code
    return CASH


def build_etf_panic_sniper_targets(
    closes: pd.DataFrame,
    volumes: pd.DataFrame | None,
    amount: pd.DataFrame,
    *,
    premium: pd.DataFrame | None = None,
    start: str | pd.Timestamp | None = None,
    end: str | pd.Timestamp | None = None,
    max_slots: int = DEFAULT_MAX_SLOTS,
    slot_weight: float = DEFAULT_SLOT_WEIGHT,
    hold_days: int = DEFAULT_HOLD_DAYS,
    panic_breadth_threshold: float = DEFAULT_PANIC_BREADTH_THRESHOLD,
    min_adv20_cny: float = DEFAULT_MIN_ADV20_CNY,
    max_premium: float = DEFAULT_MAX_PREMIUM,
    cash_park_codes: tuple[str, ...] = PANIC_SNIPER_CASH_PARK,
    cash_park_mode: str = "static",
    offensive_codes: tuple[str, ...] | list[str] | None = None,
    include_live_tail: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build daily ``saa_etf_target/1.0`` target weights for ``etf_panic_sniper_5d_v1``.

    Returns ``(targets, diagnostics)`` where ``targets`` has columns
    ``[signal_date, effective_date, security_code, target_weight, strategy_id,
    schema_version, role, hold_remaining]``.
    """
    c = closes.sort_index().astype(float)
    amt = amount.reindex(index=c.index, columns=c.columns).astype(float)
    adv20 = amt.rolling(20, min_periods=10).mean()
    prem = (
        premium.reindex(index=c.index, columns=c.columns).astype(float)
        if premium is not None and not premium.empty
        else None
    )

    indicators = compute_etf_panic_indicators(c, volumes, offensive_codes=offensive_codes)
    reserve_set = set(cash_park_codes) | {
        code for code, kind in PANIC_SNIPER_UNIVERSE.items() if kind in {"duration", "reserve"}
    }
    if offensive_codes is not None:
        off_cols = [col for col in offensive_codes if col in c.columns and col not in reserve_set]
    else:
        off_cols = [col for col in c.columns if col not in reserve_set]

    dates = c.index
    if len(dates) < 2:
        return pd.DataFrame(), pd.DataFrame()

    start_ts = pd.Timestamp(start) if start is not None else dates[0]
    end_ts = pd.Timestamp(end) if end is not None else (dates[-1] if include_live_tail else dates[-2])

    # Track active offensive slots: code -> remaining holding sessions (decrements each session).
    active_slots: dict[str, dict[str, float | int]] = {}
    target_rows: list[dict[str, object]] = []
    diag_rows: list[dict[str, object]] = []

    loop_end = len(dates) if include_live_tail else (len(dates) - 1)
    for idx in range(loop_end):
        sig_date = dates[idx]
        eff_date = dates[idx + 1] if (idx + 1) < len(dates) else (sig_date + pd.tseries.offsets.BDay(1))
        if sig_date < start_ts or sig_date > end_ts:
            continue

        # Decrement remaining holding days and expire matured slots.
        expired = []
        for code, state in active_slots.items():
            state["remaining"] = int(state["remaining"]) - 1
            if state["remaining"] <= 0:
                expired.append(code)
        expired_today = set(expired)
        for code in expired:
            del active_slots[code]

        breadth = float(indicators.panic_breadth.at[sig_date])
        gate_open = breadth >= float(panic_breadth_threshold)

        n_candidates = 0
        if gate_open and len(active_slots) < int(max_slots):
            cands: list[tuple[float, str]] = []
            for code in off_cols:
                if code in active_slots or code in expired_today:
                    continue
                if not bool(indicators.panic_mask.at[sig_date, code]):
                    continue
                adv_val = adv20.at[sig_date, code]
                if not np.isfinite(adv_val) or adv_val < float(min_adv20_cny):
                    continue
                if prem is not None and code in prem.columns:
                    p_val = prem.at[sig_date, code]
                    if (not np.isfinite(p_val)) or p_val > float(max_premium):
                        continue
                str_val = float(indicators.strength.at[sig_date, code])
                if str_val > 0.0:
                    cands.append((str_val, code))
            n_candidates = len(cands)
            cands.sort(key=lambda item: (-item[0], item[1]))
            free_slots = int(max_slots) - len(active_slots)
            for str_val, code in cands[:free_slots]:
                weight = min(float(slot_weight), float(slot_weight) * max(str_val, 0.35))
                active_slots[code] = {
                    "weight": float(weight),
                    "remaining": int(hold_days),
                    "strength": float(str_val),
                }

        total_active = sum(float(s["weight"]) for s in active_slots.values())
        if total_active > 1.0 + 1e-12:
            scale = 1.0 / total_active
            for state in active_slots.values():
                state["weight"] = float(state["weight"]) * scale
            total_active = 1.0

        for code in sorted(active_slots):
            state = active_slots[code]
            target_rows.append({
                "signal_date": sig_date,
                "effective_date": eff_date,
                "security_code": code,
                "target_weight": float(state["weight"]),
                "strategy_id": STRATEGY_ID,
                "schema_version": TARGET_SCHEMA_VERSION,
                "role": "offensive_panic_sniper",
                "hold_remaining": int(state["remaining"]),
            })

        idle_weight = max(0.0, 1.0 - total_active)
        if cash_park_mode == "trend_ma60":
            park_code = select_trend_ma60_cash_park(sig_date, c)
        else:
            park_code = _select_cash_park_code(sig_date, c, adv20, cash_park_codes, float(min_adv20_cny))
        if idle_weight > 1e-9:
            target_rows.append({
                "signal_date": sig_date,
                "effective_date": eff_date,
                "security_code": park_code,
                "target_weight": float(idle_weight),
                "strategy_id": STRATEGY_ID,
                "schema_version": TARGET_SCHEMA_VERSION,
                "role": "cash_park",
                "hold_remaining": 1,
            })

        diag_rows.append({
            "trade_date": sig_date,
            "panic_breadth": breadth,
            "gate_open": gate_open,
            "n_candidates": n_candidates,
            "active_slots": len(active_slots),
            "active_weight": total_active,
            "idle_weight": idle_weight,
            "cash_park_code": park_code if idle_weight > 1e-9 else "",
            "strategy_id": STRATEGY_ID,
            "strategy_version": STRATEGY_VERSION,
        })

    return pd.DataFrame(target_rows), pd.DataFrame(diag_rows)
