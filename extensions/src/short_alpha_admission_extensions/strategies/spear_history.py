"""Event-time adapters for the existing Spear formulas."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ..data_sources.local_tushare import FinancialHistoryRequest


def financial_history(provider, dataset, request):
    return provider.read(
        dataset,
        FinancialHistoryRequest.build(request.start, request.end, request.stock_codes),
    )


def _reports(table, values):
    keys = ["stock_code", "stat_date", "pub_date"]
    t = table.copy()
    for k in keys[1:]:
        t[k] = pd.to_datetime(t[k], errors="coerce")
    t = t.loc[t.pub_date.ge(t.stat_date) & t.stock_code.notna()].copy()
    for col in values:
        t[col] = pd.to_numeric(t.get(col, np.nan), errors="coerce")
    t = t[keys + values].drop_duplicates()
    if t.duplicated(keys).any():
        raise ValueError("ambiguous same-time financial revision")
    return t.sort_values(["stock_code", "pub_date", "stat_date"])


def _attach(daily, rows, columns):
    left = daily.drop(columns=columns, errors="ignore").copy()
    if not rows:
        return left.assign(**dict.fromkeys(columns, np.nan))
    left["trade_date"] = pd.to_datetime(left.trade_date).dt.as_unit("ns")
    pit = pd.DataFrame(rows).drop_duplicates(["stock_code", "pub_date"], keep="last")
    pit["pub_date"] = pd.to_datetime(pit.pub_date).dt.as_unit("ns")
    return pd.merge_asof(
        left.sort_values(["trade_date", "stock_code"]),
        pit.sort_values(["pub_date", "stock_code"]),
        by="stock_code",
        left_on="trade_date",
        right_on="pub_date",
        direction="backward",
    ).drop(columns="pub_date")


def merge_indicator(daily, fina):
    cols = ["q_sales_yoy", "q_sales_source", "np_yoy", "d_np_yoy", "q_roe"]
    diag = {"fina_rows": 0 if fina is None else len(fina), "rev_growth_col": None}
    if fina is None or fina.empty:
        return _attach(daily, [], cols), diag
    revenue = ["q_sales_yoy", "tr_yoy", "or_yoy"]
    work = _reports(fina, [*revenue, "netprofit_yoy", "roe_waa", "roe"])
    work["source"] = np.select(
        [work[c].notna() for c in revenue], revenue, default="missing"
    )
    work["sales"] = work[revenue].bfill(axis=1).iloc[:, 0]
    work["q_roe"] = work.roe_waa.fillna(work.roe)
    diag["rev_growth_col"] = "|".join(sorted(work.source.unique()))
    rows = []
    for code, group in work.groupby("stock_code"):
        versions = {}
        for r in group.itertuples():
            versions[r.stat_date] = r
            periods = sorted(versions)
            current = versions[periods[-1]]
            prev = versions[periods[-2]].netprofit_yoy if len(periods) > 1 else np.nan
            rows.append(
                dict(
                    stock_code=code,
                    pub_date=r.pub_date,
                    q_sales_yoy=current.sales,
                    q_sales_source=current.source,
                    np_yoy=current.netprofit_yoy,
                    d_np_yoy=current.netprofit_yoy - prev,
                    q_roe=current.q_roe,
                )
            )
    return _attach(daily, rows, cols), diag


def merge_statements(daily, balance, income):
    diag = {
        "financial_balance_rows": len(balance) if balance is not None else 0,
        "financial_income_rows": len(income) if income is not None else 0,
        "inv_ar_yoy_rows": 0,
    }
    if not diag["financial_balance_rows"] or not diag["financial_income_rows"]:
        return daily, diag
    b = _reports(balance, ["inventory", "accounts_receivable"]).assign(kind="b")
    i = _reports(income, ["operating_revenue"]).assign(kind="i")
    updates = pd.concat([b, i], ignore_index=True).sort_values(
        ["stock_code", "pub_date", "stat_date"]
    )
    rows = []
    for code, group in updates.groupby("stock_code"):
        versions = {"b": {}, "i": {}}
        for r in group.itertuples():
            versions[r.kind][r.stat_date] = r
            common = versions["b"].keys() & versions["i"].keys()
            if not common:
                continue
            period = max(common)
            prior = period - pd.DateOffset(years=1)
            current = versions["b"][period]
            rev = versions["i"][period].operating_revenue
            row = dict(
                stock_code=code,
                pub_date=r.pub_date,
                inventory=current.inventory,
                accounts_receivable=current.accounts_receivable,
                operating_revenue=rev,
                inv_rev_yoy=np.nan,
                ar_rev_yoy=np.nan,
                rev_yoy_inc=np.nan,
            )
            if prior in common and rev > 0:
                old = versions["b"][prior]
                prev = versions["i"][prior].operating_revenue
                if prev > 0:
                    row.update(
                        inv_rev_yoy=current.inventory / rev - old.inventory / prev,
                        ar_rev_yoy=current.accounts_receivable / rev
                        - old.accounts_receivable / prev,
                        rev_yoy_inc=(rev / prev - 1) * 100,
                    )
            rows.append(row)
    if not rows:
        return daily, diag
    cols = [
        "inventory",
        "accounts_receivable",
        "operating_revenue",
        "inv_rev_yoy",
        "ar_rev_yoy",
        "rev_yoy_inc",
    ]
    out = _attach(daily, rows, cols)
    diag["inv_ar_yoy_rows"] = int(
        pd.DataFrame(rows)
        .drop_duplicates(["stock_code", "pub_date"], keep="last")
        .inv_rev_yoy.notna()
        .sum()
    )
    out["q_sales_yoy"] = out.get("q_sales_yoy", out.rev_yoy_inc).fillna(out.rev_yoy_inc)
    return out, diag


def industry_asof(daily, industry):
    left = daily.drop(columns="industry_l2", errors="ignore").sort_values(
        ["trade_date", "stock_code"]
    )
    if industry is None or industry.empty or "industry_l2" not in industry:
        return left.assign(industry_l2="Unknown")
    keys = ["trade_date", "stock_code"]
    right = industry[keys + ["industry_l2"]].copy()
    # Vendor parquet files mix microsecond and nanosecond timestamps.
    # merge_asof needs matching units. Preserve the full event time.
    left["trade_date"] = pd.to_datetime(left.trade_date).dt.as_unit("ns")
    right["trade_date"] = pd.to_datetime(right.trade_date).dt.as_unit("ns")
    right = right.drop_duplicates()
    if right.duplicated(keys).any():
        raise ValueError("ambiguous industry membership")
    out = pd.merge_asof(
        left,
        right.sort_values(keys),
        by="stock_code",
        on="trade_date",
        direction="backward",
    )
    out["industry_l2"] = out.industry_l2.fillna("Unknown")
    return out


def attach_repurchase(daily, rep):
    """Sum published amounts once. Source has no plan id for netting cumulative revisions."""
    left = daily.drop(columns="repurchase_amount", errors="ignore")
    if rep is None or rep.empty:
        return left.assign(repurchase_amount=0.0)
    rep = rep.copy()
    rep["trade_date"] = pd.to_datetime(rep.trade_date)
    keys = ["trade_date", "stock_code"]
    if rep.duplicated(keys).any():
        raise ValueError("repurchase requires one provider total per announcement day")
    # Weekends map forward, never to the preceding close. Missing stock bars do
    # not shift the event to a later active day or extend its rolling lifetime.
    dates = pd.DatetimeIndex(left.trade_date.unique()).sort_values()
    rep = rep.loc[rep.trade_date.between(dates.min(), dates.max())].copy()
    rep["trade_date"] = dates.take(dates.searchsorted(rep.trade_date))
    rep["repurchase_amount"] = pd.to_numeric(
        rep.repurchase_amount, errors="raise"
    ).clip(lower=0)
    amounts = rep.groupby(keys, as_index=False).repurchase_amount.sum()
    out = left.merge(amounts, on=keys, how="left", validate="1:1")
    out["repurchase_amount"] = out.repurchase_amount.fillna(0.0)
    return out


def confirmed_gap(open_px, close, low):
    # At t the event at t-10 has exactly ten subsequent lows. It remains
    # in the trailing twenty-session window for nine further sessions.
    gap = (open_px / close.shift(1) >= 1.02) & (close > open_px)
    level = open_px.where(gap).shift(10)
    confirmed = low.rolling(10, min_periods=10).min().ge(level * 0.97)
    return confirmed.rolling(10, min_periods=1).max().eq(1)
