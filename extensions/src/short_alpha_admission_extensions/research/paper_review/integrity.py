"""Read-only audit of a sealed paper_review export. No provider or replay calls."""

from __future__ import annotations

import argparse
from itertools import combinations
import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import (
    sha256_file,
    atomic_write_json,
    atomic_write_csv,
)
from .evidence import phase

ORDER = ["book", "signal_date", "trade_date", "stock_code", "action"]
LOT = ["book", "signal_date", "stock_code", "strategy_id", "tranche_id"]


def unique(df, keys):
    if df[keys].isna().any().any() or df.duplicated(keys).any():
        raise ValueError(f"ambiguous or missing identity {keys}")


def reconcile_orders(execution, trades, evidence):
    # v1 nets to one account order per code and execution day. Require a
    # shared explicit order id for any future format with multiple orders.
    keys = ORDER.copy()
    if "order_id" in execution or "order_id" in trades:
        keys.append("order_id")
    for df in (execution, trades):
        unique(df, keys)
        if "order_id" not in keys:
            unique(df, ["book", "stock_code", "trade_date"])
    orders = execution.merge(
        trades,
        on=keys,
        how="outer",
        validate="1:1",
        indicator=True,
        suffixes=("", "_sim"),
    )
    if not (
        orders._merge.eq("both")
        & orders.shares.eq(orders.filled_shares)
        & orders.execution_status.eq(orders.execution_status_sim)
        & orders.reason.fillna("").eq(orders.reject_reason.fillna(""))
        & (orders.notional - orders.filled_notional).abs().le(0.01)
    ).all():
        raise ValueError("order reconciliation failed")
    unique(evidence, ["book", "signal_date"])
    orders = orders.drop(columns="_merge").merge(
        evidence[
            [
                "book",
                "signal_date",
                "plan_sha256",
                "ready_at",
                "created_at",
                "planned_entry",
            ]
        ],
        on=["book", "signal_date", "plan_sha256"],
        validate="m:1",
        how="left",
        indicator=True,
    )
    if not orders._merge.eq("both").all():
        raise ValueError("unbound plan")
    if (
        not orders.loc[orders.action.eq("BUY"), "planned_entry"]
        .eq(orders.loc[orders.action.eq("BUY"), "trade_date"])
        .all()
    ):
        raise ValueError("execution differs from planned session")
    orders["archive_phase"] = [
        phase(r.ready_at, r.trade_date) for r in orders.itertuples()
    ]
    orders["created_phase"] = [
        phase(r.created_at, r.trade_date) for r in orders.itertuples()
    ]
    orders["preopen"] = orders.archive_phase.eq("before_open")
    if not orders.archive_phase.eq(orders.verified_phase).all():
        raise ValueError("inconsistent clock")
    return orders.drop(columns="_merge")


def allocation_rows(orders):
    rows = []
    for r in orders.to_dict("records"):
        legs = json.loads(r["strategy_allocations"])
        if sum(x["shares"] for x in legs) != r["filled_shares"] or any(
            x["action"] != r["action"] and x["shares"] for x in legs
        ):
            raise ValueError("external shares mismatch")
        if not abs(sum(x["fee_cny"] for x in legs) - r["fee_cny"]) < 1e-6:
            raise ValueError("fee mismatch")
        for side in ["BUY", "SELL"]:
            if (
                sum(x["internal_shares"] for x in legs if x["action"] == side)
                != r["internal_shares"]
            ):
                raise ValueError("internal transfer mismatch")
        for leg in legs:
            rows.append(
                {
                    **{k: r[k] for k in ORDER + ["plan_sha256", "preopen"]},
                    "order_action": r["action"],
                    "order_id": r.get("order_id"),
                    **leg,
                }
            )
    out = pd.DataFrame(rows)
    if rows:
        unique(
            out,
            LOT
            + ["trade_date", "action"]
            + (["order_id"] if out.order_id.notna().any() else []),
        )
    return out


def overlap(positions, legs):
    unique(positions, LOT + ["trade_date"])
    rows = []
    for sid, group in positions.groupby("strategy_id"):
        for a, b in combinations(sorted(group.book.unique()), 2):
            pair = group[group.book.isin([a, b])]
            if pair.groupby("book").trade_date.max().nunique() != 1:
                continue
            weights = (
                pair.groupby(["stock_code", "book"])
                .portfolio_weight.sum()
                .unstack(fill_value=0)
            )
            orders = legs[
                (legs.strategy_id == sid) & legs.action.eq("BUY") & legs.shares.gt(0)
            ]

            def events(book, day):
                x = orders[orders.book.eq(book)]
                return set(zip(x[day], x.stock_code, strict=True))

            aa, bb = events(a, "signal_date"), events(b, "signal_date")
            rows.append(
                dict(
                    strategy_id=sid,
                    book_a=a,
                    book_b=b,
                    asof=pair.trade_date.max(),
                    names_a=int(weights[a].gt(0).sum()),
                    names_b=int(weights[b].gt(0).sum()),
                    common_names=int(weights.gt(0).all(axis=1).sum()),
                    account_weight_overlap=weights.min(axis=1).sum(),
                    sleeve_weight_overlap=(weights / weights.sum()).min(axis=1).sum(),
                    same_day_buys=len(
                        events(a, "trade_date") & events(b, "trade_date")
                    ),
                    signal_events_before_dedup=len(aa) + len(bb),
                    signal_events=len(aa | bb),
                    common_signal_events=len(aa & bb),
                )
            )
    return pd.DataFrame(rows)


def verify(root):
    manifest = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        if (
            Path(name).name != name
            or name in manifest
            or sha256_file(root / name) != digest
        ):
            raise ValueError("corrupt review export")
        manifest[name] = digest
    required = {
        "trades.csv",
        "evidence.csv",
        "positions.csv",
        "execution.csv",
        "recorded.csv",
        "reproduction.csv",
        "intents.csv",
        "release_sha256.json",
    }
    if not required <= manifest.keys():
        raise ValueError("unsealed inputs")
    return manifest


def audit(root, reference=None):
    manifest = verify(root)

    def read(name):
        frame = pd.read_csv(root / (name + ".csv"))
        return (
            frame[frame.case.eq("original_baseline")].copy()
            if "case" in frame
            else frame
        )

    evidence = read("evidence")
    checks = read("reproduction")
    if not checks.passed.eq(True).all():
        raise ValueError("failed baseline")
    orders = reconcile_orders(read("execution"), read("trades"), evidence)
    legs = allocation_rows(orders)
    buys = orders[orders.action.eq("BUY") & orders.shares.gt(0)].copy()
    stakes = legs[legs.action.eq("BUY") & legs.shares.gt(0)].copy()
    intents = read("intents").rename(columns={"source_signal_day": "signal_date"})
    keys = LOT + ["trade_date", "plan_sha256"]
    unique(intents, keys)
    match = stakes.merge(intents, on=keys, how="left", indicator=True, validate="m:1")
    if not match._merge.eq("both").all():
        raise ValueError("unbound allocation")
    # Model prices and fees from the reconciled frozen-share baseline.
    buys["nominal"] = buys.model_entry_price * buys.shares
    buys["price_cost"] = buys.filled_notional - buys.nominal
    buys["all_in_bp"] = 10000 * (buys.price_cost + buys.fee_cny) / buys.nominal
    if not np.isfinite(buys.all_in_bp).all():
        raise ValueError("invalid buy benchmark")
    rejects = orders[orders.execution_status.eq("REJECTED")].copy()
    rejects["known_when"] = np.where(
        rejects.reason.eq("AMOUNT_TOO_LOW_LIQUIDITY_ADJUSTED"),
        "signal_close_given_same_universe",
        np.where(
            rejects.reason.isin(
                [
                    "LIMIT_DOWN_LOCKED",
                    "LIMIT_UP_LOCKED",
                    "ENTRY_LIMIT_DOWN_LOCKED",
                    "ENTRY_LIMIT_UP_LOCKED",
                ]
            ),
            "execution_price",
            "requires_point_in_time_status",
        ),
    )
    groups = ["strategies", "reason", "known_when"]
    reasons = (
        rejects.groupby(groups, dropna=False)
        .agg(
            attempts=("book", "size"),
            accounts=("book", "nunique"),
            symbols=("stock_code", "nunique"),
            signal_days=("signal_date", "nunique"),
        )
        .reset_index()
    )
    events = (
        rejects.drop_duplicates([*groups, "signal_date", "stock_code"])
        .groupby(groups)
        .size()
    )
    reasons = reasons.merge(
        events.rename("stock_days").reset_index(), on=groups, validate="1:1"
    )
    daily = read("recorded")
    daily = daily[daily.netted]
    unique(daily, ["book", "trade_date"])
    fees = orders.groupby(["book", "trade_date"]).fee_cny.sum()
    reported = daily.set_index(["book", "trade_date"]).fees_cny
    if not (reported.subtract(fees, fill_value=0).abs() <= 0.01).all():
        raise ValueError("daily fee mismatch")
    positions = read("positions")
    last = daily.groupby("book").trade_date.max()
    current = positions[positions.trade_date.eq(positions.book.map(last))]
    nominal = buys.nominal.sum()
    meta = dict(
        files=manifest,
        books=evidence.book.nunique(),
        sessions=len(evidence),
        netted_books=evidence[evidence.netted].book.nunique(),
        orders=len(orders),
        buys=len(buys),
        sells=int((orders.action.eq("SELL") & orders.shares.gt(0)).sum()),
        rejected=len(rejects),
        created=buys.created_phase.value_counts().to_dict(),
        visible=buys.archive_phase.value_counts().to_dict(),
        nominal=nominal,
        paid=buys.filled_notional.sum(),
        price_cost=buys.price_cost.sum(),
        fees=buys.fee_cny.sum(),
        cost_bp=float(10000 * (buys.price_cost.sum() + buys.fee_cny.sum()) / nominal)
        if nominal
        else None,
    )
    if reference:
        sources = pd.read_csv(reference / "来源校验.csv")
        unique(sources, ["fn"])
        if dict(
            zip(sources.fn, sources.digest.str.removeprefix("sha256:"), strict=True)
        ) != json.loads((root / "release_sha256.json").read_text()):
            raise ValueError("different releases")
        held = pd.read_csv(reference / "持有明细.csv")
        timing = pd.read_csv(reference / "信号时点.csv", dtype=str)
        # Bind the localized account labels through the unique date + config
        # fingerprint and confirm the release clock and commit separately.
        bound = evidence.assign(
            配置摘要=evidence.config_sha256.str[:8], 信号日=evidence.signal_date
        ).merge(timing, on=["配置摘要", "信号日"], validate="1:1", how="left")
        clock = (
            pd.to_datetime(bound.created_at, utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
        if (
            not clock.dt.floor("s").eq(pd.to_datetime(bound.生成时间上海)).all()
            or not bound.code_revision.fillna("unknown")
            .str[:7]
            .eq(bound.代码提交)
            .all()
            or bound.groupby("book").账户ID.nunique().max() != 1
            or bound.groupby("账户ID").book.nunique().max() != 1
        ):
            raise ValueError("different plan version or clock")
        label = bound.set_index("book").账户ID.to_dict()
        local = stakes.assign(账户ID=stakes.book.map(label)).rename(
            columns={
                "stock_code": "股票代码",
                "strategy_id": "策略ID",
                "signal_date": "信号日",
                "trade_date": "入场日",
            }
        )
        keys = ["账户ID", "股票代码", "策略ID", "信号日", "入场日"]
        # The localized extract has no tranche id. Compare grouped values
        # only after validating the full allocation primary keys above.
        actual = local.groupby(keys).fee_cny.sum()
        ref = held.groupby(keys).买入费元.sum()
        if (
            not actual.index.equals(ref.index)
            or not (actual - ref).abs().le(0.01).all()
        ):
            raise ValueError("different allocation coverage or fees")
        account = pd.read_csv(reference / "账户表现.csv")
        attribution = pd.read_csv(reference / "净额盘持仓归因.csv")
        roster = pd.read_csv(reference / "策略清单.csv")
        if (
            len(account) != meta["books"]
            or len(timing) != len(evidence)
            or len(held) != len(stakes)
            or any(
                abs(x) > 0.01
                for x in [
                    held.成交金额元.sum() - meta["paid"],
                    held.买入费元.sum() - meta["fees"],
                    attribution.买入成交额元.sum() - meta["paid"],
                ]
            )
        ):
            raise ValueError("different reference coverage or totals")
        meta.update(
            observe_only=int(roster.状态.eq("仅观察").sum()),
            budgeted=int(roster.状态.ne("仅观察").sum()),
            return_days=[int(account.收益日数.min()), int(account.收益日数.max())],
        )
    return meta, dict(
        timing=orders[
            ORDER
            + [
                "plan_sha256",
                "created_at",
                "ready_at",
                "created_phase",
                "archive_phase",
                "preopen",
                "shares",
                "notional",
            ]
        ],
        buys=buys[
            ORDER
            + [
                "shares",
                "nominal",
                "filled_notional",
                "price_cost",
                "fee_cny",
                "slippage_bps",
                "all_in_bp",
            ]
        ],
        allocations=legs,
        rejects=rejects[ORDER + groups + ["requested_shares", "requested_notional"]],
        reasons=reasons,
        overlaps=overlap(current, legs),
        versions=evidence[
            [
                "book",
                "signal_date",
                "code_revision",
                "config_sha256",
                "data_release_id",
                "evidence_class",
            ]
        ],
        sleeves=stakes.groupby(["book", "strategy_id"])
        .agg(
            buy_legs=("tranche_id", "size"),
            preopen=("preopen", "sum"),
            symbols=("stock_code", "nunique"),
        )
        .reset_index(),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--review", type=Path, required=True)
    p.add_argument("--reference", type=Path)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.output.resolve().is_relative_to(args.review.resolve()):
        p.error("output must be outside sealed input")
    meta, frames = audit(args.review, args.reference)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, frame in frames.items():
        if not frame.empty:
            atomic_write_csv(frame, args.output / (name + ".csv"), encoding="utf-8-sig")
    atomic_write_json(args.output / "summary.json", meta)
    print(
        json.dumps(
            {k: v for k, v in meta.items() if k != "files"},
            ensure_ascii=False,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
