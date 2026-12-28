from __future__ import annotations

import math

import numpy as np
import pandas as pd

from short_alpha_admission.data import require_unique


def _exit_tradable(
    bar: pd.Series,
    side: str = "long",
    block_limit_down: bool = True,
    block_suspended: bool = True,
) -> bool:
    if not bool(bar.get("_has_market_bar", True)):
        return False
    volume = pd.to_numeric(pd.Series([bar.get("volume")]), errors="coerce").iloc[0]
    if block_suspended and pd.notna(volume) and volume <= 0:
        return False
    close = pd.to_numeric(pd.Series([bar.get("close")]), errors="coerce").iloc[0]
    if str(side).lower() == "short":
        up_limit = pd.to_numeric(pd.Series([bar.get("up_limit")]), errors="coerce").iloc[0]
        return not (block_limit_down and pd.notna(up_limit) and pd.notna(close) and close >= up_limit - 0.005)
    down_limit = pd.to_numeric(pd.Series([bar.get("down_limit")]), errors="coerce").iloc[0]
    return not (block_limit_down and pd.notna(down_limit) and pd.notna(close) and close <= down_limit + 0.005)


def _check_stop_loss(
    close: float,
    entry_price: float,
    favorable_close: float,
    stop_loss_pct: float,
    trailing_stop_pct: float,
    side: str = "long",
) -> str | None:
    """Return stop-loss exit status if triggered, None otherwise.

    Parameters
    ----------
    close : float
        Current bar close price.
    entry_price : float
        Entry price of the tranche.
    peak_close : float
        Highest close seen since entry (inclusive).
    stop_loss_pct : float
        Fixed stop-loss threshold as fraction (e.g. 0.05 = 5% drop from entry).
    trailing_stop_pct : float
        Trailing stop threshold as fraction (e.g. 0.05 = 5% drop from peak).
    """
    if str(side).lower() == "short":
        if stop_loss_pct > 0 and entry_price > 0 and close >= entry_price * (1.0 + stop_loss_pct):
            return "stop_loss"
        if trailing_stop_pct > 0 and favorable_close > 0 and close >= favorable_close * (1.0 + trailing_stop_pct):
            return "trailing_stop"
    else:
        if stop_loss_pct > 0 and entry_price > 0 and close <= entry_price * (1.0 - stop_loss_pct):
            return "stop_loss"
        if trailing_stop_pct > 0 and favorable_close > 0 and close <= favorable_close * (1.0 - trailing_stop_pct):
            return "trailing_stop"
    return None


def _open_session_dates(prices: pd.DataFrame, calendar: pd.DataFrame | pd.Series | None) -> pd.DatetimeIndex:
    if calendar is None:
        values = prices["trade_date"]
    elif isinstance(calendar, pd.DataFrame):
        if "trade_date" not in calendar:
            raise ValueError("accounting calendar requires trade_date")
        values = calendar["trade_date"]
        if "is_open" in calendar:
            values = values.loc[pd.to_numeric(calendar["is_open"], errors="coerce").eq(1)]
    else:
        values = calendar
    dates = pd.to_datetime(values, errors="coerce")
    return pd.DatetimeIndex(dates.dropna().unique()).sort_values()


def _session_bars(
    stock_prices: pd.DataFrame,
    sessions: pd.DatetimeIndex,
    entry_date: pd.Timestamp,
    entry_price: float,
) -> pd.DataFrame:
    dates = sessions[sessions >= pd.Timestamp(entry_date).normalize()]
    if dates.empty:
        return pd.DataFrame()
    source = stock_prices.copy()
    source["trade_date"] = pd.to_datetime(source["trade_date"], errors="coerce").dt.normalize()
    source["_has_market_bar"] = True
    bars = pd.DataFrame({"trade_date": dates}).merge(
        source, on="trade_date", how="left", validate="one_to_one",
    )
    bars["_has_market_bar"] = bars["_has_market_bar"].fillna(False).astype(bool)
    bars["stock_code"] = bars.get("stock_code", pd.Series(index=bars.index, dtype=object)).ffill().bfill()
    close = pd.to_numeric(bars.get("close"), errors="coerce")
    bars["stale_price"] = close.isna() | (~bars["_has_market_bar"])
    bars["close"] = close.ffill().fillna(float(entry_price))
    if "volume" in bars:
        bars.loc[~bars["_has_market_bar"], "volume"] = 0.0
    return bars


def _bar_adjusted_return(
    raw_close_cur: float,
    prev_close: float,
    adj_cur: float,
    last_adj: float,
    pct_cur: float,
) -> float:
    """Compute ex-rights daily return for holding days (day_index >= 1).

    Uses ``adj_factor`` when available on both bars, falls back to exchange-
    reported ``pct_change`` (percentage points) when present on an active
    trading bar, and otherwise falls back to raw close-to-close return.
    """
    if math.isnan(raw_close_cur):  # suspended / forward-filled bar
        return 0.0
    if not math.isfinite(raw_close_cur) or raw_close_cur <= 0.0:
        return float("nan")
    if not prev_close or not math.isfinite(prev_close) or prev_close <= 0.0:
        return float("nan")
    if math.isfinite(adj_cur) and adj_cur > 0.0 and math.isfinite(last_adj) and last_adj > 0.0:
        return (raw_close_cur * adj_cur) / (prev_close * last_adj) - 1.0
    if math.isfinite(pct_cur):
        return pct_cur / 100.0
    return raw_close_cur / prev_close - 1.0


def _precompute_stock_sessions(
    prices: pd.DataFrame,
    sessions: pd.DatetimeIndex,
    block_exit_limit_down: bool,
    block_exit_suspended: bool,
) -> dict[str, tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, dict[str, np.ndarray]]]:
    """Pre-align each stock's close, corporate-action fields, and exit flags onto ``sessions``."""
    n_sessions = len(sessions)
    if n_sessions == 0 or prices.empty:
        return {}
    session_pos = pd.Series(np.arange(n_sessions, dtype=np.int64), index=sessions)
    work = prices.copy()
    work["_sidx"] = pd.to_datetime(work["trade_date"], errors="coerce").dt.normalize().map(session_pos)
    work = work.dropna(subset=["_sidx"])
    if work.empty:
        return {}
    work["_sidx"] = work["_sidx"].astype(np.int64)
    work["_close"] = pd.to_numeric(work.get("close"), errors="coerce")
    work["_open"] = pd.to_numeric(work["open"], errors="coerce") if "open" in work.columns else work["_close"]
    vol_col = "volume" if "volume" in work.columns else ("volume_shares" if "volume_shares" in work.columns else None)
    has_vol = vol_col is not None
    has_amt = "amount_cny" in work.columns or "amount" in work.columns
    if "vwap" in work.columns:
        vwap_s = pd.to_numeric(work["vwap"], errors="coerce")
        work["_vwap"] = vwap_s.where(np.isfinite(vwap_s) & vwap_s.gt(0.0)).fillna(work["_close"])
    elif has_amt and has_vol and vol_col is not None:
        amt_col = "amount_cny" if "amount_cny" in work.columns else "amount"
        amt_raw = pd.to_numeric(work[amt_col], errors="coerce")
        amt_s = amt_raw.where(np.isfinite(amt_raw) & (amt_raw > 0.0))
        vol_raw = pd.to_numeric(work[vol_col], errors="coerce")
        vol_s = vol_raw.where(np.isfinite(vol_raw) & (vol_raw > 0.0))
        calc_vwap = amt_s / vol_s
        work["_vwap"] = calc_vwap.where(np.isfinite(calc_vwap) & calc_vwap.gt(0.0)).fillna(work["_close"])
    else:
        work["_vwap"] = work["_close"]
    if has_vol and vol_col is not None:
        work["_vol"] = pd.to_numeric(work[vol_col], errors="coerce")
    has_down = "down_limit" in work.columns
    if has_down:
        work["_down"] = pd.to_numeric(work["down_limit"], errors="coerce")
    has_up = "up_limit" in work.columns
    if has_up:
        work["_up"] = pd.to_numeric(work["up_limit"], errors="coerce")
    has_adj = "adj_factor" in work.columns
    if has_adj:
        work["_adj"] = pd.to_numeric(work["adj_factor"], errors="coerce")
    has_pct = "pct_change" in work.columns
    if has_pct:
        work["_pct"] = pd.to_numeric(work["pct_change"], errors="coerce")

    aligned: dict[str, tuple] = {}
    for code, grp in work.groupby("stock_code", sort=False):
        idxs = grp["_sidx"].to_numpy(dtype=np.int64)
        raw_close = np.full(n_sessions, np.nan, dtype=np.float64)
        cvals = grp["_close"].to_numpy(dtype=np.float64)
        raw_close[idxs] = cvals
        raw_vwap = np.full(n_sessions, np.nan, dtype=np.float64)
        vpx = grp["_vwap"].to_numpy(dtype=np.float64)
        raw_vwap[idxs] = vpx
        raw_open = np.full(n_sessions, np.nan, dtype=np.float64)
        opx = grp["_open"].to_numpy(dtype=np.float64)
        raw_open[idxs] = opx

        adj_arr = np.full(n_sessions, np.nan, dtype=np.float64)
        if has_adj:
            adj_arr[idxs] = grp["_adj"].to_numpy(dtype=np.float64)

        pct_arr = np.full(n_sessions, np.nan, dtype=np.float64)
        if has_pct:
            pct_arr[idxs] = grp["_pct"].to_numpy(dtype=np.float64)

        ok_base = np.zeros(n_sessions, dtype=bool)
        ok_base[idxs] = True
        if block_exit_suspended and has_vol:
            vvals = grp["_vol"].to_numpy(dtype=np.float64)
            bad_vol = np.isfinite(vvals) & (vvals <= 0.0)
            if bad_vol.any():
                ok_base[idxs[bad_vol]] = False

        dvals = grp["_down"].to_numpy(dtype=np.float64) if (block_exit_limit_down and has_down) else None
        uvals = grp["_up"].to_numpy(dtype=np.float64) if (block_exit_limit_down and has_up) else None

        def _ok_pair(
            px_vals: np.ndarray,
            _ok_base: np.ndarray = ok_base,
            _dvals: np.ndarray | None = dvals,
            _uvals: np.ndarray | None = uvals,
            _idxs: np.ndarray = idxs,
        ) -> tuple[np.ndarray, np.ndarray]:
            ol = _ok_base.copy()
            if _dvals is not None:
                bd = np.isfinite(_dvals) & np.isfinite(px_vals) & (px_vals <= _dvals + 0.005)
                if bd.any():
                    ol[_idxs[bd]] = False
            os_ = _ok_base.copy()
            if _uvals is not None:
                bu = np.isfinite(_uvals) & np.isfinite(px_vals) & (px_vals >= _uvals - 0.005)
                if bu.any():
                    os_[_idxs[bu]] = False
            return ol, os_

        ok_long, ok_short = _ok_pair(cvals)
        ok_long_vwap, ok_short_vwap = _ok_pair(vpx)
        ok_long_open, ok_short_open = _ok_pair(opx)
        exit_models = {
            "close": (raw_close, ok_long, ok_short),
            "next_vwap": (raw_vwap, ok_long_vwap, ok_short_vwap),
            "next_open": (raw_open, ok_long_open, ok_short_open),
        }
        aligned[str(code)] = (raw_close, ok_long, ok_short, adj_arr, pct_arr, exit_models)
    return aligned


def daily_pnl(
    executions: pd.DataFrame,
    prices: pd.DataFrame,
    cost: float | None = None,
    max_exit_delay: int = 5,
    block_exit_limit_down: bool = True,
    block_exit_suspended: bool = True,
    calendar: pd.DataFrame | pd.Series | None = None,
    *,
    netted_rebalance: bool = False,
    untradable_terminal_haircut: float = 0.0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build a no-leverage rolling-tranche ledger from actual filled orders.

    Stop-loss and trailing-stop are read from the executions DataFrame columns
    ``stop_loss_pct`` and ``trailing_stop_pct`` (both default to 0.0 = no stop).
    Values are interpreted as fractions (e.g. 0.05 = 5% drawdown from entry / peak).

    When ``netted_rebalance=True``, same-day entry and exit flows on the same
    ``stock_code`` within a ``(strategy_id, strategy_version, scenario_id)``
    scope are netted before computing turnover and transaction costs, eliminating
    artificial wash-trade friction while keeping default strict-tranche behavior
    unchanged when ``False``.
    """
    if executions.empty:
        return pd.DataFrame(), pd.DataFrame()
    p = require_unique(prices.copy(), ["stock_code", "trade_date"], "accounting price panel")
    p = p.sort_values(["stock_code", "trade_date"])
    sessions = _open_session_dates(p, calendar)
    n_sessions = len(sessions)
    session_dates = list(sessions)
    session_arr = sessions.to_numpy(dtype="datetime64[ns]")
    stock_sessions = _precompute_stock_sessions(
        p, sessions, block_exit_limit_down, block_exit_suspended,
    )
    holdings: list[dict[str, object]] = []
    tradable = executions[executions["can_enter"] & executions["filled_weight"].gt(0)].copy()
    if tradable.empty:
        return pd.DataFrame(), pd.DataFrame()

    has_side = "side" in tradable.columns
    has_stop = "stop_loss_pct" in tradable.columns
    has_trail = "trailing_stop_pct" in tradable.columns
    ma_cache: dict[tuple[str, int], np.ndarray] = {}
    has_tranche_id = "tranche_id" in tradable.columns
    has_exit_cost = "exit_cost" in tradable.columns
    has_scenario = "scenario_id" in tradable.columns
    has_cap = "capital_base_cny" in tradable.columns

    for sequence, order in enumerate(tradable.itertuples(index=False), start=1):
        code = str(order.stock_code)
        stock_data = stock_sessions.get(code)
        if stock_data is None:
            continue
        raw_close, ok_long, ok_short, adj_arr, pct_arr, exit_models = stock_data
        entry_dt = pd.Timestamp(order.entry_date).normalize()
        start_idx = int(np.searchsorted(session_arr, entry_dt.to_datetime64(), side="left"))
        rem_len = n_sessions - start_idx
        if rem_len <= 0:
            continue

        entry_price = float(order.entry_price)
        side = str(getattr(order, "side", "long")).lower() if has_side else "long"
        # Concatenating historical and new fills creates nulls on older rows.
        # Preserve their original close exit and absence of a moving-average stop.
        model = getattr(order, "exit_model", None)
        order_exit_model = "close" if pd.isna(model) else str(model or "close")
        exit_px_arr, ok_long_eff, ok_short_eff = exit_models.get(order_exit_model, exit_models["close"])
        ok_arr = ok_short_eff if side == "short" else ok_long_eff

        # China A-share T+1 rule: shares bought on entry_date (bar 0) cannot
        # exit on the same session; earliest legal scheduled exit is bar 1.
        scheduled_exit_index = max(1, int(order.hold_days) - 1)
        exit_bar_index = min(rem_len - 1, scheduled_exit_index)
        if rem_len <= scheduled_exit_index:
            exit_status = "open_at_end"
        elif bool(ok_arr[start_idx + scheduled_exit_index]):
            exit_status = "scheduled"
            exit_bar_index = scheduled_exit_index
        else:
            last_allowed = min(rem_len - 1, scheduled_exit_index + max_exit_delay)
            executable = None
            for idx in range(scheduled_exit_index + 1, last_allowed + 1):
                if bool(ok_arr[start_idx + idx]):
                    executable = idx
                    break
            if executable is not None:
                exit_status = "delayed_exit"
                exit_bar_index = executable
            else:
                resumed = None
                for idx in range(last_allowed + 1, rem_len):
                    if bool(ok_arr[start_idx + idx]):
                        resumed = idx
                        break
                if resumed is not None:
                    exit_status = "delayed_exit_after_max_delay"
                    exit_bar_index = resumed
                else:
                    exit_status = "scheduled_exit_pending_untradable"
                    exit_bar_index = rem_len - 1

        stop_loss_pct = float(getattr(order, "stop_loss_pct", 0.0)) if has_stop else 0.0
        trailing_stop_pct = float(getattr(order, "trailing_stop_pct", 0.0)) if has_trail else 0.0
        window = getattr(order, "ma_stop_window", None)
        ma_stop_window = 0 if window is None or pd.isna(window) else int(window)

        tranche_id = (
            str(order.tranche_id)
            if has_tranche_id
            else f"{order.strategy_id}:{order.strategy_version}:{order.signal_date:%Y%m%d}:{code}:{sequence}"
        )
        filled_w = float(order.filled_weight)
        req_notional = float(order.requested_notional)
        fill_notional = float(order.filled_notional)
        scenario_id = getattr(order, "scenario_id", "default") if has_scenario else "default"
        cap_base = float(getattr(order, "capital_base_cny", 1.0)) if has_cap else 1.0

        if cost is not None:
            entry_cost_rate = exit_cost_rate = float(cost)
        else:
            entry_cost_rate = float(order.entry_cost / filled_w)
            exit_cost_rate = float((order.exit_cost if has_exit_cost else order.entry_cost) / filled_w)

        stop_trigger_date = pd.NaT
        stop_exit_reason = ""
        ma_arr: np.ndarray | None = None
        if ma_stop_window > 0:
            cache_key = (code, ma_stop_window)
            ma_arr = ma_cache.get(cache_key)
            if ma_arr is None:
                # Strictly causal rolling mean of split/dividend-adjusted closes
                # (uses adj_arr when positive/finite, falling back to raw_close).
                adj_close_arr = np.where(
                    np.isfinite(adj_arr) & (adj_arr > 0.0) & np.isfinite(raw_close),
                    raw_close * adj_arr,
                    raw_close,
                )
                s_close = pd.Series(adj_close_arr, dtype="float64")
                ma_arr = s_close.rolling(ma_stop_window, min_periods=ma_stop_window).mean().to_numpy(dtype=np.float64)
                ma_cache[cache_key] = ma_arr

        if stop_loss_pct > 0.0 or trailing_stop_pct > 0.0 or ma_stop_window > 0:
            adj_nav = 1.0
            favorable_nav = 1.0
            ffill_c = entry_price
            prev_c = entry_price
            last_adj = float("nan")
            check_end = min(scheduled_exit_index, rem_len)
            for day_index in range(check_end):
                spos = start_idx + day_index
                rc = raw_close[spos]
                adj_cur = adj_arr[spos]
                pct_cur = pct_arr[spos]
                if rc == rc:  # fast finite/not-NaN check
                    ffill_c = float(rc)
                close = ffill_c
                if day_index == 0:
                    bar_ret = close / entry_price - 1.0 if (math.isfinite(entry_price) and entry_price > 0.0) else float("nan")
                else:
                    bar_ret = _bar_adjusted_return(rc, prev_c, adj_cur, last_adj, pct_cur)
                if bar_ret == bar_ret:
                    adj_nav *= 1.0 + bar_ret
                prev_c = close
                if adj_cur == adj_cur and adj_cur > 0.0:
                    last_adj = float(adj_cur)
                favorable_nav = min(favorable_nav, adj_nav) if side == "short" else max(favorable_nav, adj_nav)
                stop_triggered = _check_stop_loss(
                    adj_nav, 1.0, favorable_nav, stop_loss_pct, trailing_stop_pct, side,
                )
                if not stop_triggered and ma_arr is not None and rc == rc:
                    ma_val = ma_arr[spos]
                    cmp_close = (
                        float(rc) * float(adj_cur)
                        if (adj_cur == adj_cur and adj_cur > 0.0)
                        else float(rc)
                    )
                    if ma_val == ma_val and ma_val > 0.0:
                        if side == "short":
                            if cmp_close > ma_val:
                                stop_triggered = f"ma{ma_stop_window}_stop"
                        else:
                            if cmp_close < ma_val:
                                stop_triggered = f"ma{ma_stop_window}_stop"
                if stop_triggered:
                    stop_trigger_date = session_dates[spos]
                    first_exit = day_index + 1
                    if first_exit >= rem_len:
                        exit_status = "open_at_end"
                        exit_bar_index = rem_len - 1
                        stop_exit_reason = f"{stop_triggered}_pending_next_session"
                        break
                    last_exit = min(rem_len - 1, first_exit + max_exit_delay)
                    executable = None
                    for idx in range(first_exit, last_exit + 1):
                        if bool(ok_arr[start_idx + idx]):
                            executable = idx
                            break
                    if executable is not None:
                        exit_status = stop_triggered if executable == first_exit else f"{stop_triggered}_delayed"
                        exit_bar_index = executable
                        stop_exit_reason = "next_tradable_bar"
                    else:
                        resumed = None
                        for idx in range(last_exit + 1, rem_len):
                            if bool(ok_arr[start_idx + idx]):
                                resumed = idx
                                break
                        if resumed is not None:
                            exit_status = f"{stop_triggered}_delayed_after_max_delay"
                            exit_bar_index = resumed
                            stop_exit_reason = "resumed_after_max_exit_delay"
                        else:
                            exit_status = f"{stop_triggered}_pending_untradable"
                            exit_bar_index = rem_len - 1
                            stop_exit_reason = "no_tradable_bar_within_max_exit_delay"
                    break

        pending_exit = exit_status == "open_at_end" or exit_status.endswith("pending_untradable")
        final_ledger_index = rem_len - 1 if pending_exit else exit_bar_index
        recorded_exit_date = pd.NaT if pending_exit else session_dates[start_idx + exit_bar_index]
        previous_price = entry_price
        ffill_c = entry_price
        last_adj = float("nan")
        is_short = side == "short"
        strat_id = order.strategy_id
        strat_ver = order.strategy_version
        sig_dt = order.signal_date
        ent_dt = order.entry_date
        not_open_end = exit_status != "open_at_end"
        entry_cost_val = entry_cost_rate * filled_w
        exit_cost_val = exit_cost_rate * filled_w

        cum_mult = 1.0
        for day_index in range(final_ledger_index + 1):
            spos = start_idx + day_index
            rc = raw_close[spos]
            adj_cur = adj_arr[spos]
            pct_cur = pct_arr[spos]
            if rc == rc:
                ffill_c = float(rc)
            close = ffill_c
            is_exit = day_index == exit_bar_index and not pending_exit
            bar_px = rc
            if is_exit and order_exit_model != "close":
                epx = exit_px_arr[spos]
                if epx == epx:
                    bar_px = epx
                    close = float(epx)

            if day_index == 0:
                price_return = close / previous_price - 1.0 if (math.isfinite(previous_price) and previous_price > 0.0) else np.nan
            else:
                price_return = _bar_adjusted_return(bar_px, previous_price, adj_cur, last_adj, pct_cur)
            gross_return = -price_return if is_short else price_return
            terminal_haircut_loss = 0.0
            is_untradable_terminal = (
                exit_status.endswith("pending_untradable")
                and day_index == final_ledger_index
                and untradable_terminal_haircut > 0.0
            )
            if is_untradable_terminal:
                haircut = min(max(float(untradable_terminal_haircut), 0.0), 1.0)
                if np.isfinite(gross_return):
                    gross_return = (1.0 + gross_return) * (1.0 - haircut) - 1.0
                else:
                    gross_return = -haircut
                terminal_haircut_loss = haircut * filled_w
            mtm_start = cum_mult
            if np.isfinite(gross_return):
                cum_mult = max(0.0, cum_mult * (1.0 + gross_return))
            previous_price = close
            if adj_cur == adj_cur and adj_cur > 0.0:
                last_adj = float(adj_cur)
            e_cost = entry_cost_val if day_index == 0 else 0.0
            x_cost = exit_cost_val * cum_mult if not_open_end and is_exit else 0.0
            gross_contrib = gross_return * filled_w

            holdings.append(
                {
                    "tranche_id": tranche_id,
                    "strategy_id": strat_id,
                    "strategy_version": strat_ver,
                    "signal_date": sig_dt,
                    "entry_date": ent_dt,
                    "exit_date": recorded_exit_date,
                    "exit_status": exit_status,
                    "stop_trigger_date": stop_trigger_date,
                    "stop_exit_reason": stop_exit_reason,
                    "trade_date": session_dates[spos],
                    "stock_code": code,
                    "weight": filled_w,
                    "requested_notional": req_notional,
                    "filled_notional": fill_notional,
                    "entry_requested_notional": req_notional if day_index == 0 else 0.0,
                    "entry_filled_notional": fill_notional if day_index == 0 else 0.0,
                    "exit_filled_notional": fill_notional if not_open_end and is_exit else 0.0,
                    "scenario_id": scenario_id,
                    "capital_base_cny": cap_base,
                    "gross_contribution": gross_contrib,
                    "terminal_haircut_loss": terminal_haircut_loss,
                    "_mtm_start": mtm_start,
                    "entry_cost": e_cost,
                    "exit_cost": x_cost,
                    "net_contribution": gross_contrib - e_cost - x_cost,
                    "day_index": day_index,
                }
            )

    ledger = pd.DataFrame(holdings)
    if ledger.empty:
        return pd.DataFrame(), ledger
    # Allocate capital chronologically.  The old implementation scaled the
    # whole ledger by its full-history maximum, which leaked future congestion
    # into earlier NAV.  Here only newly opened tranches are clipped, while
    # existing fills remain immutable.
    ledger["capital_scale_factor"] = 1.0
    ledger["capital_limit_reason"] = ""
    grouping = ["strategy_id", "strategy_version", "scenario_id"]
    scale_columns = ["weight", "gross_contribution", "entry_cost", "exit_cost", "net_contribution",
                     "filled_notional", "entry_filled_notional", "exit_filled_notional"]
    # Maintain active capital with tranche entry/exit events.  The previous
    # implementation rebuilt a full DataFrame mask for every date and then
    # rescanned the entire ledger for every tranche.  On a multi-year,
    # multi-strategy run that is quadratic in ledger size.  Event accounting
    # is equivalent: a tranche contributes from entry through exit inclusive,
    # and is removed before the first date after its exit.
    for _, scoped in ledger.groupby(grouping, sort=False):
        scope_index = scoped.index
        tranche_info = (
            scoped.sort_values("trade_date")
            .groupby("tranche_id", sort=False)
            .agg(entry_date=("entry_date", "first"), exit_date=("exit_date", "last"),
                 base_weight=("weight", "first"))
        )
        tranche_info["entry_date"] = pd.to_datetime(tranche_info["entry_date"]).astype("datetime64[ns]")
        tranche_info["exit_date"] = pd.to_datetime(tranche_info["exit_date"]).astype("datetime64[ns]")
        # ``NaT`` is the canonical ledger marker for an open tranche.  For
        # capital-allocation events it must behave like an exit in the
        # indefinite future, otherwise comparisons against ``NaT`` expire the
        # tranche immediately and allow later entries to reuse occupied cash.
        tranche_info["allocation_exit_date"] = tranche_info["exit_date"].fillna(pd.Timestamp.max)
        opening_dates = tranche_info.groupby("entry_date", sort=True).groups
        expiry_order = sorted(
            tranche_info.index,
            key=lambda tid: tranche_info.at[tid, "allocation_exit_date"],
        )
        dates = sorted(pd.to_datetime(scoped["trade_date"]).unique())
        factors: dict[object, float] = {}
        active_weight = 0.0
        expiry_cursor = 0
        for trade_date in dates:
            trade_date = pd.Timestamp(trade_date)
            while expiry_cursor < len(expiry_order):
                tranche_id = expiry_order[expiry_cursor]
                if tranche_info.at[tranche_id, "allocation_exit_date"] >= trade_date:
                    break
                active_weight -= float(tranche_info.at[tranche_id, "base_weight"]) * factors.get(tranche_id, 1.0)
                expiry_cursor += 1
            tranche_ids = list(opening_dates.get(trade_date, []))
            if not tranche_ids:
                continue
            requested = sum(float(tranche_info.at[tranche_id, "base_weight"]) for tranche_id in tranche_ids)
            available = max(0.0, 1.0 - active_weight)
            factor = min(1.0, available / requested) if requested > 0 else 1.0
            for tranche_id in tranche_ids:
                factors[tranche_id] = factor
            active_weight += requested * factor

        row_factors = ledger.loc[scope_index, "tranche_id"].map(factors).fillna(1.0).astype(float)
        ledger.loc[scope_index, "capital_scale_factor"] = row_factors.to_numpy()
        clipped = row_factors.lt(1.0).to_numpy()
        if clipped.any():
            clipped_index = scope_index[clipped]
            ledger.loc[clipped_index, "capital_limit_reason"] = "ENTRY_CASH_CLIPPED"
        scaled = ledger.loc[scope_index, scale_columns].mul(row_factors.to_numpy(), axis=0)
        ledger.loc[scope_index, scale_columns] = scaled.to_numpy()
    ledger["allocated_weight"] = ledger["weight"]
    # Safety-net chronological enforcement: recompute live usage on each date
    # in sorted order and scale only tranches opening on ``trade_date`` (or,
    # if none opened on ``trade_date``, only rows on or after ``trade_date``)
    # so prior historical dates' NAV remain strictly immutable and multi-day
    # congested tranches are never double-scaled.
    excess_keys = (
        ledger.groupby([*grouping, "trade_date"], sort=True)["weight"]
        .sum()
    )
    for keys in excess_keys[excess_keys > 1.0].index:
        *scope_keys, trade_date = keys
        scope_mask = np.ones(len(ledger), dtype=bool)
        for column, value in zip(grouping, scope_keys):
            scope_mask &= ledger[column].eq(value).to_numpy()
        day_mask = scope_mask & ledger["trade_date"].eq(trade_date).to_numpy()
        current_used = float(ledger.loc[day_mask, "weight"].sum())
        if current_used <= 1.0 + 1e-12:
            continue
        opening_day_mask = day_mask & ledger["entry_date"].eq(trade_date).to_numpy()
        opening_weight = float(ledger.loc[opening_day_mask, "weight"].sum())
        existing_weight = current_used - opening_weight
        if opening_weight > 1e-12 and existing_weight <= 1.0 + 1e-12:
            tranche_ids = ledger.loc[opening_day_mask, "tranche_id"].drop_duplicates().tolist()
            affected = scope_mask & ledger["tranche_id"].isin(tranche_ids).to_numpy()
            factor = max(0.0, 1.0 - existing_weight) / opening_weight
        else:
            tranche_ids = ledger.loc[day_mask, "tranche_id"].drop_duplicates().tolist()
            affected = (
                scope_mask
                & ledger["tranche_id"].isin(tranche_ids).to_numpy()
                & ledger["trade_date"].ge(trade_date).to_numpy()
            )
            factor = 1.0 / current_used
        ledger.loc[affected, "capital_scale_factor"] *= factor
        ledger.loc[affected, "capital_limit_reason"] = "ENTRY_CASH_CLIPPED"
        scaled = ledger.loc[affected, scale_columns].mul(factor)
        ledger.loc[affected, scale_columns] = scaled.to_numpy()
    ledger["allocated_weight"] = ledger["weight"]
    rows: list[dict[str, object]] = []
    # Keep scenarios independent: each scenario is a separate counterfactual
    # ledger with its own capital budget.  Merging them here would double-count
    # weights across scenarios and falsely trip the one-capital-unit guard.
    for (sid, version, scenario_id), scope_df in ledger.groupby(
        ["strategy_id", "strategy_version", "scenario_id"], sort=True
    ):
        g_nav = 1.0
        entry_nav: dict[object, float] = {}
        for trade_date, group in scope_df.groupby("trade_date", sort=True):
            capital_usage = float(group["weight"].sum())
            if capital_usage > 1.000001:
                raise ValueError(f"capital scaling failed for {sid}/{version} on {trade_date.date()}: {capital_usage:.6f}")
            for tid in group["tranche_id"]:
                if tid not in entry_nav:
                    entry_nav[tid] = g_nav
            nav_ratio = group["tranche_id"].map(entry_nav).to_numpy(dtype=np.float64) / g_nav
            mtm_start_arr = group["_mtm_start"].to_numpy(dtype=np.float64)
            day_gross = float((group["gross_contribution"].to_numpy(dtype=np.float64) * nav_ratio * mtm_start_arr).sum())
            day_entry_cost = float(group["entry_cost"].sum())
            day_exit_cost = float((group["exit_cost"].to_numpy(dtype=np.float64) * nav_ratio).sum())
            day_net = day_gross - day_entry_cost - day_exit_cost
            if np.isfinite(day_gross):
                g_nav = max(1e-12, g_nav * (1.0 + day_gross))
            rows.append(
                {
                    "strategy_id": sid,
                    "strategy_version": version,
                    "scenario_id": str(scenario_id),
                    "trade_date": trade_date,
                    "gross_return": day_gross,
                    "entry_cost_return": day_entry_cost,
                    "exit_cost_return": day_exit_cost,
                    "net_return": day_net,
                    "benchmark_return": np.nan,
                    "net_excess": np.nan,
                    "capital_usage": capital_usage,
                    "cash_weight": 1.0 - capital_usage,
                    "active_positions": int(group["stock_code"].nunique()),
                    "active_tranches": int(group["tranche_id"].nunique()),
                    "capital_scale_factor": float(group["capital_scale_factor"].min()),
                    "requested_notional": float(group.get("entry_requested_notional", pd.Series(dtype=float)).sum()),
                    "filled_notional": float(group.get("entry_filled_notional", pd.Series(dtype=float)).sum()),
                    "exit_filled_notional": float(group.get("exit_filled_notional", pd.Series(dtype=float)).sum()),
                    "capital_base_cny": float(group.get("capital_base_cny", pd.Series([1.0])).max()),
                }
            )
    ledger = ledger.drop(columns=["_mtm_start"])
    daily = pd.DataFrame(rows).sort_values(
        ["strategy_id", "strategy_version", "scenario_id", "trade_date"]
    ).reset_index(drop=True)
    if netted_rebalance:
        netted = compute_netted_turnover(ledger)
        if not netted.empty:
            daily = daily.merge(
                netted,
                on=["strategy_id", "strategy_version", "scenario_id", "trade_date"],
                how="left",
            )
            daily["filled_notional"] = daily["net_entry_notional"].fillna(daily["filled_notional"])
            daily["exit_filled_notional"] = daily["net_exit_notional"].fillna(daily["exit_filled_notional"])
            daily["entry_cost_return"] = daily["net_entry_cost"].fillna(daily["entry_cost_return"])
            daily["exit_cost_return"] = daily["net_exit_cost"].fillna(daily["exit_cost_return"])
            daily["wash_trade_eliminated_weight"] = daily["wash_overlap_weight"].fillna(0.0)
            daily["net_return"] = (
                daily["gross_return"] - daily["entry_cost_return"] - daily["exit_cost_return"]
            )
            daily = daily.drop(
                columns=[
                    "net_entry_notional", "net_exit_notional",
                    "net_entry_cost", "net_exit_cost", "wash_overlap_weight",
                ]
            )
    capital = daily["capital_base_cny"].replace(0, np.nan)
    daily["entry_turnover"] = (daily["filled_notional"] / capital).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    daily["exit_turnover"] = (daily["exit_filled_notional"] / capital).replace([np.inf, -np.inf], np.nan).fillna(0.0)
    daily["gross_turnover"] = daily["entry_turnover"] + daily["exit_turnover"]
    # Canonical turnover is reported on a one-way basis.
    daily["one_way_turnover"] = daily["gross_turnover"] / 2.0
    daily["turnover"] = daily["one_way_turnover"]
    daily["nav"] = daily.groupby(
        ["strategy_id", "strategy_version", "scenario_id"]
    )["net_return"].transform(lambda x: (1 + x).cumprod())
    return daily, ledger


def compute_netted_turnover(ledger: pd.DataFrame) -> pd.DataFrame:
    """Compute per-day netted entry/exit notionals and costs from a tranche ledger.

    When an existing tranche exits a ``stock_code`` on the same ``trade_date``
    that a new tranche enters the same ``stock_code`` within the same
    ``(strategy_id, strategy_version, scenario_id)`` scope, the overlapping
    weight ``min(gross_entry_w, gross_exit_w)`` is netted away so backtests can
    measure true netted turnover without wash-trade inflation.
    """
    columns = [
        "strategy_id", "strategy_version", "scenario_id", "trade_date",
        "net_entry_notional", "net_exit_notional",
        "net_entry_cost", "net_exit_cost", "wash_overlap_weight",
    ]
    if ledger is None or ledger.empty:
        return pd.DataFrame(columns=columns)
    work = ledger.copy()
    work["scenario_id"] = work["scenario_id"].astype(str)
    is_entry = pd.to_numeric(work.get("day_index", -1), errors="coerce").eq(0)
    is_exit = pd.to_numeric(work.get("exit_filled_notional", 0.0), errors="coerce").gt(0.0)
    w_num = pd.to_numeric(work["weight"], errors="coerce").fillna(0.0)
    work["_entry_w"] = np.where(is_entry, w_num, 0.0)
    work["_exit_w"] = np.where(is_exit, w_num, 0.0)
    work["_entry_notional"] = pd.to_numeric(work.get("entry_filled_notional", 0.0), errors="coerce").fillna(0.0)
    work["_exit_notional"] = pd.to_numeric(work.get("exit_filled_notional", 0.0), errors="coerce").fillna(0.0)
    work["_entry_cost"] = pd.to_numeric(work.get("entry_cost", 0.0), errors="coerce").fillna(0.0)
    work["_exit_cost"] = pd.to_numeric(work.get("exit_cost", 0.0), errors="coerce").fillna(0.0)

    by_stock = work.groupby(
        ["strategy_id", "strategy_version", "scenario_id", "trade_date", "stock_code"],
        as_index=False,
    ).agg(
        gross_entry_w=("_entry_w", "sum"),
        gross_exit_w=("_exit_w", "sum"),
        gross_entry_notional=("_entry_notional", "sum"),
        gross_exit_notional=("_exit_notional", "sum"),
        gross_entry_cost=("_entry_cost", "sum"),
        gross_exit_cost=("_exit_cost", "sum"),
    )
    overlap = np.minimum(by_stock["gross_entry_w"], by_stock["gross_exit_w"])
    net_entry_w = by_stock["gross_entry_w"] - overlap
    net_exit_w = by_stock["gross_exit_w"] - overlap
    entry_scale = np.where(by_stock["gross_entry_w"] > 1e-12, net_entry_w / by_stock["gross_entry_w"], 0.0)
    exit_scale = np.where(by_stock["gross_exit_w"] > 1e-12, net_exit_w / by_stock["gross_exit_w"], 0.0)

    by_stock["net_entry_notional"] = by_stock["gross_entry_notional"] * entry_scale
    by_stock["net_exit_notional"] = by_stock["gross_exit_notional"] * exit_scale
    by_stock["net_entry_cost"] = by_stock["gross_entry_cost"] * entry_scale
    by_stock["net_exit_cost"] = by_stock["gross_exit_cost"] * exit_scale
    by_stock["wash_overlap_weight"] = overlap

    daily_net = by_stock.groupby(
        ["strategy_id", "strategy_version", "scenario_id", "trade_date"],
        as_index=False,
    ).agg(
        net_entry_notional=("net_entry_notional", "sum"),
        net_exit_notional=("net_exit_notional", "sum"),
        net_entry_cost=("net_entry_cost", "sum"),
        net_exit_cost=("net_exit_cost", "sum"),
        wash_overlap_weight=("wash_overlap_weight", "sum"),
    )
    return daily_net[columns]


def calendarize_daily(
    daily: pd.DataFrame,
    calendar: pd.DataFrame,
    benchmark: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Fill inactive trading days so sparse strategies use a real calendar."""
    if daily.empty or calendar.empty:
        return daily.copy()
    dates = pd.DataFrame({"trade_date": pd.to_datetime(calendar["trade_date"]).drop_duplicates().sort_values()})
    key_columns = ["strategy_id", "strategy_version"]
    if "scenario_id" in daily.columns:
        key_columns.append("scenario_id")
    keys = daily[key_columns].drop_duplicates()
    grid = keys.assign(_key=1).merge(dates.assign(_key=1), on="_key").drop(columns="_key")
    out = grid.merge(daily, on=[*key_columns, "trade_date"], how="left")
    numeric_zero = ["gross_return", "entry_cost_return", "exit_cost_return", "net_return", "net_excess",
                    "full_benchmark_excess", "capital_matched_excess", "turnover", "requested_notional",
                    "filled_notional", "exit_filled_notional", "entry_turnover", "exit_turnover",
                    "gross_turnover", "one_way_turnover"]
    for col in numeric_zero:
        if col in out:
            out[col] = out[col].fillna(0.0)
    for col in ["capital_usage", "active_positions", "active_tranches"]:
        if col in out:
            out[col] = out[col].fillna(0.0)
    if "cash_weight" in out:
        out["cash_weight"] = out["cash_weight"].fillna(1.0)
    if benchmark is not None and not benchmark.empty:
        b = benchmark[["trade_date", "daily_return"]].copy()
        b["trade_date"] = pd.to_datetime(b["trade_date"])
        out = out.drop(columns=["benchmark_return"], errors="ignore").merge(b, on="trade_date", how="left")
        out = out.rename(columns={"daily_return": "benchmark_return"})
        out["net_excess"] = out["net_return"] - out["benchmark_return"].fillna(0.0)
        out["full_benchmark_excess"] = out["net_excess"]
        out["capital_matched_excess"] = out["net_return"] - out["capital_usage"] * out["benchmark_return"].fillna(0.0)
    if "capital_base_cny" in out:
        out["capital_base_cny"] = out["capital_base_cny"].ffill().bfill()
        capital = out["capital_base_cny"].replace(0, np.nan)
        out["entry_turnover"] = (out["filled_notional"] / capital).replace([np.inf, -np.inf], np.nan).fillna(0.0)
        exits = out["exit_filled_notional"] if "exit_filled_notional" in out else pd.Series(0.0, index=out.index)
        out["exit_turnover"] = (exits / capital).replace([np.inf, -np.inf], np.nan).fillna(0.0)
        out["gross_turnover"] = out["entry_turnover"] + out["exit_turnover"]
        out["one_way_turnover"] = out["gross_turnover"] / 2.0
        out["turnover"] = out["one_way_turnover"]
    nav_keys = ["strategy_id", "strategy_version"] + (["scenario_id"] if "scenario_id" in out.columns else [])
    out["nav"] = out.groupby(nav_keys)['net_return'].transform(lambda x: (1 + x).cumprod())
    return out.sort_values([*nav_keys, "trade_date"]).reset_index(drop=True)
