"""Prepare the SAA active-fund disclosures artifact from Tushare report partitions."""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from short_alpha_admission.data import is_a_share_stock_code, normalize_stock_code
from short_alpha_admission_extensions.research.fund_disclosures import FIELDS, fund_changes


def prepare_fund_disclosures(source: Path, roster: pd.DataFrame) -> pd.DataFrame:
    """Use exactly one point-in-time share class for each economic fund and report."""
    mapping = roster[["report_date", "fund_code", "fund_id"]].copy()
    mapping["report_date"] = pd.to_datetime(mapping.report_date, errors="raise").dt.normalize()
    if (mapping.empty or mapping.isna().any().any()
            or mapping.duplicated(["report_date", "fund_code"]).any()
            or mapping.duplicated(["report_date", "fund_id"]).any()
            or not (mapping.report_date.dt.is_quarter_end & mapping.report_date.dt.month.isin([3, 9])).all()):
        raise ValueError("roster must identify one verified active share class per fund and March/September report date")

    output = []
    for report_date, group in mapping.groupby("report_date", sort=True):
        path = source / f"date={report_date.date()}" / "data.parquet"
        raw = pd.read_parquet(path, columns=["fund_code", "ann_date", "symbol", "market_value", "stk_float_ratio"])
        rows = raw.merge(group, on="fund_code", validate="many_to_one")
        missing = set(group.fund_code) - set(rows.fund_code)
        if missing:
            raise ValueError(f"{report_date.date()} is missing {len(missing)} roster funds")
        rows["pub_date"] = pd.to_datetime(rows.ann_date.astype(str), format="%Y%m%d", errors="raise")
        rows["stock_code"] = rows.symbol.map(normalize_stock_code)
        rows = rows.loc[rows.stock_code.map(is_a_share_stock_code)].copy()
        first_pub = rows.groupby("fund_id").pub_date.transform("min")
        rows = rows.loc[rows.pub_date.eq(first_pub)].drop_duplicates()
        if rows.duplicated(["fund_id", "stock_code"]).any():
            raise ValueError(f"{report_date.date()} has conflicting initial holdings")
        rows = rows.sort_values(["fund_id", "market_value", "stock_code"], ascending=[True, False, True])
        top = rows.groupby("fund_id", sort=False).head(10)
        output.append(top.rename(columns={"stk_float_ratio": "float_pct"})[FIELDS].dropna(subset=["float_pct"]))

    result = pd.concat(output, ignore_index=True).sort_values(["pub_date", "fund_id", "stock_code"])
    if fund_changes(result).empty:
        raise ValueError("normalized disclosures have no comparable position changes")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--roster", type=Path, required=True, help="verified report_date,fund_code,fund_id CSV")
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    frame = prepare_fund_disclosures(
        opts.source, pd.read_csv(opts.roster, dtype={"fund_code": str, "fund_id": str}),
    )
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(opts.out, index=False)
    print(f"normalized {len(frame)} holdings across {frame.report_date.nunique()} periods")


if __name__ == "__main__":
    main()
