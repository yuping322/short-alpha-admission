# Evidence summary: first_board_low_open_v1

## What this is

A source-level port of jk2bt's `78 首板低开策略-终极版` (蓝猫量化): two
parallel next-morning-gap pools built from yesterday's return and
today's open gap, betting the initial dip after a strong prior-day move
gets bought.

## Why it was selected

D-01 in the terminal strategy audit. Distinct from every other D-cluster
strategy in this registry (`limit_up_continuation_v1`,
`broken_board_reversal_v1`, `limit_up_leader_v1`/`_gated_v1`,
`board_reject_rebound_v1`), which all trade some form of the board
streak itself -- this trades the overnight gap.

## What is NOT claimed

- The source title's "最大回撤15%，年化50%" is self-reported with no
  verifiable methodology and is explicitly flagged
  `self_reported_not_independently_verified` in
  `reference_metrics.json`.
- Most importantly: the source is a genuine same-day intraday strategy
  (09:30 decision, 11:25/14:30 exit). This project's execution layer
  offers only T+1 entry for every strategy in this registry, so this
  port trades a day later than the source's premise -- this is a
  structural mismatch, not a minor implementation detail, and is the
  single most important thing to check once real data is available.
- CSI1000 domain substituted for the source's SSE+SZSE Composite union.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive under the T+1 execution
model -- given the execution-timing mismatch above, a negative result
here would not necessarily mean the source's own same-day edge (if any)
does not exist, only that it does not survive a 1-day delay.
