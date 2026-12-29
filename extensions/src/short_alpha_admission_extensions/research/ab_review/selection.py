"""Point-in-time transforms on versioned full candidate pools, before account projection."""

from dataclasses import replace
from datetime import time

import numpy as np
import pandas as pd

from short_alpha_admission.execution.risk import project_account_intents
from short_alpha_admission.paper.rebalance import concentrate_signals_for_capital
from ...strategies.csi500_ind_pv_val import (
    _score_csi500_day,
    _select_industry_neutral_targets,
    _standardized,
)
from ...strategies.true_sue import _zscore_by_date
from ..paper_review.evidence import local
from ..paper_review.replay import Case, replay
from .experiments import SIDS, weights_for_arm, original_allocations
from .gates import fingerprint, order_window


def finite(frame, *fields):
    for key in fields:
        if (
            key not in frame
            or not np.isfinite(pd.to_numeric(frame[key], errors="coerce")).all()
        ):
            raise ValueError("missing or invalid " + key)


def seasonal_eps(filings, cutoff):
    """Single-quarter EPS. Revisions replace their period from publication onwards."""
    f = filings.copy()
    f["stamp"] = f.published_at.map(local)
    f = f[f.stamp.le(local(cutoff))].copy()
    f["period"] = pd.to_datetime(f.stat_date).dt.to_period("Q")
    if f.duplicated(["stock_code", "stamp", "period"]).any():
        raise ValueError("ambiguous release")
    result = {}
    for code, g in f.sort_values("stamp").groupby("stock_code"):
        q = g.drop_duplicates("period", keep="last").set_index("period").quarter_eps
        q = q.reindex(pd.period_range(end=q.index.max(), periods=13, freq="Q"))
        d = q.diff(4).iloc[-9:]
        if d.isna().any() or d.iloc[:-1].std() <= 0:
            continue
        result[code] = (d.iloc[-1] - d.iloc[:-1].mean()) / d.iloc[:-1].std()
    return pd.Series(result, dtype=float)


def rank_pool(frame, study, arm, history, day):
    f = frame.copy()
    finite(f, "score")
    if study == "csi500":
        f["industry_tag"] = f.industry
        f = _score_csi500_day(f)
        if arm == "negative_amount_cv20" and len(f):
            window = history[
                history.trade_date.isin(sorted(history.trade_date.unique())[-20:])
            ]
            amounts = window.groupby("stock_code").amount_cny
            cv = (-amounts.std() / amounts.mean()).where(amounts.count() == 20)
            f["calm_volume"] = f.stock_code.map(cv)
            finite(f, "calm_volume")
            factors = ["ret60_skip5", "calm_volume", "earnings_yield", "book_yield"]
            f["score"] = (
                f.groupby("industry_tag")[factors]
                .transform(_standardized)
                .mean(axis=1, skipna=False)
            )
    elif study == "l3a" and arm != "original":
        finite(f, "roe")
        values = f.roe
        if arm == "cash_assets":
            finite(f, "cashflow_ttm", "assets")
            if (f.assets <= 0).any() or not f.cashflow_period.eq(f.assets_period).all():
                raise ValueError("financial periods or denominator invalid")
            values = f.cashflow_ttm / f.assets
        neutral = values.groupby(f.industry).rank(pct=True)
        f["score"] = f.score + 0.20 * (neutral - f.roe.rank(pct=True))
    elif study.startswith("spear") and arm != "original":
        finite(
            f, "size_rank", "value_rank", "reversal_rank", "event_rank", "event_gate"
        )
        if not f.event_gate.isin([0, 1]).all():
            raise ValueError("invalid event gate")
        if (
            study == "spear6"
            and arm == "event_rank"
            and f.loc[f.event_gate.eq(1), "plan_id"].isna().any()
        ):
            raise ValueError("repurchase plan identity required")
        style = 0.30 * f.size_rank + 0.25 * f.value_rank + 0.15 * f.reversal_rank
        f["score"] = (
            style + 0.30 * f.event_rank if arm == "event_rank" else style / 0.70
        )
        if arm != "style_only":
            f = f[f.event_gate.eq(1)]
    elif study == "sue" and arm != "original":
        if not f.eps_sue.notna().any():
            raise ValueError("no valid quarterly EPS history")
        z = _zscore_by_date(f.eps_sue, f.signal_date)
        if arm != "eps_no_fallback":
            z = z.fillna(_zscore_by_date(f.yoy_fallback, f.signal_date))
        if arm == "eps_cashflow":
            finite(f, "ocf_to_profit")
            z = (
                0.70 * z + 0.30 * _zscore_by_date(f.ocf_to_profit, f.signal_date)
            ).where(f.ocf_to_profit.gt(0))
        f["score"] = z
    return f.dropna(subset=["score"]).sort_values(
        ["score", "stock_code"], ascending=[False, True]
    )


def eligible_liquidity(f, history, day, model):
    h = history[history.stock_code.isin(f.stock_code)].sort_values("trade_date")
    prior = (
        h[h.trade_date.lt(day)]
        .groupby("stock_code")
        .tail(20)
        .groupby("stock_code")
        .amount_cny
    )
    adv = prior.mean().where(prior.count().ge(5)).reindex(f.stock_code)
    marks = h[h.trade_date.eq(day)].set_index("stock_code").reindex(f.stock_code)
    finite(marks, "close", "amount_cny")
    pct = adv.rank(pct=True).fillna(0.5)
    required = model.min_amount_cny * np.select(
        [pct.lt(0.30), pct.lt(0.50)], [2, 1.5], default=1.0
    )
    amount = adv.fillna(marks.amount_cny)
    lot = np.where(f.stock_code.str.startswith("sh.688"), 200, model.lot_size)
    return set(
        amount[
            amount.ge(required)
            & (amount * model.participation_rate >= marks.close * lot)
        ].index
    )


def select(f, study, arm, history, day, model, held, options):
    if f.empty:
        return f
    ranked = rank_pool(f, study, arm, history, day)
    if study == "csi500":
        if ranked.empty:
            return ranked
        return _select_industry_neutral_targets(
            ranked, f.assign(industry_tag=f.industry), held
        )
    n, buffer = int(options["top_n"]), int(options["exit_rank"])
    if n <= 0 or buffer < n:
        raise ValueError("invalid selection limits")
    if study == "repair" and arm != "original":
        ok = eligible_liquidity(ranked, history, day, model)
        if arm == "screen_refill":
            ranked = ranked[ranked.stock_code.isin(ok)]
    keep = (
        set()
        if arm == "eps_no_buffer"
        else held.intersection(ranked.head(buffer).stock_code)
    )
    chosen = ranked.assign(carry=ranked.stock_code.isin(keep)).sort_values(
        "carry", ascending=False, kind="stable"
    )
    if "industry_slots" in options:
        chosen = chosen[
            chosen.groupby("industry").cumcount() < int(options["industry_slots"])
        ]
    chosen = chosen.head(n).copy()
    chosen["target_weight"] = float(options.get("sleeve_fraction", 1.0)) / n
    if study == "repair" and arm == "screen_cash":
        chosen = chosen[chosen.stock_code.isin(ok)]
    return chosen


def run_panel(meta, frame, sessions, bars, days, row, *, delay=0, cutoff=time(9, 30)):
    """Rebuild new legs each day and preserve the original account's sell handling."""
    study, arm = row.study, row.arm
    f = frame.copy()
    f["signal_date"] = pd.to_datetime(f.signal_date)
    if f.empty or f.duplicated(["signal_date", "strategy_id", "stock_code"]).any():
        raise ValueError("empty or duplicate candidates")
    if (
        f[["industry", "stock_code", "strategy_id", "strategy_version", "tranche_id"]]
        .isna()
        .any()
        .any()
    ):
        raise ValueError("missing candidate identity")
    if f.industry.isin(["", "UNCLASSIFIED"]).any():
        raise ValueError("missing as-of industry")
    finite(f, "hold_days", "target_weight")
    if not f.hold_days.ge(1).all() or not f.target_weight.between(0, 1).all():
        raise ValueError("invalid candidate size or horizon")
    if not set(f.signal_date) <= set(s.day for s in sessions[:-1]):
        raise ValueError("candidate date outside decision history")
    if not set(f.strategy_id).intersection(SIDS[study]):
        raise ValueError("study has no target sleeve")
    if f.tranche_id.duplicated().any():
        raise ValueError("duplicate tranche identity")
    cases = []
    for i, s in enumerate(sessions):
        g = f.loc[f.signal_date.eq(s.day)].copy()
        cfg = s.meta["resolved_config"]
        original = original_allocations(s)
        versions = {
            r["strategy_id"]: r["version"]
            for r in cfg["allocations"]
            if r["allocation"] > 0
        }
        target = g[~g.strategy_id.eq("risk_reference")]
        if not target.strategy_version.eq(target.strategy_id.map(versions)).all():
            raise ValueError("candidate strategy version mismatch")
        new = weights_for_arm(study, row, original)
        if i < len(sessions) - 1:
            if len(g) != meta["pool_counts"][str(s.day.date())]:
                raise ValueError("incomplete candidate pool")
            if len(g):
                model = next(
                    x["entry_model"]
                    for x in cfg["scenarios"]
                    if x["scenario_id"] == cfg["primary_scenario"]
                )
                g["planned_entry_date"] = sessions[i + 1].day
                decision = local(meta["decision_at"][str(s.day.date())])
                if (
                    decision.date() < s.day.date()
                    or g.known_at.map(local).max() > decision
                    or order_window(
                        decision + pd.Timedelta(seconds=delay),
                        sessions[i + 1].day,
                        model,
                        internal=cutoff,
                    )[0]
                    != "timely_model"
                ):
                    raise ValueError("unavailable candidate at decision")
                g["decision_at"] = decision
        if study == "atk":
            ref = g.strategy_id.eq("risk_reference")
            if arm == "risk_reference":
                if not ref.any() and len(g) and g.strategy_id.isin(SIDS[study]).any():
                    raise ValueError("missing tradeable benchmark")
                if ref.any():
                    finite(g.loc[ref], "risk60", "index60")
                    if (
                        g.loc[ref, "index60"].le(0).any()
                        or g.loc[ref, "risk60"].lt(0).any()
                    ):
                        raise ValueError("invalid reference risk")
                    g.loc[ref, "target_weight"] *= (
                        g.loc[ref, "risk60"] / g.loc[ref, "index60"]
                    ).clip(upper=1)
                new["risk_reference"] = 0.40
            if not set(g.strategy_id) <= set(original) | {"risk_reference"}:
                raise ValueError("unexpected ATK leg")
            g = g[g.strategy_id.isin(new)]
        if not set(g.strategy_id) <= set(new):
            raise ValueError("unbudgeted sleeve")
        allocations = [
            dict(r, allocation=new.get(r["strategy_id"], 0)) for r in cfg["allocations"]
        ]
        if "risk_reference" in new:
            allocations.append(dict(strategy_id="risk_reference", allocation=0.40))
        cases.append(
            replace(
                s,
                orders=g,
                net=s.net.iloc[:0],
                digest=fingerprint([s.digest, meta, arm]),
                visible=None,
                meta=dict(s.meta, resolved_config=dict(cfg, allocations=allocations)),
            )
        )

    projection = []

    def project(candidates, held, history, day, equity, model, risk, budgets):
        if candidates.empty:
            return candidates
        parts = []
        for sid, pool in candidates.groupby("strategy_id"):
            if sid in SIDS[study] and study != "atk":
                held_codes = (
                    set(held.loc[held.strategy_id.eq(sid), "stock_code"])
                    if not held.empty
                    else set()
                )
                pool = select(pool, study, arm, history, day, model, held_codes, meta)
            if pool.empty:
                continue
            reference = (
                history[history.trade_date.eq(day)].set_index("stock_code").close
            )
            if not pool.stock_code.isin(reference.dropna().index).all():
                raise ValueError("missing signal day marks")
            pool = concentrate_signals_for_capital(
                pool,
                sleeve_budget_cny=equity * budgets[sid],
                min_position_notional_cny=risk.min_position_notional_cny,
                max_single_stock_notional_cny=equity * risk.max_single_name_weight,
                lot_size=model.lot_size,
                reference_prices=reference.to_dict(),
                incumbent_codes=set(held.loc[held.strategy_id.eq(sid), "stock_code"])
                if not held.empty
                else set(),
            )
            if not pool.empty:
                parts.append(pool)
        if not parts:
            return candidates.iloc[:0]
        targets = pd.concat(parts, ignore_index=True)
        if targets.groupby("strategy_id").target_weight.sum().gt(1 + 1e-9).any():
            raise ValueError("overallocated candidate")
        live = held[~held.exit_due] if not held.empty else held
        projected, _ = project_account_intents(
            targets,
            budgets,
            max_total_weight=risk.max_total_weight,
            max_single_name_weight=risk.max_single_name_weight,
            max_industry_weight=risk.max_industry_weight,
            style_bucket_limits=getattr(risk, "style_bucket_limits", None),
            existing_holdings=live,
        )
        projection.extend(
            projected[
                [
                    "signal_date",
                    "strategy_id",
                    "stock_code",
                    "tranche_id",
                    "requested_portfolio_weight",
                    "feasible_portfolio_weight",
                    "risk_reason_codes",
                ]
            ].to_dict("records")
        )
        projected["capital_base_cny"] = equity * projected.strategy_allocation
        return projected[projected.feasible_portfolio_weight.gt(0)].copy()

    output = replay(cases, bars, days, Case("intent"), project=project)
    output["projection"] = projection
    return output
