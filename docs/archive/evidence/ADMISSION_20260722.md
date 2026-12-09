> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Admission evidence — 2026-07-22

This is the repository-level receipt for the DATA_READY and observation-mode
admission work. Runtime parquet outputs remain under the ignored `var/` tree;
this document records the reproducible configuration and gate interpretation.

## Data contract

- Research: 2021-01-01 through 2022-12-31.
- Validation: 2023-01-01 through 2024-09-24.
- Lockbox: 2024-09-24 through 2026-07-10.
- Normal out-of-sample run: 2026-07-11 through 2026-07-17.
- Boundary convention: the 2024-09-24 session belongs to lockbox only.
- Formal release: `var/short_alpha_review/data_refresh/trade_date=2026-07-17`;
  status `DATA_READY`, schema `data_release/1.1`.
- The source trade calendar had a June–July 2026 hole. The local provider now
  repairs only dates observed in the CSI1000 benchmark, and records
  `calendar_repaired_from_benchmark`; it does not synthesize weekdays.

## Admission interpretation

Batch2 and Batch3 onboarding profiles explicitly set
`admission.defer_return_gate: true`. Historical return signs remain in the
period boards, but a non-positive validation/lockbox mean is no longer a hard
Reject for onboarding; it is a Watch unless a data/engineering/risk hard block
exists. This is observation mode, not production promotion.

`micro_cap_core_v1` was re-run as `micro_cap_observe_20260722` and is Watch.
Its overlap and capacity evidence are `ok`; combo evidence is explicitly
`not_applicable_observation_only`; style attribution and forward sessions are
still absent, so it cannot be ACTIVE or start forward paper.

## Remaining gates

No strategy is ACTIVE from these onboarding books. A formal forward session
still requires a completed forward session, populated style/combination/capacity
and overlap evidence, and at least 60 complete forward sessions. The completed
run receipts are:

- Batch2: `var/short_alpha_review/runs/batch2_data_ready_20260722_final`
  (13/13 engineering PASS, 13/13 Watch).
- Batch3: `var/short_alpha_review/runs/batch3_data_ready_20260722_final`
  (16/16 engineering PASS, 16/16 Watch).

The compact decision ledger is committed as
`docs/evidence/admission_decisions_20260722.csv`; full parquet evidence remains
under the ignored runtime tree.

The online candidate book is the v1 profile: 11 runnable entries (plus 6
archived definitions); the formal v6 book has 4 entries. The operational shell
currently defaults to the engineering-corrected r1 profiles, which are a
separate reduced 4+5 execution configuration and should not be conflated with
the v1 inventory count.
