# Evidence summary: limit_up_leader_v1 / limit_up_leader_gated_v1

## What this is

A source-level port of two related jk2bt strategies: `02 连板龙头策略`
(wywy1995, D-05, ungated) and `20 冲天炮最高板策略` (jqz1226, D-06, adds
a market-breadth gate). Both buy the market-wide maximum consecutive-
board-height leader(s) each day, sharing this project's
`limit_up_ecology.py` streak arithmetic already used by
`limit_up_continuation_v1` and `broken_board_reversal_v1`.

## Why it was selected

D-05/D-06 in the terminal strategy audit. Third and fourth
limit_up_ecology family members -- a genuinely different selection rule
(unbounded market-wide maximum vs. `limit_up_continuation_v1`'s bounded
[1,2]-day band) rather than a parameter variant of an existing member.

## What is NOT claimed

- D-06's gate is an approximation of the source's "market-wide
  limit-up count > 3" using the closest metric this project's data
  actually computes (max board height > 2), not the literal source
  metric.
- The source's queue-join limit-order fill and path-dependent exit are
  not modeled.
- No prior backtest evidence exists anywhere for either configuration.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive for either variant, or a
PnL correlation with `limit_up_continuation_v1`/`broken_board_reversal_v1`
high enough to suggest this is not adding an independent selection
mechanism to the family.
