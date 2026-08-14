# Daily Refresh And Forward Paper Design

> Document status: current operational design. Confirm the latest runtime facts and book IDs in [CURRENT_STATE.md](../operations/CURRENT_STATE.md).

## Purpose

The paper book may create a signal for `T` only after a point-in-time-safe
release confirms all of its required `T` data.  The pipeline is deliberately
paper-only: it creates simulated T+1 orders and never calls a broker.

The mandatory daily inputs are `stock_daily`, `stk_limit`, PIT `st_flags_pit`,
`daily_basic`, `moneyflow`, CSI1000 benchmark, trade calendar, and PCR.  PIT
industry membership is refreshed from its provider-owned source when requested;
it is a slow-moving mapping rather than a daily vendor gate.  LHB is
event-driven (`WARN` when there is no event).

## Runtime Shape

```text
Tushare + AkShare
        |
        v
short-alpha-admission data-refresh
  fetch -> normalize -> validate -> stage -> publish overlays
        |
        v
short-alpha-admission data-refresh
  profile-aware source gate -> immutable DATA_READY release
        |
        v
short-alpha-admission paper --book-kind FORWARD
  frozen-book gate -> T signals -> simulated T+1 orders
```

There are two different receipts on purpose:

| Artifact | Location | Mutability | Meaning |
|---|---|---|---|
| Operational refresh receipt | `var/short_alpha_review/daily_refresh_runs/trade_date=T/` | retryable | per-source staging, validation, publish progress |
| Formal data release | `var/short_alpha_review/data_refresh/trade_date=T/` | immutable | profile, source snapshot and `DATA_READY` decision used by forward paper |
| Formal paper session | `var/short_alpha_review/paper/forward_paper_daily_v7_standalone_v1/sessions/trade_date=T/` | immutable | selected paper roster status, signals, orders, fills and PnL |
| Candidate paper session | `var/short_alpha_review/paper/forward_paper_candidates_v2_standalone_v1/sessions/trade_date=T/` | immutable | explicit candidate inventory; zero-weight entries remain observable only |
| Rolling review | `var/short_alpha_review/longitudinal/rolling/<book_id>/trade_date=T/` | versioned | fixed baseline, paper sessions and forward gate evidence |

Keeping the first two paths separate prevents an interrupted download receipt
from masquerading as a release.

## Sources And Destinations

| Dataset | Provider | Published form | Required check |
|---|---|---|---|
| `stock_daily` | Tushare `daily` | `data/daily_refresh/stock_daily/trade_date=T.parquet` overlay | valid T OHLC, 5,522 rows in the verified release |
| `stk_limit` | Tushare `stk_limit` | daily overlay | valid upper/lower limits |
| `st_flags_pit` | Tushare name-change history | provider-derived PIT table | valid T-day `is_st_pit` for at least 95% of the CSI1000 universe; otherwise block |
| `daily_basic` | Tushare `daily_basic` | daily overlay | valid T keys and fundamentals |
| `moneyflow` | Tushare `moneyflow` | daily overlay | valid T keys; eligible universe coverage is checked in paper |
| CSI1000 | Tushare `index_daily` | benchmark aggregate | one valid T row |
| calendar | Tushare `trade_cal` | calendar aggregate | if vendor lags but all-market daily data exists, a provenance-tagged open-day row is derived |
| PCR | AkShare SSE options | PCR aggregate | non-null `pcr_volume` |

Daily overlays are immutable per date and take precedence over legacy per-stock
history in `LocalTushareProvider`.  This avoids rewriting thousands of large
historical files every evening.  The provider only suppresses a legacy row
when an overlay has the same primary key; legacy duplicate keys remain visible
to contract validation.

## Operations

The single operator command is:

```bash
.venv/bin/short-alpha-admission data-refresh refresh \
  --trade-date YYYY-MM-DD \
  --with-extended
```

It invokes the unified staged refresh with PCR and the explicitly requested PIT
industry overlay, then publishes the profile-aware release.  A non-`DATA_READY`
refresh exits before paper can run.

`tools/run_formal_cron.sh [YYYY-MM-DD]` is the stable scheduler entrypoint. Its
job guard bounds total runtime, persists terminal state, detects a previous
reboot/interruption, and invokes `ops/formal_schedule.py` to backfill missing
open sessions oldest-first. Each `ops/bin/daily_paper_pipeline.sh` child takes the
book lock, bounds refresh attempts, performs the read-only `regime_check`, and
appends one formal session. Candidate books use the separate guarded
`tools/run_candidate_cron.sh`; one strategy failure does not prevent remaining
books from running. Credentials are never written to artifacts or logs.

After the paper session, the wrapper creates a dated rolling review directory.
This is separate from the fixed baseline directory and contains the current
paper book plus the forward gate evidence board. A retry for the same trade date
may rebuild this derived directory with explicit `--overwrite`; it never
overwrites the fixed baseline directory.

`forward_paper_daily_v7_standalone_v1` is the default formal forward-paper
book and `forward_paper_candidates_v2_standalone_v1` is the default candidate
book. Both are paper-only and use the profile explicitly passed by the
pipeline; neither can place real orders. Earlier books remain read-only and
cannot be appended to.

## Failure Rules

- Any required source fails validation: no source batch from that run is
  published and no paper session is created.
- A process interruption leaves `RUNNING`/`PUBLISHING` progress. The next
  guarded run records an `INTERRUPTED` alert, archives the stale refresh
  attempt, and reruns the same date idempotently before advancing.
- Same-date refresh attempts hold one process lock from staging through
  publication and receipt write. Their staging directories are attempt private,
  so two schedulers cannot publish from different pre-commit views.
- A `DATA_BLOCKED` formal release may be superseded by a later same-day
  `DATA_READY` retry; a same-status retry is also superseded when its immutable
  source read-set hash changes. The prior receipt is preserved under the release
  archive for audit.
- Empty LHB on T is a warning, not a failed release.
- A known non-trading date is a successful no-op. An unknown calendar or
  unavailable vendor response remains fail-closed and leaves the book intact.
- A profile change requires a new frozen forward book.  It must never be
  applied to an existing book retroactively.

## Verified Evidence

For `2026-07-17`, the unified release passed all mandatory daily datasets and
PCR.  The profile-aware formal release was `DATA_READY`,
the forward preflight had zero blocking rows, and the four-strategy rehearsal
workflow was written successfully.  The current frozen forward book starts on
`2026-07-20`; it has no forward session as of this design date.  Unit coverage
verifies complete publish, blocked publish, calendar handling, overlay
precedence, date normalization and industry PIT carry-forward.
