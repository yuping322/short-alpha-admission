# Admission evidence — 2026-07-22

This is the repository-level receipt for the DATA_READY and observation-mode
admission work. Runtime parquet outputs remain under the ignored `var/` tree;
this document records the reproducible configuration and gate interpretation.

## Data contract

- Research: 2021-01-01 through 2022-12-31.
- Validation: 2023-01-01 through 2024-09-23.
- Lockbox: 2024-09-24 through 2026-07-17.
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
still requires a completed admission run, populated style/combination/capacity
and overlap evidence, and at least 60 complete forward sessions. Batch3 full
execution was started but stopped before publication because the existing
row-wise accounting hotspot exceeded 20 minutes. The exact-date full Batch2
rerun hit the same hotspot. Thus the earlier `/tmp` full runs remain historical
evidence; this receipt does not claim a complete new Batch2/3 decision table.
