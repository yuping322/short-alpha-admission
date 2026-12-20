from __future__ import annotations

import numpy as np
import pandas as pd

from short_alpha_admission.review.core import metrics


def _rows_for_segment(frame: pd.DataFrame, segment_type: str, segment_value: str) -> dict:
    result = metrics(frame["net_return"])
    result.update({"segment_type": segment_type, "segment_value": segment_value})
    result["active_day_rate"] = float(frame["active_positions"].gt(0).mean()) if "active_positions" in frame else np.nan
    result["avg_capital_usage"] = float(frame["capital_usage"].mean()) if "capital_usage" in frame else np.nan
    result["avg_active_positions"] = float(frame["active_positions"].mean()) if "active_positions" in frame else np.nan
    return result


def health_check_board(
    daily: pd.DataFrame,
    executions: pd.DataFrame | None = None,
    regime_history: pd.DataFrame | None = None,
    periods=None,
) -> pd.DataFrame:
    """Create the compact board used for strategy health checks.

    It deliberately reports evidence segments, not a new ranking score.  The
    same strategy can therefore be strong in one year/regime and weak in
    another without being averaged into a misleading single number.
    """
    if daily.empty:
        return pd.DataFrame()
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"])
    rows: list[dict] = []
    for (sid, ver), group in frame.groupby(["strategy_id", "strategy_version"], dropna=False):
        group = group.sort_values("trade_date")
        for year, part in group.groupby(group["trade_date"].dt.year):
            row = {"strategy_id": sid, "strategy_version": ver, **_rows_for_segment(part, "year", str(year))}
            rows.append(row)
        crisis_windows = (
            ("2018_bear", "2018-01-01", "2018-12-31"),
            ("2022_bear", "2022-01-01", "2022-10-31"),
            ("2024Q1_microcap_crash", "2024-01-01", "2024-02-29"),
        )
        for crisis_name, c_start, c_end in crisis_windows:
            part = group[(group["trade_date"] >= pd.Timestamp(c_start)) & (group["trade_date"] <= pd.Timestamp(c_end))]
            if not part.empty:
                row = {"strategy_id": sid, "strategy_version": ver, **_rows_for_segment(part, "crisis", crisis_name)}
                rows.append(row)
        if periods is not None:
            labelled = group.copy()
            labelled["period_label"] = labelled["trade_date"].map(periods.label)
            for label, part in labelled.groupby("period_label", dropna=False):
                if pd.isna(label):
                    continue
                row = {"strategy_id": sid, "strategy_version": ver, **_rows_for_segment(part, "period", str(label))}
                rows.append(row)
        if regime_history is not None and not regime_history.empty:
            regime = regime_history.copy()
            regime["trade_date"] = pd.to_datetime(regime["trade_date"])
            if "status" in regime:
                merged = group.merge(regime[["trade_date", "status"]], on="trade_date", how="left")
                for status, part in merged.groupby("status", dropna=False):
                    if pd.isna(status):
                        continue
                    row = {"strategy_id": sid, "strategy_version": ver,
                           **_rows_for_segment(part, "regime", str(status))}
                    rows.append(row)
    board = pd.DataFrame(rows)
    if board.empty:
        return board
    if executions is not None and not executions.empty:
        # Execution health must use the same date bucket as the PnL row.  The
        # previous implementation attached all-run order statistics to every
        # year/regime row, which made sparse or deteriorating periods look
        # healthier than they were.
        orders = executions.copy()
        if "strategy_id" in orders:
            date_col = "entry_date" if "entry_date" in orders else "signal_date" if "signal_date" in orders else None
            if date_col is not None:
                orders["_health_date"] = pd.to_datetime(orders[date_col])
                order_rows: list[dict] = []

                def append_order_rows(part: pd.DataFrame, segment_type: str, segment_value: str) -> None:
                    for sid, sid_part in part.groupby("strategy_id", dropna=False):
                        order_rows.append({
                            "strategy_id": sid,
                            "segment_type": segment_type,
                            "segment_value": str(segment_value),
                            "signal_count": int(len(sid_part)),
                            "tradable_signal_rate": float(sid_part["can_enter"].mean()) if "can_enter" in sid_part else np.nan,
                            "mean_fill_ratio": float(pd.to_numeric(sid_part.get("fill_ratio"), errors="coerce").mean()) if "fill_ratio" in sid_part else np.nan,
                            "mean_open_gap": float(pd.to_numeric(sid_part.get("open_gap"), errors="coerce").mean()) if "open_gap" in sid_part else np.nan,
                        })

                orders = orders.loc[orders["_health_date"].notna()].copy()
                orders["_health_year"] = orders["_health_date"].dt.year.astype(int)
                for year, part in orders.groupby("_health_year"):
                    append_order_rows(part, "year", str(int(year)))
                if periods is not None:
                    labelled = orders.copy()
                    labelled["period_label"] = labelled["_health_date"].map(periods.label)
                    for label, part in labelled.groupby("period_label", dropna=False):
                        if pd.isna(label):
                            continue
                        append_order_rows(part, "period", str(label))
                if regime_history is not None and not regime_history.empty and "status" in regime_history:
                    regime = regime_history[["trade_date", "status"]].copy()
                    regime["trade_date"] = pd.to_datetime(regime["trade_date"])
                    regime = regime.rename(columns={"trade_date": "_health_date", "status": "_health_regime"})
                    labelled = orders.merge(regime, on="_health_date", how="left")
                    for status, part in labelled.groupby("_health_regime", dropna=False):
                        if pd.isna(status):
                            continue
                        append_order_rows(part, "regime", str(status))
                if order_rows:
                    order_board = pd.DataFrame(order_rows)
                    board = board.merge(order_board, on=["strategy_id", "segment_type", "segment_value"], how="left")
    return board
