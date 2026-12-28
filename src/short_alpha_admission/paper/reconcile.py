from __future__ import annotations

from collections import Counter

import numpy as np
import pandas as pd


def paper_deviation_attribution(
    paper_pnl: pd.DataFrame,
    backtest_pnl: pd.DataFrame | None = None,
    paper_fills: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Per-strategy, per-trade-date breakdown of model vs paper return gap.

    Parameters
    ----------
    paper_pnl : pd.DataFrame
        Daily paper PnL with columns (strategy_id, trade_date, net_return,
        model_entry_price, paper_entry_price, paper_slippage_pnl_impact, ...).
    backtest_pnl : pd.DataFrame, optional
        Daily backtest PnL with columns (strategy_id, trade_date, net_return).
    paper_fills : pd.DataFrame, optional
        Paper fill records with columns (strategy_id, stock_code, entry_date,
        fill_ratio, ref_price, paper_fill_price).

    Returns
    -------
    pd.DataFrame with columns:
        strategy_id, trade_date, model_return, paper_return, total_gap,
        slippage_contribution, fill_ratio_contribution, rejection_contribution,
        timing_contribution, unexplained
    """
    if paper_pnl.empty or not {"trade_date", "strategy_id"}.issubset(paper_pnl.columns):
        return pd.DataFrame()

    paper = paper_pnl.copy()
    paper["trade_date"] = pd.to_datetime(paper["trade_date"], format="mixed", errors="coerce")
    paper = paper.dropna(subset=["trade_date"])
    if paper.empty:
        return pd.DataFrame()

    backtest_lookup: dict[tuple[str, pd.Timestamp], float] = {}
    if backtest_pnl is not None and not backtest_pnl.empty and {"strategy_id", "trade_date", "net_return"}.issubset(backtest_pnl.columns):
        bt = backtest_pnl.copy()
        bt["trade_date"] = pd.to_datetime(bt["trade_date"], errors="coerce")
        for _, brow in bt.dropna(subset=["trade_date"]).iterrows():
            backtest_lookup[(str(brow["strategy_id"]), pd.Timestamp(brow["trade_date"]).normalize())] = float(brow["net_return"])

    rows = []
    for (sid), group in paper.groupby("strategy_id"):
        group = group.sort_values("trade_date")
        for _, row in group.iterrows():
            td = row["trade_date"]

            # Model return: prefer explicit model_return, then backtest_pnl,
            # then entry-price ratio reconstruction.
            raw_model = row.get("model_return", np.nan)
            raw_paper = row.get("net_return", np.nan)
            model_return = float(raw_model) if pd.notna(raw_model) else np.nan
            paper_return = float(raw_paper) if pd.notna(raw_paper) else np.nan
            if pd.isna(model_return):
                bt_val = backtest_lookup.get((str(sid), pd.Timestamp(td).normalize()))
                if bt_val is not None:
                    model_return = float(bt_val)
            if pd.isna(model_return) and "model_entry_price" in row and "paper_entry_price" in row:
                # Estimate model vs paper gap from entry prices:
                # 1 + model_ret = (1 + paper_ret) * (paper_price / model_price)
                model_price = row.get("model_entry_price")
                paper_price = row.get("paper_entry_price")
                if (
                    pd.notna(model_price)
                    and pd.notna(paper_price)
                    and np.isfinite(float(model_price))
                    and np.isfinite(float(paper_price))
                    and float(model_price) > 0
                ):
                    price_ratio = float(paper_price) / float(model_price) - 1.0
                    model_return = (
                        (1.0 + paper_return) * (1.0 + price_ratio) - 1.0
                        if pd.notna(paper_return) else np.nan
                    )
                else:
                    model_return = paper_return
            if pd.isna(model_return) and pd.notna(paper_return):
                raw_slip_est = row.get("paper_slippage_pnl_impact", np.nan)
                model_return = (
                    paper_return + float(raw_slip_est)
                    if pd.notna(raw_slip_est) else paper_return
                )

            total_gap = (paper_return - model_return) if (pd.notna(paper_return) and pd.notna(model_return)) else np.nan
            raw_slippage = row.get("paper_slippage_pnl_impact", np.nan)
            # paper_slippage_pnl_impact stores positive slippage cost magnitude;
            # its signed contribution to (paper_return - model_return) is negative.
            slippage_contrib = -float(raw_slippage) if pd.notna(raw_slippage) else np.nan
            fill_ratio_contrib = np.nan
            rejection_contrib = np.nan
            timing_contrib = np.nan
            if pd.notna(total_gap):
                slip_term = slippage_contrib if pd.notna(slippage_contrib) else 0.0
                unexplained = total_gap - slip_term
            else:
                unexplained = np.nan

            # If fills are available, compute fill_ratio_contribution
            if (
                paper_fills is not None
                and not paper_fills.empty
                and {"strategy_id", "entry_date"}.issubset(paper_fills.columns)
            ):
                entry_dates = pd.to_datetime(paper_fills["entry_date"], errors="coerce").dt.normalize()
                day_fills = paper_fills[
                    paper_fills["strategy_id"].eq(sid) & entry_dates.eq(pd.Timestamp(td).normalize())
                ]
                if not day_fills.empty and "fill_ratio" in day_fills.columns:
                    avg_fill = pd.to_numeric(day_fills["fill_ratio"], errors="coerce").mean()
                    fill_ratio_contrib = -(1.0 - float(avg_fill)) * model_return if (pd.notna(avg_fill) and pd.notna(model_return)) else np.nan
                    if pd.notna(fill_ratio_contrib) and pd.notna(total_gap):
                        slip_term = slippage_contrib if pd.notna(slippage_contrib) else 0.0
                        unexplained = total_gap - slip_term - fill_ratio_contrib

            rows.append({
                "strategy_id": sid,
                "trade_date": str(td.date()),
                "model_return": model_return,
                "paper_return": paper_return,
                "total_gap": total_gap,
                "slippage_contribution": slippage_contrib,
                "fill_ratio_contribution": fill_ratio_contrib,
                "rejection_contribution": rejection_contrib,
                "timing_contribution": timing_contrib,
                "unexplained": unexplained,
            })

    return pd.DataFrame(rows)


def reconcile_pending(
    pending: pd.DataFrame,
    today_fills: pd.DataFrame,
    today_date: str,
) -> pd.DataFrame:
    """Return pending rows that should have filled today but are missing.

    Parameters
    ----------
    pending : pd.DataFrame
        Pending orders from previous session, with columns
        (strategy_id, stock_code, planned_entry_date, ...).
    today_fills : pd.DataFrame
        Today's fills with columns (strategy_id, stock_code, entry_date, ...).
    today_date : str
        Today's trade date as YYYY-MM-DD.

    Returns
    -------
    pd.DataFrame of broken pending orders.
    """
    if pending.empty:
        return pd.DataFrame()

    today = pd.Timestamp(today_date).normalize()
    if "planned_entry_date" not in pending:
        raise ValueError("pending orders require planned_entry_date")
    planned_dates = pd.to_datetime(pending["planned_entry_date"], errors="coerce").dt.normalize()
    due = pending[planned_dates.eq(today)].copy()
    if due.empty:
        return pd.DataFrame()

    use_tranche = "tranche_id" in due and "tranche_id" in today_fills
    fill_keys: Counter[tuple[str, ...]] = Counter()
    if not today_fills.empty:
        for _, frow in today_fills.iterrows():
            settled_date = pd.to_datetime(
                frow.get("scheduled_entry_date", frow.get("entry_date")), errors="coerce",
            )
            if pd.isna(settled_date) or settled_date.normalize() != today:
                continue
            key: tuple[str, ...] = (str(frow.get("strategy_id", "")), str(frow.get("stock_code", "")))
            if use_tranche:
                key = (*key, str(frow.get("tranche_id", "")))
            fill_keys[key] += 1

    broken = []
    for _, drow in due.iterrows():
        key_d: tuple[str, ...] = (str(drow.get("strategy_id", "")), str(drow.get("stock_code", "")))
        if use_tranche:
            key_d = (*key_d, str(drow.get("tranche_id", "")))
        if fill_keys[key_d] <= 0:
            broken.append(drow.to_dict())
        else:
            fill_keys[key_d] -= 1

    result = pd.DataFrame(broken)
    if not result.empty:
        result["reconciled_status"] = "BROKEN_PENDING"
    return result


def summarize_paper_deviation(
    deviation_frame: pd.DataFrame,
    *,
    max_ann_drift: float = -0.03,
    max_unexplained_abs: float = 0.02,
) -> pd.DataFrame:
    """Aggregate daily paper-vs-model deviation into a gate-ready summary board."""
    cols = [
        "strategy_id",
        "n_sessions",
        "cum_gap",
        "ann_drift",
        "mean_abs_unexplained",
        "paper_drift_passed",
        "reason",
    ]
    if deviation_frame is None or deviation_frame.empty or "strategy_id" not in deviation_frame.columns:
        return pd.DataFrame(columns=cols)
    rows: list[dict[str, object]] = []
    for sid, grp in deviation_frame.groupby("strategy_id", dropna=False):
        gaps = pd.to_numeric(grp.get("total_gap"), errors="coerce").dropna()
        unexp = pd.to_numeric(grp.get("unexplained"), errors="coerce").dropna()
        n_sess = int(len(gaps))
        cum_gap = float(gaps.sum()) if n_sess else float("nan")
        ann_drift = float(gaps.mean() * 252.0) if n_sess else float("nan")
        mean_abs_unexp = float(unexp.abs().mean()) if not unexp.empty else float("nan")
        reasons: list[str] = []
        if n_sess > 0 and np.isfinite(ann_drift) and ann_drift < max_ann_drift:
            reasons.append("paper_ann_drift_exceeded")
        if np.isfinite(mean_abs_unexp) and mean_abs_unexp > max_unexplained_abs:
            reasons.append("paper_unexplained_gap_exceeded")
        rows.append(
            {
                "strategy_id": sid,
                "n_sessions": n_sess,
                "cum_gap": cum_gap,
                "ann_drift": ann_drift,
                "mean_abs_unexplained": mean_abs_unexp,
                "paper_drift_passed": len(reasons) == 0,
                "reason": ";".join(reasons) if reasons else "ok",
            }
        )
    return pd.DataFrame(rows, columns=cols)
