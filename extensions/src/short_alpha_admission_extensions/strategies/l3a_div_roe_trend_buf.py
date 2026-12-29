"""QSearch L3a V3.0: CSI500+CSI1000 Dividend + EP + ROE_TTM + Low-Turn20 + 120d Price Strength.

SAA Strategy ID: ``l3a_div_roe_trend_buf_v1`` (default pool: PIT union of CSI500 + CSI1000;
cross-pool ready for ``csi500``, ``csi1000``, ``zz800``, or ``csi300``).

Five strictly causal factors on signal_date T (all computed from data known at T close/after-close):
1. ``dv_ttm`` (25%): Trailing dividend yield clipped to ``[0, 10]``% (0.0 fallback if absent).
2. ``ep_pos`` (20%): ``1 / pe_ttm`` for ``pe_ttm > 0`` (0.0 otherwise).
3. ``roe_ttm`` (20%): ``(pb / pe_ttm).clip(-0.5, 0.5)`` for ``pe_ttm > 0`` and ``pb > 0`` (0.0 otherwise).
4. ``low_turn20`` (15%): Negative 20-day mean of ``turnover_rate_f_pct``.
5. ``str120`` (20%): ``adj_close / rolling_max(adj_close, 120)`` (eliminates falling-knife value traps).

Portfolio construction:
- Equal-weight rank-percentile composite across the tradable PIT universe (ST & sub-new excluded).
- Top-20 / Buffer-80 retention with SW-L1 ``<=20%`` single-industry cap (max 4/20 per industry).
- 3-tranche staggered rotation by default (rotates 1/3 every 10 trading days; each tranche holds 30d),
  eliminating single-phase rebalance luck and <=1-month punitive dividend tax exposure.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from .review_calendar import ReviewCalendar, review_pools, strict_members

from short_alpha_admission.market_data import DataRequest
from short_alpha_admission.market_data.provider import MarketDataProvider

from .jq_complement_common import (
    apply_pool,
    emit_signals,
    load_price_panel,
    mark_tradable_flags,
    signal_window,
    universe_codes,
)
from .ortho_multifactor_common import (
    select_buffered_with_industry_cap,
    wide_panel,
)

STRATEGY_ID = "l3a_div_roe_trend_buf_v1"
STRATEGY_VERSION = "v1"
FAMILY = "l3a_div_roe_trend"
HOLD_DAYS = 30
TOP_N = 20
EXIT_RANK = 80
MIN_NAMES = 5
MAX_INDUSTRY_WEIGHT = 0.20
MAX_SINGLE_WEIGHT = 0.06
DEFAULT_N_TRANCHES = 3
DEFAULT_REBAL_STEP = 10


def _load_union_codes_and_history(
    provider: MarketDataProvider,
    pool: str,
    start: str,
    end: str | None,
) -> tuple[list[str], pd.DataFrame]:
    """Load PIT stock codes and membership history for a single pool or CSI500+CSI1000 union."""
    if pool != "csi500_csi1000":
        return universe_codes(provider, pool, start, end)

    codes_all: list[str] = []
    hist_parts: list[pd.DataFrame] = []
    for sub_pool in ("csi500", "csi1000"):
        try:
            sub_codes, sub_hist = universe_codes(provider, sub_pool, start, end)
        except Exception:
            sub_codes, sub_hist = [], pd.DataFrame()
        if sub_codes:
            codes_all.extend(sub_codes)
        if sub_hist is not None and not sub_hist.empty:
            hist_parts.append(sub_hist)

    dedup_codes = sorted(set(codes_all))
    if not hist_parts:
        return dedup_codes, pd.DataFrame()
    hist = (
        pd.concat(hist_parts, ignore_index=True)
        .drop_duplicates(subset=["snapshot_date", "stock_code"], keep="last")
        .sort_values(["snapshot_date", "stock_code"])
        .reset_index(drop=True)
    )
    return dedup_codes, hist


def compute_l3a_factor_panels(panel: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Compute strictly causal 5-factor wide panels for L3a."""
    close = wide_panel(panel, "close")
    if close.empty:
        return {}

    if "adj_factor" in panel.columns and panel["adj_factor"].notna().any():
        adj = wide_panel(panel, "adj_factor").reindex_like(close)
        px = close * adj.where(adj.notna() & (adj > 0), 1.0)
    else:
        px = close
    px = px.where(px > 0.0, np.nan)

    # 1. 120d price strength: Close / max120d(Close)
    max_120 = px.rolling(120, min_periods=60).max()
    f_str120 = (px / max_120.where(max_120 > 0.0, np.nan)).replace([np.inf, -np.inf], np.nan)

    # 2. Negative 20d mean turnover
    if "turnover_rate_f_pct" in panel.columns and panel["turnover_rate_f_pct"].notna().any():
        turn = wide_panel(panel, "turnover_rate_f_pct").reindex_like(close)
        f_low_turn20 = -turn.where(turn >= 0.0, np.nan).rolling(20, min_periods=10).mean()
    else:
        f_low_turn20 = pd.DataFrame(0.0, index=close.index, columns=close.columns)

    # 3. EP_pos = 1 / PE_TTM (PE > 0)
    if "pe_ttm" in panel.columns and panel["pe_ttm"].notna().any():
        pe = wide_panel(panel, "pe_ttm").reindex_like(close)
    elif "pe" in panel.columns and panel["pe"].notna().any():
        pe = wide_panel(panel, "pe").reindex_like(close)
    else:
        pe = pd.DataFrame(np.nan, index=close.index, columns=close.columns)
    f_ep = (1.0 / pe.where(pe > 0.0, np.nan)).replace([np.inf, -np.inf], np.nan).fillna(0.0)

    # 4. Exact PIT ROE_TTM = PB / PE_TTM clipped to [-0.5, 0.5]
    if "pb" in panel.columns and panel["pb"].notna().any():
        pb = wide_panel(panel, "pb").reindex_like(close)
        f_roe = (
            (pb.where(pb > 0.0, np.nan) / pe.where(pe > 0.0, np.nan))
            .replace([np.inf, -np.inf], np.nan)
            .clip(lower=-0.5, upper=0.5)
            .fillna(0.0)
        )
    else:
        f_roe = pd.DataFrame(0.0, index=close.index, columns=close.columns)

    # 5. Trailing dividend yield dv_ttm clipped to [0, 10]%
    if "dv_ttm" in panel.columns and panel["dv_ttm"].notna().any():
        dv = wide_panel(panel, "dv_ttm").reindex_like(close)
        f_dv = dv.replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(lower=0.0, upper=10.0)
    else:
        f_dv = pd.DataFrame(0.0, index=close.index, columns=close.columns)

    return {
        "dv": f_dv,
        "ep": f_ep,
        "roe": f_roe,
        "low_turn20": f_low_turn20,
        "str120": f_str120,
    }


def score_l3a_cross_section(
    factor_panels: dict[str, pd.DataFrame],
    day: pd.Timestamp,
    day_codes: list[str],
) -> pd.Series:
    """Compute exact L3a 5-factor rank-percentile composite on a single cross-section."""
    if not factor_panels or not day_codes:
        return pd.Series(dtype=float)

    cols: dict[str, pd.Series] = {}
    for key in ("dv", "ep", "roe", "low_turn20", "str120"):
        fp = factor_panels.get(key)
        if fp is None or day not in fp.index:
            return pd.Series(dtype=float)
        s = pd.to_numeric(fp.loc[day].reindex(day_codes), errors="coerce").replace([np.inf, -np.inf], np.nan)
        cols[key] = s.rank(pct=True)

    df = pd.DataFrame(cols).dropna()
    if df.empty:
        return pd.Series(dtype=float)

    comp = (
        0.25 * df["dv"]
        + 0.20 * df["ep"]
        + 0.20 * df["roe"]
        + 0.15 * df["low_turn20"]
        + 0.20 * df["str120"]
    )
    return comp.sort_values(ascending=False)


def _aggregate_tranche_weights(
    tranches: list[list[str]],
    tranche_scores: list[pd.Series],
) -> tuple[list[str], pd.Series, pd.Series]:
    """Equal-weight aggregate across active tranches."""
    active = [(tr, sc) for tr, sc in zip(tranches, tranche_scores) if len(tr) > 0]
    if not active:
        return [], pd.Series(dtype=float), pd.Series(dtype=float)

    tr_w = 1.0 / float(len(active))
    w_acc: dict[str, float] = {}
    s_acc: dict[str, list[float]] = {}
    for tr, sc in active:
        each_w = tr_w / float(len(tr))
        for sym in tr:
            w_acc[sym] = w_acc.get(sym, 0.0) + each_w
            s_acc.setdefault(sym, []).append(float(sc.get(sym, 0.0)))

    codes = sorted(w_acc.keys(), key=lambda c: (-w_acc[c], -float(np.mean(s_acc[c])), c))
    weights = pd.Series({c: w_acc[c] for c in codes}, dtype=float)
    w_sum = float(weights.sum())
    if w_sum > 0.0:
        weights = weights / w_sum
    scores = pd.Series({c: float(np.mean(s_acc[c])) for c in codes}, dtype=float)
    return codes, scores, weights


def build_l3a_div_roe_trend_buf(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider: MarketDataProvider,
    pool: str = "csi500_csi1000",
    top_n: int = TOP_N,
    exit_rank: int = EXIT_RANK,
    hold_days: int = HOLD_DAYS,
    n_tranches: int = 1,
    rebal_step: int = HOLD_DAYS,
    min_names: int = MIN_NAMES,
    max_industry_weight: float = MAX_INDUSTRY_WEIGHT,
    max_single_weight: float = MAX_SINGLE_WEIGHT,
    emit_daily: bool = False,
    review_calendar: ReviewCalendar | None = None,
    **kwargs,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build strictly causal L3a V3.0 signals for SAA."""
    del root, kwargs
    strict = review_calendar is not None and review_calendar.strict_replay
    if strict:
        if emit_daily or n_tranches * rebal_step != hold_days or n_tranches < 1:
            raise ValueError("strict replay requires a complete rotation of entry tranches")
        pools = ("csi500", "csi1000") if pool == "csi500_csi1000" else (pool,)
        codes, histories = review_pools(data_provider, pools, start, end)
    else:
        codes, hist = _load_union_codes_and_history(data_provider, pool, start, end)
    if not codes:
        return pd.DataFrame(), pd.DataFrame()

    panel, _ = load_price_panel(
        data_provider,
        start,
        end,
        stock_codes=codes,
        lookback_days=240,
        require_basics=True,
    )
    if strict:
        if panel.empty:
            raise ValueError("missing stock_daily for L3a replay")
        review_calendar.check_coverage(panel.trade_date, end, 119, "stock_daily")
        panel = panel.loc[panel.trade_date.isin(review_calendar.required_sessions(end, 119))].copy()
        for field in ("dv_ttm", "turnover_rate_f_pct", "pe_ttm", "pb"):
            if field not in panel:
                raise ValueError(f"missing L3a input {field}")
            warmup = 19 if field == "turnover_rate_f_pct" else 0
            review_calendar.check_coverage(panel.loc[panel[field].notna(), "trade_date"], end, warmup, field)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    # Load industry mapping (PIT industry_pit preferred, fallback stock_basic.industry)
    ind_pit = _icol = None
    ind_map: pd.Series | None = None
    try:
        ind_pit = data_provider.read("industry_pit", DataRequest.build(start=start, end=end, stock_codes=codes))
        if ind_pit is not None and not ind_pit.empty:
            _icol = "industry_l1" if "industry_l1" in ind_pit.columns else ("industry_l2" if "industry_l2" in ind_pit.columns else None)
            if _icol is not None:
                ind_map = (
                    ind_pit.sort_values("trade_date")
                    .drop_duplicates("stock_code", keep="last")
                    .set_index("stock_code")[_icol]
                    .fillna("UNKNOWN")
                )
    except Exception:
        ind_map = None
    if ind_map is None:
        try:
            sb = data_provider.read("stock_basic", DataRequest.build(start=start, end=end, stock_codes=codes))
            if sb is not None and not sb.empty and "industry" in sb.columns:
                ind_map = sb.drop_duplicates("stock_code").set_index("stock_code")["industry"].fillna("UNKNOWN")
        except Exception:
            ind_map = None

    if not strict:
        panel = apply_pool(panel, hist)
    if panel.empty:
        return pd.DataFrame(), pd.DataFrame()

    panel = mark_tradable_flags(panel, data_provider)
    panel = panel.sort_values(["stock_code", "trade_date"]).reset_index(drop=True)

    # Exclude sub-new stocks (<180 calendar days / <120 observed sessions when list_date absent)
    if "list_date" in panel.columns and panel["list_date"].notna().any():
        age_days = (pd.to_datetime(panel["trade_date"]) - pd.to_datetime(panel["list_date"], errors="coerce")).dt.days
        panel = panel.loc[age_days.isna() | (age_days >= 180)].copy()

    factor_panels = compute_l3a_factor_panels(panel)
    if not factor_panels:
        return pd.DataFrame(), pd.DataFrame()

    window = signal_window(panel, start)
    if strict:
        # Compute rolling features before the membership filter. A newly added
        # stock has a price history even when its index history just began.
        window = strict_members(window, histories, review_calendar.required_sessions(end, 0))
        window = window.loc[window["amount_cny"].gt(0) & window["volume_shares"].gt(0)]
        if "is_suspended" in window:
            window = window.loc[window["is_suspended"].eq(False)]
    if window.empty:
        return pd.DataFrame(), pd.DataFrame()

    tradable_win = window.loc[~window["is_st"].fillna(False)].copy()
    day_counts = tradable_win.groupby("trade_date")["stock_code"].nunique()
    valid_days = sorted(day_counts.loc[day_counts >= min_names].index.tolist())
    if not valid_days:
        return pd.DataFrame(), pd.DataFrame()

    n_tr = max(1, int(n_tranches))
    step = max(1, int(rebal_step))
    tranches: list[list[str]] = [[] for _ in range(n_tr)]
    tranche_scores: list[pd.Series] = [pd.Series(dtype=float) for _ in range(n_tr)]
    rot_idx = 0
    initialized = False

    active_roster: list[str] = []
    active_scores = pd.Series(dtype=float)
    active_weights = pd.Series(dtype=float)
    chosen_frames: list[pd.DataFrame] = []
    by_day = {d: grp for d, grp in tradable_win.groupby("trade_date", sort=True)}

    for idx_day, day in enumerate(valid_days):
        day_df = by_day.get(day)
        if day_df is None or len(day_df) < min_names:
            continue

        if review_calendar is not None:
            should_refresh = review_calendar.due(day, step)
            rot_idx = (review_calendar.index(day) // step) % n_tr
        else:
            should_refresh = (not initialized) or (idx_day % step == 0)
        if should_refresh:
            if strict:
                # The account sizes each entry at 1/n and expires it after
                # hold_days. Sending all active tranches would mix them twice.
                active_roster = []
            day_codes = day_df["stock_code"].drop_duplicates().tolist()
            day_ind = ind_map.reindex(day_codes) if ind_map is not None else None
            if review_calendar is not None:
                if ind_pit is None or ind_pit.empty or _icol is None:
                    raise ValueError("candidate requires point-in-time industries")
                known = ind_pit.loc[pd.to_datetime(ind_pit["trade_date"]) <= pd.Timestamp(day)]
                day_ind = (known.sort_values("trade_date").drop_duplicates("stock_code", keep="last")
                           .set_index("stock_code")[_icol].reindex(day_codes).fillna("UNKNOWN"))
            comp = score_l3a_cross_section(factor_panels, pd.Timestamp(day), day_codes)
            if len(comp) >= min_names:
                prev_held = set(tranches[rot_idx % n_tr]) if initialized else set()
                chosen_codes, chosen_scores, _ = select_buffered_with_industry_cap(
                    comp,
                    prev_held,
                    industry=day_ind,
                    top_n=top_n,
                    exit_rank=exit_rank,
                    min_names=min_names,
                    max_industry_weight=max_industry_weight,
                    max_single_weight=max_single_weight,
                    weight_scheme="equal",
                )
                if chosen_codes:
                    if strict:
                        tranches[rot_idx] = list(chosen_codes)
                        tranche_scores[rot_idx] = chosen_scores.copy()
                        initialized = True
                        active_roster, active_scores, active_weights = _aggregate_tranche_weights(
                            [tranches[rot_idx]], [tranche_scores[rot_idx]]
                        )
                    elif not initialized:
                        for k in range(n_tr):
                            tranches[k] = list(chosen_codes)
                            tranche_scores[k] = chosen_scores.copy()
                        rot_idx = 1 % n_tr
                        initialized = True
                    else:
                        slot = rot_idx % n_tr
                        tranches[slot] = list(chosen_codes)
                        tranche_scores[slot] = chosen_scores.copy()
                        rot_idx = (slot + 1) % n_tr
                    if not strict:
                        active_roster, active_scores, active_weights = _aggregate_tranche_weights(
                            tranches, tranche_scores
                        )

        if not active_roster:
            continue
        if not emit_daily and not should_refresh:
            continue

        day_sel = (
            day_df.loc[day_df["stock_code"].isin(active_roster)]
            .drop_duplicates("stock_code")
            .copy()
        )
        if day_sel.empty:
            continue
        day_sel["score"] = day_sel["stock_code"].map(active_scores).fillna(0.0).astype(float)
        w_mapped = day_sel["stock_code"].map(active_weights).fillna(0.0).astype(float)
        w_sum = float(w_mapped.sum())
        day_sel["raw_weight"] = (w_mapped / w_sum) if w_sum > 0.0 else (1.0 / float(len(day_sel)))
        chosen_frames.append(day_sel)

    selected = pd.concat(chosen_frames, ignore_index=True) if chosen_frames else pd.DataFrame()
    datasets = ["stock_daily", "daily_basic", "stock_basic"]
    if strict:
        datasets.extend(["industry_pit", "st_flags_pit"])
    if pool == "csi500_csi1000":
        datasets.extend(["universe_csi500_pit", "universe_csi1000_pit"])
    elif pool in ("csi500", "csi1000"):
        datasets.append(f"universe_{pool}_pit")

    signals, meta = emit_signals(
        selected,
        strategy_id=STRATEGY_ID,
        version=STRATEGY_VERSION,
        hold_days=hold_days,
        signal_type="window",
        source_artifact=STRATEGY_ID,
        defect_tags="static_st",
        beta_tag=pool,
        alpha_tag="l3a_div_ep_roe_lowturn20_str120",
        provider=data_provider,
        datasets=datasets,
    )
    if not signals.empty and "raw_weight" in selected.columns:
        w_df = selected[["trade_date", "stock_code", "raw_weight"]].copy()
        w_df["signal_date"] = pd.to_datetime(w_df["trade_date"]).dt.strftime("%Y-%m-%d")
        sig_key = pd.to_datetime(signals["signal_date"]).dt.strftime("%Y-%m-%d")
        w_map = w_df.set_index(["signal_date", "stock_code"])["raw_weight"]
        mapped = pd.Series(
            [w_map.get((d, s), np.nan) for d, s in zip(sig_key, signals["stock_code"])],
            index=signals.index,
            dtype=float,
        )
        valid_m = mapped.notna() & (mapped > 0.0)
        if valid_m.any():
            signals.loc[valid_m, "target_weight"] = mapped.loc[valid_m]
            denom = signals.groupby("signal_date")["target_weight"].transform("sum").replace(0.0, np.nan)
            signals["target_weight"] = (signals["target_weight"] / denom).fillna(signals["target_weight"])
    if not signals.empty:
        signals["tranche_divisor"] = (
            int(hold_days) if emit_daily else max(1, int(round(float(hold_days) / max(1, int(step)))))
        )
    return signals, meta
