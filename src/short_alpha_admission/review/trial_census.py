from __future__ import annotations

import math

import pandas as pd


def deflated_sharpe_ratio(
    observed_sharpe: float,
    n_obs: int,
    n_trials: int,
    skew: float = 0.0,
    kurtosis: float = 3.0,
) -> float:
    """Compute Bailey & Lopez de Prado (2014) Deflated Sharpe Ratio probability."""
    if n_obs <= 1 or n_trials < 1 or not math.isfinite(observed_sharpe):
        return float("nan")
    sr = observed_sharpe / math.sqrt(252.0)
    if n_trials <= 1:
        sr_star = 0.0
    else:
        euler_gamma = 0.5772156649015329
        # Approximate E[max_N Z] for N independent standard normals
        def _inv_norm_approx(p: float) -> float:
            # Acklam/Beasley-Springer rational approximation for upper tail p in (0.5, 1)
            q = 1.0 - p
            t = math.sqrt(-2.0 * math.log(max(q, 1e-15)))
            return t - (2.515517 + 0.802853 * t + 0.010328 * t * t) / (
                1.0 + 1.432788 * t + 0.189269 * t * t + 0.001308 * t * t * t
            )
        z1 = _inv_norm_approx(1.0 - 1.0 / n_trials)
        z2 = _inv_norm_approx(1.0 - 1.0 / (n_trials * math.e))
        sr_star = ((1.0 - euler_gamma) * z1 + euler_gamma * z2) / math.sqrt(max(n_obs - 1, 1))
    denom_inner = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * sr * sr
    if denom_inner <= 0.0:
        return float("nan")
    z = (sr - sr_star) * math.sqrt(n_obs - 1) / math.sqrt(denom_inner)
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def trial_census(
    cards,
    signal_frames: dict[str, pd.DataFrame] | None = None,
    *,
    ledger=None,
    pbo_results: dict[str, dict[str, object]] | None = None,
    fdr_results: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Expose the multiple-testing evidence boundary without inventing DSR/PBO values.

    The four migrated cards currently declare a missing trial census. The framework
    records that fact explicitly so downstream review cannot mistake one selected
    backtest for an independently tested result.

    When ``signal_frames`` is provided, also record per-signal detail for
    ongoing calibration: strategy_id, version, signal_date, stock_code,
    target_weight, alpha_tag.

    Parameters
    ----------
    cards : list[StrategyCard]
        Strategy cards loaded from the strategy_cards directory.
    signal_frames : dict[str, pd.DataFrame], optional
        Mapping of strategy_id to its raw signal DataFrame. Used to record
        per-signal census detail.
    """
    ledger_counts = ledger.count_by_family() if ledger is not None else {}
    fdr_lookup: dict[str, dict[str, object]] = {}
    if fdr_results is not None and not fdr_results.empty and "strategy_id" in fdr_results.columns:
        for _, frow in fdr_results.iterrows():
            fdr_lookup[str(frow["strategy_id"])] = frow.to_dict()
    rows = []
    detail_frames = []
    for card in cards:
        evidence = card.raw.get("evidence", {})
        status = evidence.get("trial_census_status", "missing")
        family = evidence.get("experiment_family") or card.strategy_id
        declared_tested = evidence.get("tested_variants")
        ledger_tested = ledger_counts.get(str(family))
        if (
            isinstance(declared_tested, (int, float))
            and not isinstance(declared_tested, bool)
            and math.isfinite(declared_tested)
        ):
            tested = max(int(declared_tested), int(ledger_tested or 0))
        elif ledger_tested is not None and ledger_tested >= 1:
            tested = int(ledger_tested)
            if status == "missing":
                status = "populated"
        else:
            tested = declared_tested
        dsr_ready = (
            status in {"populated", "complete"}
            and isinstance(tested, (int, float))
            and not isinstance(tested, bool)
            and math.isfinite(tested)
            and tested >= 1
        )
        pbo_info = (pbo_results or {}).get(card.strategy_id) or (pbo_results or {}).get(str(family))
        pbo_status = str(pbo_info.get("status", "UNAVAILABLE")) if isinstance(pbo_info, dict) else "UNAVAILABLE"
        pbo_val = pbo_info.get("pbo", float("nan")) if isinstance(pbo_info, dict) else float("nan")
        fdr_info = fdr_lookup.get(card.strategy_id)
        fdr_status = str(fdr_info.get("fdr_status", "UNAVAILABLE")) if isinstance(fdr_info, dict) else "UNAVAILABLE"
        fdr_q = fdr_info.get("fdr_q", float("nan")) if isinstance(fdr_info, dict) else float("nan")
        rows.append({
            "strategy_id": card.strategy_id,
            "strategy_version": card.version,
            "experiment_family": evidence.get("experiment_family"),
            "final_experiment_id": evidence.get("final_experiment_id"),
            "trial_census_status": status,
            "tested_variants": tested,
            "ledger_trials": ledger_tested,
            "selection_count": evidence.get("selection_count"),
            "dsr_status": "READY" if dsr_ready else "UNAVAILABLE",
            "pbo_status": pbo_status,
            "pbo": pbo_val,
            "fdr_status": fdr_status,
            "fdr_q": fdr_q,
            "reason": (
                "trial census populated; DSR ready for evaluation"
                if dsr_ready
                else "trial census is required before multiple-testing corrections"
            ),
        })
        if signal_frames is not None and card.strategy_id in signal_frames:
            sig = signal_frames[card.strategy_id]
            # Signal observations are outcomes of the selected strategy, not a
            # census of the experiments that were tried before it was selected.
            # Keep the card's declared census status immutable.
            if not sig.empty:
                n_signals = len(sig)
                n_dates = sig["signal_date"].nunique() if "signal_date" in sig.columns else 0
                n_stocks = sig["stock_code"].nunique() if "stock_code" in sig.columns else 0
                rows[-1]["observed_signal_count"] = int(n_signals)
                rows[-1]["observed_signal_dates"] = int(n_dates)
                rows[-1]["observed_signal_stocks"] = int(n_stocks)
            # Keep the same compact detail contract, but build it column-wise.
            # Iterating every signal row made multi-scenario runs spend minutes
            # materializing Python dictionaries, especially for long event text.
            detail_columns = [
                ("scenario_id", pd.NA), ("signal_instance", pd.NA), ("tranche_id", pd.NA),
                ("signal_date", pd.NA), ("stock_code", pd.NA),
                ("target_weight", 0.0), ("score", 0.0), ("rank_pct", 0.0),
                ("alpha_tag", ""), ("beta_tag", ""), ("capacity_tag", ""),
                ("defect_tags", ""), ("boost_factor", 1.0),
                ("grade", ""), ("gap_risk", False), ("signal_limit_up", False),
                ("tradeability", "A"), ("net_buy_cny", 0.0), ("float_mv_cny", 0.0),
                ("inst_hint", False), ("reason_text", ""),
            ]
            detail = sig.reindex(columns=[column for column, _ in detail_columns]).copy()
            for column, default_val in detail_columns:
                if column not in sig.columns:
                    detail[column] = default_val
                else:
                    detail[column] = detail[column].fillna(default_val)
            detail.insert(0, "strategy_version", card.version)
            detail.insert(0, "strategy_id", card.strategy_id)
            detail_frames.append(detail)

    census = pd.DataFrame(rows)
    if detail_frames:
        return census, pd.concat(detail_frames, ignore_index=True)
    return census

def census_signal_outcomes(
    holdings: pd.DataFrame | None = None,
    signal_detail: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Compute per-signal PnL outcomes from the accounting-layer holdings ledger.

    Aggregates the per-day ``net_contribution`` for each
    ``(strategy_id, signal_date, stock_code)`` and enriches with exit status
    and date range.

    Parameters
    ----------
    holdings : pd.DataFrame, optional
        Holdings ledger from ``daily_pnl()``.  Must contain columns:
        ``strategy_id``, ``signal_date``, ``stock_code``, ``trade_date``,
        ``net_contribution``, ``exit_status``, ``entry_date``, ``exit_date``.
    signal_detail : pd.DataFrame, optional
        Signal detail from ``trial_census()`` ``signal_rows`` output.  Used to
        enrich outcomes with ``alpha_tag``, ``beta_tag``, ``defect_tags``.

    Returns
    -------
    pd.DataFrame
        One row per (strategy_id, signal_date, stock_code) with columns:
        ``strategy_id``, ``signal_date``, ``stock_code``, ``net_pnl``,
        ``gross_pnl``, ``entry_date``, ``exit_date``, ``exit_status``,
        ``hold_days``, ``alpha_tag``, ``beta_tag``, ``defect_tags``.
    """
    if holdings is None or holdings.empty:
        return pd.DataFrame()

    required = [
        "strategy_id", "signal_date", "stock_code", "net_contribution",
        "gross_contribution", "exit_status", "entry_date", "exit_date", "day_index",
    ]
    missing = [c for c in required if c not in holdings.columns]
    if missing:
        raise ValueError(f"holdings missing required columns: {missing}")

    outcome_keys = [
        column for column in (
            "strategy_id", "strategy_version", "scenario_id", "signal_date",
            "stock_code", "tranche_id",
        ) if column in holdings
    ]
    outcomes = (
        holdings.groupby(outcome_keys, as_index=False, dropna=False)
        .agg(
            net_pnl=("net_contribution", "sum"),
            gross_pnl=("gross_contribution", "sum"),
            entry_date=("entry_date", "first"),
            exit_date=("exit_date", "last"),
            exit_status=("exit_status", "last"),
            hold_days=("day_index", "count"),
        )
    )
    outcomes["hold_days"] = outcomes["hold_days"].astype(int)

    if signal_detail is not None and not signal_detail.empty:
        enrich_cols = [
            "alpha_tag", "beta_tag", "defect_tags",
            "target_weight", "boost_factor",
            "grade", "gap_risk", "signal_limit_up", "tradeability",
            "net_buy_cny", "float_mv_cny", "inst_hint", "reason_text",
            "score", "rank_pct",
        ]
        available_enrich = [c for c in enrich_cols if c in signal_detail.columns]
        if available_enrich:
            merge_keys = [
                column for column in (
                    "strategy_id", "strategy_version", "scenario_id", "signal_date",
                    "stock_code", "signal_instance", "tranche_id",
                )
                if column in outcomes and column in signal_detail
            ]
            outcomes = outcomes.merge(
                signal_detail[merge_keys + available_enrich]
                    .drop_duplicates(subset=merge_keys),
                on=merge_keys,
                how="left",
            )

    return outcomes.sort_values(["strategy_id", "signal_date", "stock_code"]).reset_index(drop=True)


def produce_trial_census_report(
    cards,
    signal_frames: dict[str, pd.DataFrame] | None = None,
    holdings_frames: dict[str, pd.DataFrame] | None = None,
) -> dict[str, pd.DataFrame]:
    """Produce a complete trial census report with optional PnL tracking.

    Parameters
    ----------
    cards : list[StrategyCard]
        Strategy cards.
    signal_frames : dict[str, pd.DataFrame], optional
        Mapping of strategy_id to signal DataFrame.
    holdings_frames : dict[str, pd.DataFrame], optional
        Mapping of strategy_id to holdings DataFrame from ``daily_pnl()``.

    Returns
    -------
    dict[str, pd.DataFrame]
        Keys: ``census`` (card-level census), ``signal_detail`` (per-signal detail),
        ``outcomes`` (per-signal PnL outcomes, if holdings_frames provided).
    """
    result = {"census": pd.DataFrame(), "signal_detail": pd.DataFrame(), "outcomes": pd.DataFrame()}
    if not cards:
        return result

    census_out = trial_census(cards, signal_frames=signal_frames)
    if isinstance(census_out, tuple):
        result["census"], result["signal_detail"] = census_out
    else:
        result["census"] = census_out

    if holdings_frames:
        all_outcomes = []
        for sid, holdings_df in holdings_frames.items():
            detail_df = result["signal_detail"]
            sig_detail = detail_df[detail_df["strategy_id"] == sid] if not detail_df.empty else None
            outcomes = census_signal_outcomes(holdings_df, signal_detail=sig_detail)
            if not outcomes.empty:
                all_outcomes.append(outcomes)
        if all_outcomes:
            result["outcomes"] = pd.concat(all_outcomes, ignore_index=True)

    return result
