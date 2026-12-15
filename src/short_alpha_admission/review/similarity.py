"""Cross-strategy alpha similarity and redundancy audit gate.

Implements the pre-optimizer similarity diagnostic layer specified in
``docs/archive/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md`` §3.2 without depending on private
packages:
  - Top-N daily selection Jaccard overlap;
  - Cross-sectional score rank correlation (Spearman);
  - Benchmark-residual (excess return) correlation (isolating alpha from beta);
  - Market stress-day co-loss correlation (worst 10% benchmark days);
  - Deterministic relation classification:
      EXACT_DUPLICATE | FAMILY_VARIANT | BEHAVIORALLY_REDUNDANT |
      CONDITIONALLY_DISTINCT | DISTINCT | INSUFFICIENT_EVIDENCE.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SimilarityThresholds:
    min_common_days: int = 10
    exact_jaccard: float = 0.95
    exact_residual_corr: float = 0.98
    redundant_jaccard: float = 0.35
    redundant_residual_corr: float = 0.70
    stress_coloss_corr: float = 0.75
    stress_quantile: float = 0.10


DEFAULT_THRESHOLDS = SimilarityThresholds()


def _normalize_signals_input(signals: pd.DataFrame) -> pd.DataFrame:
    if signals.empty:
        return pd.DataFrame(columns=["strategy_id", "signal_date", "stock_code", "score"])
    out = signals.copy()
    date_col = "signal_date" if "signal_date" in out.columns else "trade_date"
    out["signal_date"] = pd.to_datetime(out[date_col], errors="coerce").dt.normalize()
    out["strategy_id"] = out["strategy_id"].astype(str)
    out["stock_code"] = out["stock_code"].astype(str)
    if "score" not in out.columns:
        out["score"] = np.nan
    else:
        out["score"] = pd.to_numeric(out["score"], errors="coerce")
    return out.dropna(subset=["strategy_id", "signal_date", "stock_code"])


def _classify_pair(
    *,
    same_family: bool,
    common_days: int,
    mean_jaccard: float,
    residual_corr: float,
    stress_corr: float,
    thresholds: SimilarityThresholds,
) -> tuple[str, str]:
    if common_days < thresholds.min_common_days:
        return "INSUFFICIENT_EVIDENCE", "allow_with_conservative_cap"
    if (
        (pd.notna(mean_jaccard) and mean_jaccard >= thresholds.exact_jaccard)
        and (pd.isna(residual_corr) or residual_corr >= thresholds.exact_residual_corr)
    ):
        return "EXACT_DUPLICATE", "block_duplicate_registration"
    high_overlap = (
        (pd.notna(mean_jaccard) and mean_jaccard >= thresholds.redundant_jaccard)
        or (pd.notna(residual_corr) and residual_corr >= thresholds.redundant_residual_corr)
    )
    high_stress = pd.notna(stress_corr) and stress_corr >= thresholds.stress_coloss_corr
    if same_family:
        if high_overlap:
            return "FAMILY_VARIANT", "enforce_family_cap_or_pick_representative"
        return "CONDITIONALLY_DISTINCT", "keep_under_shared_family_cap"
    if high_overlap:
        return "BEHAVIORALLY_REDUNDANT", "merge_family_or_apply_redundancy_penalty"
    if high_stress:
        return "CONDITIONALLY_DISTINCT", "monitor_tail_coloss_risk"
    return "DISTINCT", "eligible_independent_source"


def build_alpha_similarity_board(
    signals: pd.DataFrame,
    daily_returns: pd.DataFrame | None = None,
    benchmark_returns: pd.Series | None = None,
    *,
    family_map: dict[str, str] | None = None,
    thresholds: SimilarityThresholds = DEFAULT_THRESHOLDS,
) -> pd.DataFrame:
    """Compute pairwise selection overlap, score rank corr, and residual return corr.

    Parameters
    ----------
    signals:
        Long-format signal board with columns ``strategy_id``, ``signal_date``
        (or ``trade_date``), ``stock_code``, and optional ``score``.
    daily_returns:
        Optional DataFrame indexed by ``trade_date`` (columns = ``strategy_id``)
        containing daily strategy returns, or long-format with
        ``[strategy_id, trade_date, net_return]``.
    benchmark_returns:
        Optional Series indexed by ``trade_date`` used to compute excess
        (benchmark-residual) returns so market beta does not inflate
        cross-strategy redundancy.
    family_map:
        Optional ``{strategy_id: family_id}`` mapping.
    """
    sig = _normalize_signals_input(signals)
    families = family_map or {}

    ret_wide = pd.DataFrame()
    active_wide = pd.DataFrame()
    if daily_returns is not None and not daily_returns.empty:
        if {"strategy_id", "trade_date"}.issubset(daily_returns.columns):
            val_col = "net_return" if "net_return" in daily_returns.columns else "return"
            tmp = daily_returns.copy()
            tmp["trade_date"] = pd.to_datetime(tmp["trade_date"], errors="coerce").dt.normalize()
            ret_wide = tmp.pivot_table(
                index="trade_date", columns="strategy_id", values=val_col, aggfunc="mean",
            )
            exp_cols = [c for c in ("active_positions", "capital_usage") if c in tmp.columns]
            if exp_cols:
                active_wide = pd.DataFrame(False, index=ret_wide.index, columns=ret_wide.columns)
                for col in exp_cols:
                    act = tmp.pivot_table(
                        index="trade_date", columns="strategy_id", values=col, aggfunc="max",
                    ).reindex(index=ret_wide.index, columns=ret_wide.columns)
                    active_wide |= act.fillna(0.0).gt(0.0)
                active_wide |= ret_wide.notna() & ret_wide.ne(0.0)
        else:
            ret_wide = daily_returns.copy()
            ret_wide.index = pd.to_datetime(ret_wide.index, errors="coerce").normalize()

    bench = None
    if benchmark_returns is not None and not benchmark_returns.empty:
        bench = pd.to_numeric(benchmark_returns, errors="coerce").copy()
        bench.index = pd.to_datetime(bench.index, errors="coerce").normalize()
        bench = bench.dropna()

    strategy_ids = sorted(set(sig["strategy_id"].unique()) | set(map(str, ret_wide.columns)))
    if len(strategy_ids) < 2:
        return pd.DataFrame(columns=[
            "strategy_a", "strategy_b", "family_a", "family_b", "same_family",
            "common_signal_days", "mean_jaccard", "mean_rank_corr",
            "common_return_days", "raw_return_corr", "residual_return_corr",
            "stress_coloss_corr", "relation_class", "recommended_action",
        ])

    # Pre-index daily stock sets and per-date score dicts (NaN-free)
    stock_sets: dict[str, dict[pd.Timestamp, set[str]]] = {}
    score_maps: dict[str, dict[pd.Timestamp, dict[str, float]]] = {}
    for sid, grp in sig.groupby("strategy_id", sort=False):
        stock_sets[sid] = grp.groupby("signal_date")["stock_code"].apply(set).to_dict()
        scored = grp.dropna(subset=["score"])
        if not scored.empty:
            dedup = scored.drop_duplicates(["signal_date", "stock_code"], keep="last")
            per_date: dict[pd.Timestamp, dict[str, float]] = {}
            for dt, g in dedup.groupby("signal_date", sort=False):
                per_date[dt] = dict(zip(g["stock_code"].tolist(), g["score"].astype(float).tolist()))
            score_maps[sid] = per_date
        else:
            score_maps[sid] = {}

    def _fast_spearman(xa: np.ndarray, xb: np.ndarray) -> float:
        ra = pd.Series(xa).rank().to_numpy(dtype=float)
        rb = pd.Series(xb).rank().to_numpy(dtype=float)
        da = ra - ra.mean()
        db = rb - rb.mean()
        denom = float(np.sqrt(np.dot(da, da) * np.dot(db, db)))
        return float(np.dot(da, db) / denom) if denom > 0.0 else np.nan

    stress_dates: set[pd.Timestamp] = set()
    if bench is not None and len(bench) >= 10:
        cutoff = float(bench.quantile(thresholds.stress_quantile))
        stress_dates = set(bench.index[bench <= cutoff])

    rows: list[dict[str, object]] = []
    for i in range(len(strategy_ids)):
        for j in range(i + 1, len(strategy_ids)):
            a, b = strategy_ids[i], strategy_ids[j]
            sets_a, sets_b = stock_sets.get(a, {}), stock_sets.get(b, {})
            common_sig_dates = sorted(set(sets_a) & set(sets_b))
            mean_jaccard = np.nan
            rank_corrs: list[float] = []
            sa_map, sb_map = score_maps.get(a, {}), score_maps.get(b, {})
            if common_sig_dates:
                jaccards: list[float] = []
                for d in common_sig_dates:
                    set_a, set_b = sets_a[d], sets_b[d]
                    inter = set_a & set_b
                    union_len = len(set_a) + len(set_b) - len(inter)
                    jaccards.append(len(inter) / union_len if union_len > 0 else 0.0)
                    if len(inter) >= 5 and d in sa_map and d in sb_map:
                        sa_d, sb_d = sa_map[d], sb_map[d]
                        keys = [k for k in inter if k in sa_d and k in sb_d]
                        if len(keys) >= 5:
                            va = np.fromiter((sa_d[k] for k in keys), dtype=float, count=len(keys))
                            vb = np.fromiter((sb_d[k] for k in keys), dtype=float, count=len(keys))
                            c = _fast_spearman(va, vb)
                            if np.isfinite(c):
                                rank_corrs.append(c)
                mean_jaccard = float(np.mean(jaccards))
            mean_rank_corr = float(np.mean(rank_corrs)) if rank_corrs else np.nan

            # Return & benchmark-residual correlations (active days only)
            raw_corr = np.nan
            residual_corr = np.nan
            stress_corr = np.nan
            common_ret_days = 0
            if a in ret_wide.columns and b in ret_wide.columns:
                pair_ret = ret_wide[[a, b]].dropna()
                if not active_wide.empty and a in active_wide.columns and b in active_wide.columns:
                    both_act = active_wide.loc[pair_ret.index, a] & active_wide.loc[pair_ret.index, b]
                    pair_ret = pair_ret.loc[both_act]
                else:
                    pair_ret = pair_ret.loc[(pair_ret[a] != 0.0) | (pair_ret[b] != 0.0)]
                common_ret_days = int(len(pair_ret))
                if common_ret_days >= 5 and pair_ret[a].std() > 0 and pair_ret[b].std() > 0:
                    raw_corr = float(pair_ret[a].corr(pair_ret[b]))
                if bench is not None and common_ret_days >= 5:
                    aligned_b = bench.reindex(pair_ret.index).dropna()
                    if len(aligned_b) >= 5:
                        x = aligned_b.to_numpy(dtype=float)
                        ya = pair_ret.loc[aligned_b.index, a].to_numpy(dtype=float)
                        yb = pair_ret.loc[aligned_b.index, b].to_numpy(dtype=float)
                        xc = x - x.mean()
                        var_x = float(np.dot(xc, xc))
                        if var_x > 1e-12:
                            beta_a = float(np.dot(xc, ya - ya.mean()) / var_x)
                            beta_b = float(np.dot(xc, yb - yb.mean()) / var_x)
                            ea = (ya - ya.mean()) - beta_a * xc
                            eb = (yb - yb.mean()) - beta_b * xc
                        else:
                            ea = ya - ya.mean()
                            eb = yb - yb.mean()
                        denom = float(np.sqrt(np.dot(ea, ea) * np.dot(eb, eb)))
                        if denom > 1e-12:
                            residual_corr = float(np.dot(ea, eb) / denom)
                    s_idx = [d for d in pair_ret.index if d in stress_dates]
                    if len(s_idx) >= 5:
                        sa_s, sb_s = pair_ret.loc[s_idx, a], pair_ret.loc[s_idx, b]
                        if sa_s.std() > 0 and sb_s.std() > 0:
                            stress_corr = float(sa_s.corr(sb_s))
                elif pd.notna(raw_corr):
                    residual_corr = raw_corr

            fam_a = str(families.get(a, "unclassified"))
            fam_b = str(families.get(b, "unclassified"))
            same_family = fam_a == fam_b and fam_a != "unclassified"
            eff_days = max(len(common_sig_dates), common_ret_days)
            rel_class, action = _classify_pair(
                same_family=same_family,
                common_days=eff_days,
                mean_jaccard=mean_jaccard,
                residual_corr=residual_corr,
                stress_corr=stress_corr,
                thresholds=thresholds,
            )
            rows.append({
                "strategy_a": a,
                "strategy_b": b,
                "family_a": fam_a,
                "family_b": fam_b,
                "same_family": same_family,
                "common_signal_days": len(common_sig_dates),
                "mean_jaccard": round(mean_jaccard, 4) if pd.notna(mean_jaccard) else np.nan,
                "mean_rank_corr": round(mean_rank_corr, 4) if pd.notna(mean_rank_corr) else np.nan,
                "common_return_days": common_ret_days,
                "raw_return_corr": round(raw_corr, 4) if pd.notna(raw_corr) else np.nan,
                "residual_return_corr": round(residual_corr, 4) if pd.notna(residual_corr) else np.nan,
                "stress_coloss_corr": round(stress_corr, 4) if pd.notna(stress_corr) else np.nan,
                "relation_class": rel_class,
                "recommended_action": action,
            })

    board = pd.DataFrame(rows)
    return board.sort_values(
        ["relation_class", "mean_jaccard", "residual_return_corr"],
        ascending=[True, False, False],
        na_position="last",
    ).reset_index(drop=True)


def check_new_strategy_duplicate(
    candidate_id: str,
    candidate_signals: pd.DataFrame,
    existing_signals: pd.DataFrame,
    *,
    daily_returns: pd.DataFrame | None = None,
    benchmark_returns: pd.Series | None = None,
    family_map: dict[str, str] | None = None,
    thresholds: SimilarityThresholds = DEFAULT_THRESHOLDS,
) -> tuple[bool, pd.DataFrame]:
    """Admission pre-check gate: returns ``(allowed, offending_rows)``.

    Blocks onboarding only on deterministic ``EXACT_DUPLICATE`` matches; flags
    ``BEHAVIORALLY_REDUNDANT`` / ``FAMILY_VARIANT`` pairs in the returned board
    for family-cap governance without silently discarding the candidate.
    """
    combined = pd.concat([existing_signals, candidate_signals], ignore_index=True)
    board = build_alpha_similarity_board(
        combined,
        daily_returns=daily_returns,
        benchmark_returns=benchmark_returns,
        family_map=family_map,
        thresholds=thresholds,
    )
    if board.empty:
        return True, board
    relevant = board[
        board["strategy_a"].eq(candidate_id) | board["strategy_b"].eq(candidate_id)
    ].copy()
    exact_hits = relevant[relevant["relation_class"].eq("EXACT_DUPLICATE")]
    return exact_hits.empty, relevant


__all__ = [
    "DEFAULT_THRESHOLDS",
    "SimilarityThresholds",
    "build_alpha_similarity_board",
    "check_new_strategy_duplicate",
]
