# Evidence summary: board_reject_rebound_v1

## What this is

A source-level port of jk2bt's `50 昨日炸板股策略` (WiseFurther): buys
names whose intraday high touched the limit-up price yesterday but
closed below it (a same-day board rejection), filtered for a green
candle and a small upper shadow, gated by market breadth.

## Why it was selected

D-13 in the terminal strategy audit. Fourth limit_up_ecology family
member. Deliberately kept distinct from `broken_board_reversal_v1`
(which requires having actually closed locked on a prior day before
losing the lock) -- this catches a same-day rejection that never
closed locked at all.

## What is NOT claimed

- This strategy is not guaranteed selection-disjoint from
  `broken_board_reversal_v1`. A name could satisfy both conditions on
  the same signal date. This is disclosed in both the module docstring
  and the strategy card, not hidden behind a false exclusivity claim
  (unlike `limit_up_continuation_v1` vs. `broken_board_reversal_v1`,
  which are disjoint by construction).
- The market gate is a single-index proxy for the source's multi-index
  breadth check.
- The source's intraday reclaim trigger is not modeled.
- No prior backtest evidence exists anywhere for this exact
  construction.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or a PnL/name overlap
with `broken_board_reversal_v1` high enough that this strategy adds no
independent signal to the family.
