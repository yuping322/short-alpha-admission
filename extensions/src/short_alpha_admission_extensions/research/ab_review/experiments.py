"""Registered comparisons on a common account history, without live budget changes."""

from __future__ import annotations

from dataclasses import replace
from datetime import time
import json
import numpy as np
import pandas as pd

from ..paper_review.replay import Case, replay, contract
from ..paper_review.evidence import REPAIR
from .gates import digest, reconcile_path
from .portfolio import paired
from .validation import paired_daily, reference

BRAR = "csi500_micro_brar_gate_30d_v1"
PV = "csi500_ind_pv_val_20d_v1"
SIDS = {
    "repair": {REPAIR},
    "atk": {BRAR, PV},
    "csi500": {PV},
    "spear6": {"spear_small_repurchase_val_rev_v1"},
    "spear7": {"spear_small_earnings_catalyst_v1"},
    "l3a": {"l3a_div_roe_trend_buf_v1"},
    "sue": {"sue_pead_v1", "true_sue_v1"},
}
ARMS = {
    "repair": "original screen_cash screen_refill",
    "atk": "original remove_brar remove_ind_pv risk_reference replace_equal_brar replace_equal_pv",
    "spear6": "original style_only event_gate event_rank",
    "spear7": "original style_only event_gate event_rank",
    "csi500": "original negative_amount_cv20",
    "l3a": "original industry_only cash_assets",
    "sue": "original quarterly_eps eps_cashflow eps_no_fallback eps_no_buffer",
}


def registry(path):
    table = pd.read_csv(path)
    if table.duplicated(["study", "arm"]).any() or set(zip(table.study, table.arm)) != {
        (g, a) for g, arms in ARMS.items() for a in arms.split()
    }:
        raise ValueError("unrecognized experimental registry")
    for row in table[table.study.eq("atk")].itertuples():
        if not np.allclose(
            [row.brar, row.ind_pv, row.reserve],
            {
                "original": [0.25, 0.15, 0],
                "remove_brar": [0, 0.15, 0.25],
                "remove_ind_pv": [0.25, 0, 0.15],
                "risk_reference": [0, 0, 0.40],
                "replace_equal_brar": [0.15, 0, 0.25],
                "replace_equal_pv": [0, 0.15, 0.25],
            }[row.arm],
        ):
            raise ValueError("changed ATK budget")
    return table


def original_allocations(s):
    return {
        r["strategy_id"]: float(r["allocation"])
        for r in s.meta["resolved_config"]["allocations"]
        if r["allocation"] > 0
    }


def weights_for_arm(study, row, budget):
    out = dict(budget)
    if study == "atk":
        if not np.allclose([budget.get(BRAR, 0), budget.get(PV, 0)], [0.25, 0.15]):
            raise ValueError("ATK experiment requires the frozen 25/15 sleeves")
        out.update({BRAR: row.brar, PV: row.ind_pv})
    return {k: v for k, v in out.items() if v > 0}


def run_studies(
    arms, folder, plans, bars, days, tables, hashes, *, delay=0, cutoff=time(9, 30)
):
    """Missing full-pool inputs are not equivalent to empty selections."""
    for study, group in arms.groupby("study", sort=False):
        spec = folder / (study + ".json") if folder else None
        if not spec or not spec.is_file():
            for row in group.itertuples():
                tables["experiments"].append(
                    dict(
                        study=study,
                        arm=row.arm,
                        status="missing_panel",
                        requires=row.requires,
                    )
                )
            continue
        from .selection import run_panel

        meta = json.loads(spec.read_text())
        path = folder / (study + ".parquet")
        hashes[spec.name] = digest(spec)
        hashes[path.name] = digest(path)
        if hashes[path.name] != meta["sha256"] or meta["study"] != study:
            raise ValueError("candidate snapshot mismatch")
        if "qdata_snapshot_id" in meta:
            reports = [
                r
                for r in tables["data_checks"]
                if r["snapshot"] == meta["qdata_snapshot_id"]
            ]
            if not reports or any(r["status"] != "matched_keys_only" for r in reports):
                raise ValueError("QData source not verified for panel")
        book = meta["book"]
        sessions = plans[book]
        if meta["plans"] != [s.digest for s in sessions] or not sessions[0].netted:
            raise ValueError("mixed baseline history")
        frame = pd.read_parquet(path)
        if (
            "qdata_snapshot_id" in meta
            and not pd.to_datetime(frame.signal_date)
            .map(
                lambda d: any(
                    pd.Timestamp(r["start"]) <= d <= pd.Timestamp(r["end"])
                    for r in reports
                )
            )
            .all()
        ):
            raise ValueError("QData candidate outside reviewed window")
        results = {}
        for row in group.itertuples():
            result = run_panel(
                meta, frame, sessions, bars, days, row, delay=delay, cutoff=cutoff
            )
            balances = reconcile_path(result, result["paths"][0]["opening_equity_cny"])
            if not all(r["balanced"] for r in balances):
                raise ValueError("unexplained research cash difference")
            results[row.arm] = result["paths"]
            for key in (
                "paths",
                "trades",
                "blocked",
                "positions",
                "intents",
                "projection",
            ):
                tables["experiment_" + key].extend(
                    dict(**item, study=study, arm=row.arm) for item in result[key]
                )
        tables[study + "_daily_deltas"] = paired_daily(results).reset_index()
        for arm, paths in results.items():
            ref = reference(arm)
            tables["experiments"].append(
                dict(
                    study=study,
                    arm=arm,
                    book=book,
                    status="panel_diagnostic",
                    reference=ref,
                    **paired(paths, results[ref]),
                )
            )


def frozen_atk(sessions, bars, days, arms):
    """Same frozen feasible intents. No refilling, re-selection or simulated index trades."""
    for row in arms[arms.study.eq("atk")].itertuples():
        if row.arm == "risk_reference":
            continue
        cases = []
        for s in sessions:
            original = original_allocations(s)
            new = weights_for_arm("atk", row, original)
            orders = s.orders.copy()
            if len(orders):
                orders = orders[orders.strategy_id.isin(new)].copy()
                orders["feasible_portfolio_weight"] *= orders.strategy_id.map(
                    new
                ) / orders.strategy_id.map(original)
                orders["strategy_allocation"] = orders.strategy_id.map(new)
                orders["capital_base_cny"] = (
                    orders.strategy_allocation * contract(s.meta)[0].capital_base_cny
                )
            cfg = s.meta["resolved_config"]
            alloc = [
                dict(r, allocation=new.get(r["strategy_id"], 0))
                for r in cfg["allocations"]
            ]
            cases.append(
                replace(
                    s,
                    orders=orders,
                    meta=dict(s.meta, resolved_config=dict(cfg, allocations=alloc)),
                )
            )
        yield row.arm, replay(cases, bars, days, Case("intent"))


def stress(sessions, bars, days):
    """Vary one lever; recompute share rounding, fees, netting and capacity."""
    for name, size, capacity, slippage in (
        ("half_capital", 0.5, 1, 1),
        ("double_capital", 2, 1, 1),
        ("half_participation", 1, 0.5, 1),
        ("double_slippage", 1, 1, 2),
    ):
        changed = []
        for s in sessions:
            cfg = s.meta["resolved_config"]
            execution = s.meta["execution_contract"].copy()
            execution["total_capital_base_cny"] *= size
            execution["fixed_one_way_slippage_bps"] *= slippage
            scenarios = [
                dict(r, participation_rate=r["participation_rate"] * capacity)
                if r["scenario_id"] == cfg["primary_scenario"]
                else r
                for r in cfg["scenarios"]
            ]
            orders = s.orders.copy()
            if len(orders):
                orders["capital_base_cny"] *= size
            nav = s.nav.copy()
            nav["opening_equity_cny"] *= size
            nav["equity_cny"] *= size
            changed.append(
                replace(
                    s,
                    nav=nav,
                    orders=orders,
                    meta=dict(
                        s.meta,
                        resolved_config=dict(cfg, scenarios=scenarios),
                        execution_contract=execution,
                    ),
                )
            )
        yield name, replay(changed, bars, days, Case("intent"))


def repair_prescreen(sessions, bars, days):
    """Keep the complete original signal-day order universe for the ADV percentile."""
    from .selection import eligible_liquidity

    skipped = []

    def precheck(candidates, held, history, day, equity, model, risk, budgets):
        if candidates.empty or not candidates.strategy_id.eq(REPAIR).any():
            return candidates
        codes = set(candidates.stock_code)
        if not held.empty:
            codes.update(held.stock_code)
        ok = eligible_liquidity(
            pd.DataFrame({"stock_code": sorted(codes)}), history, day, model
        )
        remove = candidates.strategy_id.eq(REPAIR) & ~candidates.stock_code.isin(ok)
        skipped.extend(
            candidates.loc[
                remove, ["source_book", "stock_code", "signal_date", "tranche_id"]
            ].to_dict("records")
        )
        return candidates[~remove].copy()

    return replay(sessions, bars, days, Case("intent"), project=precheck), skipped
