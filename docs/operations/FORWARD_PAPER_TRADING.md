# Forward Shadow Paper Trading

## Purpose

The formal book records forward observations for the installed profile
`forward_paper_daily_v8.yaml` (owned by the extension resource catalog) and book
`forward_paper_daily_v8_standalone_v1`. A separate
`forward_paper_candidates_v3` inventory records all 104 unique registry entries:
five candidate ACTIVE sleeves, 97 SHADOW sleeves, one ERROR_BLOCKED row, and
one REJECTED row. Neither book routes live orders.
It is not broker routing, not a live account, and not a place to optimize a
strategy after each bad day.  A session is created only after T-day data has
arrived; the resulting signal is a T+1 planned order.

Paper profile labels such as `ACTIVE`, `SHADOW`, `ERROR_BLOCKED` and `REJECTED`
are inventory/observation labels only. They do not replace the runtime contract:
preflight `READY/BLOCKED`, run `SUCCEEDED/FAILED`, and review
`OK/REJECT/NO_DECISION`.

The new formal baseline is defined by the frozen paper profile:

| Strategy | Allocation | Entry | Holding period |
|---|---:|---|---:|
| E5c Top 30 | 35% / Active | T+1 VWAP | D10 |
| Industry Heat | 15% / Active | T+1 VWAP | D3 |
| Moneyflow repair (legacy control) | 20% | T+1 VWAP | D5 |
| LHB overlay | 5% / Active | T+1 VWAP | D3 |
| Cash | 25% | - | - |

No regime rule changes these weights in the first forward book. Moneyflow's
20% is paper-NAV evidence only; its card remains `legacy_baseline`, its
admission status is `NOT_APPROVED`, and it cannot route live orders. Regime
and activation remain observational outputs. The candidate book runs five
ACTIVE research allocations and measures SHADOW standalone sleeves
independently. Inventory-only rows retain explicit ERROR_BLOCKED or REJECTED
reasons; their NAV is never combined with formal NAV.

## Start Conditions

Create a new book only after all of the following are true:

1. A `DATA_READY` manifest exists for the actual trade date under
   `var/short_alpha_review/data_refresh/`.
2. The preflight command returns no `BLOCK` rows.
3. The book was frozen before the first eligible signal date using
   `short-alpha-admission paper --paper-init --book-kind FORWARD`.
4. The command is run after data is genuinely available, not after a later
   backfill has revealed the day.

Historical catch-up sessions are useful operational evidence but are labelled
`historical_catchup`; only `same_day_forward` sessions count as forward-paper
observations.

## Daily Operation

After the market closes and data updates complete, run the freshness gate:

```bash
.venv/bin/short-alpha-admission data-refresh verify --trade-date YYYY-MM-DD

.venv/bin/short-alpha-admission paper --trade-date YYYY-MM-DD \
  --output-root var/short_alpha_review/paper \
  --run-id forward_paper_daily_v8_standalone_v1 --book-kind FORWARD --check-only
```

`BLOCK` means a strategy is not allowed to form a new T-day signal.  `WARN`
is retained in the immutable audit.  LHB is event driven, but an empty event
day is valid only when the current-date source receipt is present; a non-empty
old LHB file is never treated as proof that today's source was checked.

When the preflight passes, create the session:

```bash
.venv/bin/short-alpha-admission paper --trade-date YYYY-MM-DD \
  --output-root var/short_alpha_review/paper \
  --history-start YYYY-MM-DD --run-id forward_paper_daily_v8_standalone_v1 --book-kind FORWARD
```

The command is idempotent for the same date and frozen configuration.  It
rejects date reversal and rejects overwriting a session made with another
configuration. It writes a session under an attempt-specific staging path,
publishes the session manifest before atomically moving it into `sessions/`,
and only then advances `state.json` and root rollups. A restart therefore
repairs from the newest committed session rather than from partial files.

## Book Layout

```text
var/short_alpha_review/paper/forward_paper_daily_v8_standalone_v1/
  state.json
  manifest.json
  sessions/trade_date=YYYY-MM-DD/
    data_health.parquet
    strategy_status.csv
    signals.parquet
    planned_orders.parquet
    fills.parquet
    holdings.parquet
    daily_pnl.parquet
    manifest.json
  paper_signal_log.parquet
  paper_order_log.parquet
  paper_fill_log.parquet
  paper_holdings.parquet
  paper_daily_pnl.parquet
  paper_data_health.parquet
  paper_rollup_summary.csv
  book_closure.json                 # only after a version cutover
  cancelled_at_cutover.csv          # pending T+1 orders not carried forward
```

Files below `sessions/` are immutable daily evidence. The T+1 fill is computed
from the preceding session's stored `planned_orders.parquet`, never from a
rebuilt historical signal. The root-level parquet
files are rebuilt only by concatenating those sessions.  `manifest.json`
contains hashes so the book can be used as the paper input to `short-alpha-admission review`.
The frozen contract includes profile, computation source, every Strategy Card,
activation-policy, frozen `history_start`, the released data read set, capital,
cost/slippage, participation and order-size assumptions.
Any change requires a new book ID; an existing
forward book is never silently continued with altered logic.
`ops/forward_paper_check.py` reports `INVALID_COMPUTATION`, `INVALID_CARDS`,
`INVALID_POLICY`, stale data receipt, and zero-signal-streak gates when the
corresponding contract or operational evidence drifts.
After a runtime cutover, the predecessor receives an append-only closure
receipt and cannot resume. Its pending orders are recorded as
`CANCELLED_AT_CUTOVER`; they are not silently migrated into the successor.

## Broad Candidate Evidence

The scheduler reuses the formal job's daily market-data refresh, rebuilds the
GDHS PIT panel through the trade date, records same-day after-close receipts,
and publishes a candidate-profile release. The 102 runnable rows each have a
frozen book and run in a separate process with bounded parallelism. This
prevents one large strategy from exhausting memory or erasing results already
produced by other strategies. The two `ERROR_BLOCKED`/`REJECTED` definitions
remain inventory-only rows: they appear in the candidate index but do not
create synthetic `NOT_RUN` sessions or consume daily compute.
`ops/candidate_inventory_check.py` requires all runnable rows to have complete
artifacts and reports inventory-only IDs separately; it fails on a runnable
`FAILED` or `DATA_BLOCKED` result. Candidate NAV never changes the formal v7
readout.

At the end of each candidate run, `ops/candidate_index.py` writes a read-only
daily rollup with one row per strategy and links to the session HTML reports:

```text
~/.short-alpha-admission/candidate-state/candidate-index/
  latest.html
  trade_date=YYYY-MM-DD/index.html
```

The daily page includes all candidate strategies in one searchable dashboard.
Its filters, sortable table, and comparison chart cover run state, result
status, signals, standalone daily/cumulative return, drawdown, execution and
capital-use metrics. Missing return observations remain visible as `—`, rather
than disappearing from the comparison. Clicking a strategy shows an inline
summary and links to a detailed strategy HTML containing the return curve,
complete signal/order/fill/holding tables, execution diagnostics, and manifest
hashes. The page labels first-session T+1 timing and keeps standalone candidate
returns separate from both the formal portfolio and the separately aggregated
candidate portfolio. `ops/candidate_portfolio.py` aggregates only ACTIVE
shards after checking their release ID, computation contract, and history
start agree. It records native sleeve weights separately from allocation-scaled
portfolio weights, so combined exposure cannot be overstated. Candidate review
is immutable and strictly as-of its trade date; it writes exploratory BH/FDR
fields, but PBO remains `REQUIRES_CSCV_TRIAL_RETURNS` until a complete external
trial census and aligned CSCV return matrix are supplied.
The index also reports unreadable or missing artifacts as errors and regenerates
every supported COMPLETE report from immutable session files. The stable
`latest.html` always points to the greatest generated trade date, even after an
older backfill is rerun.
`candidate-index/index.html` lists all generated dates.

The formal scheduler now writes a matching controller-owned daily dashboard:

```text
~/.short-alpha-admission/formal-state/short_alpha_review/formal-index/
  latest.html
  trade_date=YYYY-MM-DD/index.html
```

The formal page is portfolio-first and includes combination NAV/drawdown,
strategy portfolio contribution, execution rejection reasons, activation and
regime state, data health, holdings, and model-to-paper attribution.  The
book-level `paper_report.html` also includes the portfolio equity curve and
current holdings.  A cross-book landing page keeps formal portfolio metrics
separate from candidate standalone metrics:

```text
~/.short-alpha-admission/formal-state/short_alpha_review/daily-index/
  latest.html
  trade_date=YYYY-MM-DD/index.html
```

Candidate daily pages additionally expose an evidence funnel, family-level
aggregation, duplicate selection groups, ACTIVE candidate portfolio history,
and as-of previous-day status changes. Known frozen-runtime/data incompatibilities
are surfaced as `ERROR_BLOCKED` in the candidate index instead of aborting the
full batch; the original computation profile remains unchanged. Candidate
research strategies' consecutive no-signal streaks are diagnostic only and do
not fail the aggregate cron. These are diagnostic views only:
candidate Sharpe/p-value/FDR fields remain exploratory until their minimum
observation and external trial-census requirements are met.

The scheduler/reporting code and frozen computation runtime are separate on
purpose for both formal and candidate jobs. `SAA_FORMAL_PROJECT` and
`SAA_CANDIDATE_PROJECT` must remain at the release/commit recorded by their
books, while the cron wrappers come from the current control release. Updating
the control release must never move either frozen computation runtime.

## What To Review

Daily: source blocks, generated signals, planned T+1 entries, fills/rejections,
current holdings, capital usage, and whether a session completed.

For the current book's first settlement on `2026-07-28`:

```bash
.venv/bin/python -m ops.forward_paper_check \
  --book ../var/short_alpha_review/paper/forward_paper_daily_v8_standalone_v1 \
  --trade-date 2026-07-28
```

Weekly: per-strategy returns, drawdown, turnover, signal count, empty-signal
days, fill ratio, capacity rejects, and overlap across the four formal sleeves
and 102 runnable candidate sleeves. Candidate results remain a separate table.

Monthly: compare forward results with the frozen review expectation. Do not
change parameters from a short run of losses. Record a hypothesis first, test
it outside this project, then import an approved new strategy version. The
60-session research threshold counts only `same_day_forward` sessions with
manifest status `COMPLETE` whose core artifacts and artifact hashes pass
`ops/forward_paper_check.py`; `PARTIAL` or failed sessions do not count. For a
FORWARD book the regime snapshot and activation candidate plan must also be
present.

## Boundaries

- `paper_fill_price` is a simulated T+1 execution price with configured
  slippage; no broker order is sent.
- Current LHB and PCR timestamps still carry the strategy-card PIT warnings.
- A missing/stale source blocks the affected strategy rather than silently
  reusing old data.
- The first session on 2026-07-20 is signal generation only; it has no prior
  orders to settle. On 2026-07-21, inspect fills, `LOT_TOO_SMALL`, capital use
  and first PnL with `ops/forward_paper_check.py`.
- The scheduler retries refresh stages three times with a 15-minute bound per
  attempt. The outer job guard records `RUNNING`, `COMPLETE`, `FAILED`,
  `TIMEOUT`, or `INTERRUPTED`, and persists an `OPEN` alert for every terminal
  failure. A later same-date success marks it `RECOVERED`. A newer successful formal run marks older unresolved alerts
  `SUPERSEDED`; this closes stale incidents without claiming the old date was
  rerun. ACTIVE board-lot rejections remain visible and only block the formal
  check when their ratio exceeds the configured threshold (5% by default).
- `tools/run_formal_cron.sh` and `tools/run_candidate_cron.sh` discover missing
  open sessions and run them oldest-first. A direct forward-paper invocation
  also refuses to skip an exchange session, preventing silent loss of T+1
  settlement. Candidate strategy failures are isolated: remaining books still
  run, while the aggregate job exits failed and alerts.
- Historical candidate catch-up never backdates PIT evidence. It requires the
  same-day receipt preserved under `data/pit_receipts/`; without that evidence
  the retry fails closed and requires operator recovery.
- Before settling persisted T+1 orders, the control release checks that every
  due stock has authoritative Tushare name-change history covering the target
  date. Missing histories are fetched atomically before the immutable data
  release is published; an empty or invalid API response fails the job instead
  of classifying the stock as non-ST.
- The first reliable evaluation window begins only after continuous forward
  sessions. Treat the first 20 trading days as operational validation; use at
  least 60 trading days, and enough sparse LHB events, before discussing a
  strategy conclusion.
