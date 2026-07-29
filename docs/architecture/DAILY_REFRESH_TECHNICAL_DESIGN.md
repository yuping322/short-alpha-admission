# Daily Refresh And Forward Paper Design

> Document status: target operational design. Confirm current commands and readiness gates in [CURRENT_STATE.md](../operations/CURRENT_STATE.md).

## Purpose

The paper book may create a signal for `T` only after a point-in-time-safe
release confirms all of its required `T` data.  The pipeline is deliberately
paper-only: it creates simulated T+1 orders and never calls a broker.

The mandatory daily inputs are `stock_daily`, `stk_limit`, PIT `st_flags_pit`,
`daily_basic`, `moneyflow`, CSI1000 benchmark, trade calendar, PCR, and the
E5c base-factor cache.  LHB is event-driven (`WARN` when there is no event); industry
membership is a slow-moving PIT mapping that is carried forward from its last
known effective date and is not a daily vendor gate.

## Runtime Shape

```text
Tushare + AkShare
        |
        v
run_daily_refresh.py
  fetch -> normalize -> validate -> stage -> publish overlays
        |
        v
ops/daily_refresh.py
  profile-aware source gate -> immutable DATA_READY release
        |
        v
run_paper.py --book-kind FORWARD
  frozen-book gate -> T signals -> simulated T+1 orders
```

There are two different receipts on purpose:

| Artifact | Location | Mutability | Meaning |
|---|---|---|---|
| Operational refresh receipt | `var/short_alpha_review/daily_refresh_runs/trade_date=T/` | retryable | per-source staging, validation, publish progress |
| Formal data release | `var/short_alpha_review/data_refresh/trade_date=T/` | immutable | profile, source snapshot and `DATA_READY` decision used by forward paper |
| Formal paper session | `var/short_alpha_review/paper/forward_paper_daily_v6/sessions/trade_date=T/` | immutable | four-strategy status, signals, orders, fills and PnL |
| Candidate paper session | `var/short_alpha_review/paper/forward_paper_candidates_v1/sessions/trade_date=T/` | immutable | 11 runnable strategies; 6 definitions archived pending feeds |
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
| E5c cache | project-owned embedded E5c formula | `data/factor_cache/e5c_embedded_v2/YYYY/T/factors.parquet` | three required factor columns and unique stock-date keys |

Daily overlays are immutable per date and take precedence over legacy per-stock
history in `LocalTushareProvider`.  This avoids rewriting thousands of large
historical files every evening.  The provider only suppresses a legacy row
when an overlay has the same primary key; legacy duplicate keys remain visible
to contract validation.

## E5c Ownership

`analysis_v2` is optional research infrastructure, not a daily production
dependency.  The cache is calculated from the strategy's existing embedded
formula using canonical historical prices plus the staged T-day prices.  It is
written in a compatibility schema (`date`, `symbol`, three base factors), then
read by the local provider as canonical `trade_date`, `stock_code` fields.

This fixes the previous CLI/documentation mismatch without silently changing
the E5c strategy formula.  The factor producer version is encoded in the
cache root (`e5c_embedded_v2`).

## Operations

The single operator command is:

```bash
env PYTHONPATH=src .venv/bin/python \
  ops/daily_refresh.py refresh \
  --trade-date YYYY-MM-DD \
  --profile config/strategy_profiles/forward_paper_daily_v6.yaml
```

It invokes the unified staged refresh with PCR and E5c, then publishes the
profile-aware release.  A non-`DATA_READY` refresh exits before paper can run.

`tools/run_formal_cron.sh [YYYY-MM-DD]` is the stable scheduler entrypoint. Its
job guard bounds total runtime, persists terminal state, detects a previous
reboot/interruption, and invokes `ops/formal_schedule.py` to backfill missing
open sessions oldest-first. Each `daily_paper_pipeline.sh` child takes the
book lock, bounds refresh attempts, performs the read-only `regime_check`, and
appends one formal session. Candidate books use the separate guarded
`tools/run_candidate_cron.sh`; one strategy failure does not prevent remaining
books from running. Credentials are never written to artifacts or logs.

After the paper session, the wrapper creates a dated rolling review directory.
This is separate from the fixed baseline directory and contains the current
paper book plus the forward gate evidence board. A retry for the same trade date
may rebuild this derived directory with explicit `--overwrite`; it never
overwrites the fixed baseline directory.

`forward_paper_daily_v6` is the frozen formal forward-paper book. Its first
eligible signal date is `2026-07-20` and it contains the four current
strategies (`e5c`, `industry_heat`, `lhb_overlay`, `moneyflow_repair`). The
separate `forward_paper_candidates_v1` profile records 17 paper-roster entries,
of which 11 are runnable and 6 are archived pending current-date data feeds.
Neither is a production book or can place real orders. Earlier
v5/v18 books remain read-only and cannot be appended to.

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

For `2026-07-17`, the unified release passed all eight daily datasets, PCR and
the 5,522-row E5c cache.  The profile-aware formal release was `DATA_READY`,
the forward preflight had zero blocking rows, and the four-strategy rehearsal
workflow was written successfully.  The current frozen forward book starts on
`2026-07-20`; it has no forward session as of this design date.  Unit coverage
verifies complete publish, blocked publish, calendar fallback, project-owned
E5c output, overlay precedence, legacy date normalization and industry PIT
carry-forward.
