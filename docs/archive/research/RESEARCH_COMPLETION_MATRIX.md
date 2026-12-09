> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Research Completion Matrix（历史证据）

> Document status: dated research evidence. It is not a substitute for the current runtime status or an approval decision. Paths and book IDs in this file refer to the historical evidence package; current paths are documented in `docs/operations/CURRENT_STATE.md`.

This matrix is the human-readable boundary for the current four-strategy
research package. It deliberately separates engineering completion from
research evidence completion.

| Requirement | Evidence | Status | What is still required |
|---|---|---|---|
| Fixed HTML baseline | `output/short_alpha_review/longitudinal/unified_four_strategy_long_v1_20260718c/longitudinal_report.html` and its manifest | PASS | Never overwrite; new views must use a new directory |
| Run reproducibility | Run manifest, runtime hash, resolved config hash, market-data snapshot hash, strategy/Card hashes, artifact hashes | PASS | Every new run must retain the same fields |
| Baseline comparison | `baseline_registry.json` and `baseline_change_classification` | PASS | Only `STRATEGY_CHANGE_ONLY` is a direct strategy comparison |
| Long history | 2021-2026 period and yearly boards | PASS | No admission decision from one historical run alone |
| OOS/holdout structure | Research, validation and lockbox boards | PASS structurally | Gate and strategy conclusions still need independent forward evidence |
| Market state | T-day regime snapshot with phase label, coverage and data health | PASS structurally | Keep checking each real T-day; `BLOCK` cannot produce forward paper |
| Activation policy | Candidate enable/downweight/pause plan with frozen policy hash | FROZEN CANDIDATE | Must pass independent holdout; currently `OBSERVE_ONLY` |
| Rolling paper | Immutable v18 book, session manifests and rolling-review path | READY_NO_SESSIONS | Accumulate at least 60 complete real forward sessions |
| LHB diagnosis | Event, tradability, gap, rejection and D1/D2/D3 boards | PASS diagnosis | Current evidence supports `PAUSE_CANDIDATE`; any new event definition needs a new admission run |
| E5c health | Year/regime/cost/capacity/overlap boards | PASS diagnosis | Do not apply reduction until the paper/profile decision is explicitly approved |
| Moneyflow repair health | Year/regime/cost/capacity/marginal contribution boards | PASS diagnosis | Verify that 2025-2026 strength persists in forward paper |
| Industry heat health | Year/regime/cost/signal scarcity/capacity boards | PASS diagnosis | Treat low overlap together with low active count; do not call it core alpha |
| Strategy disposition | `review_strategy_disposition.csv` | HUMAN REVIEW ONLY | Apply only in a new approved paper/profile version |
| Final admission | Completion audit | NOT COMPLETE | Blocked by `gate_holdout` and `forward_paper_sessions` |

## Current Frozen Objects

- Historical baseline: `unified_four_strategy_long_v1_20260718c`
- Fixed HTML: `output/short_alpha_review/longitudinal/unified_four_strategy_long_v1_20260718c/`
- Derived review: `output/short_alpha_review/longitudinal/unified_four_strategy_long_v1_20260718c_enhanced/`
- Formal forward book: `output/short_alpha_review/paper/forward_paper_daily_v6/`
- Broad candidate book: `output/short_alpha_review/paper/forward_paper_candidates_v1/`
- Forward policy: Python preset `forward_holdout_v1`
- Latest observed regime: `2026-07-17`, `STRESS / 风险收缩`

## Admission Rule

The project is not research-complete until the audit reports no
`gate_holdout` or `forward_paper_sessions` blocker. A green backtest, a green
HTML hash, or a successful engineering rehearsal is not a substitute for that
evidence.
