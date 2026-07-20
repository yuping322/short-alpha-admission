from __future__ import annotations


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
    if paper_pnl.empty:
        return pd.DataFrame()

    paper = paper_pnl.copy()
    paper["trade_date"] = pd.to_datetime(paper["trade_date"])

    rows = []
    for (sid), group in paper.groupby("strategy_id"):
        group = group.sort_values("trade_date")
        for _, row in group.iterrows():
            td = row["trade_date"]

            # Model return: from model_entry_price if available
            model_return = row.get("model_return", np.nan)
            paper_return = row.get("net_return", np.nan)
            if pd.isna(model_return) and "model_entry_price" in row and "paper_entry_price" in row:
                # Estimate model vs paper gap from entry prices
                model_price = row.get("model_entry_price")
                paper_price = row.get("paper_entry_price")
                if pd.notna(model_price) and pd.notna(paper_price) and model_price > 0:
                    price_ratio = paper_price / model_price - 1.0
                    model_return = paper_return / (1.0 + price_ratio) if not np.isnan(paper_return) else np.nan
                else:
                    model_return = paper_return

            total_gap = (paper_return - model_return) if not (np.isnan(paper_return) or np.isnan(model_return)) else np.nan
            slippage_contrib = row.get("paper_slippage_pnl_impact", np.nan)
            fill_ratio_contrib = np.nan
            rejection_contrib = np.nan
            timing_contrib = np.nan
            unexplained = total_gap

            # If fills are available, compute fill_ratio_contribution
            if paper_fills is not None and not paper_fills.empty:
                day_fills = paper_fills[
                    (paper_fills.get("strategy_id") == sid) &
                    (pd.to_datetime(paper_fills.get("entry_date", pd.NaT)) == td)
                ]
                if not day_fills.empty and "fill_ratio" in day_fills.columns:
                    avg_fill = day_fills["fill_ratio"].mean()
                    fill_ratio_contrib = (1.0 - avg_fill) * model_return if pd.notna(model_return) else np.nan
                    if pd.notna(fill_ratio_contrib) and pd.notna(total_gap):
                        unexplained = total_gap - slippage_contrib - fill_ratio_contrib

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

    today = pd.Timestamp(today_date)
    due = pending[pending.get("planned_entry_date", pd.NaT) == today].copy()
    if due.empty:
        return pd.DataFrame()

    fill_keys = set()
    if not today_fills.empty:
        for _, frow in today_fills.iterrows():
            fill_keys.add((str(frow.get("strategy_id", "")), str(frow.get("stock_code", ""))))

    broken = []
    for _, drow in due.iterrows():
        key = (str(drow.get("strategy_id", "")), str(drow.get("stock_code", "")))
        if key not in fill_keys:
            broken.append(drow.to_dict())

    result = pd.DataFrame(broken)
    if not result.empty:
        result["reconciled_status"] = "BROKEN_PENDING"
    return result


def upgrade_state_with_pending(state: dict, pending_rows: list[dict]) -> dict:
    """Upgrade state.json to include pending_t_plus_1 tracking."""
    new_state = dict(state)
    new_state["schema_version"] = "paper_state/1.1"
    existing_pending = new_state.get("pending_t_plus_1", [])
    existing_pending.extend(pending_rows)
    new_state["pending_t_plus_1"] = existing_pending
    return new_state


def clear_matched_pending(state: dict, filled_keys: set[tuple[str, str]]) -> dict:
    """Remove pending rows that have been filled."""
    pending = state.get("pending_t_plus_1", [])
    if not pending:
        return state
    remaining = [
        p for p in pending
        if (p.get("strategy_id", ""), p.get("stock_code", "")) not in filled_keys
    ]
    new_state = dict(state)
    new_state["pending_t_plus_1"] = remaining
    return new_state
