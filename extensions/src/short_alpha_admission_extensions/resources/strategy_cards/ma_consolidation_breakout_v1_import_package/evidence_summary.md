# Evidence summary: ma_consolidation_breakout_v1

## What this is

A source-level port of jk2bt's `41 均线黏合，突破前三十个交易日最高点选股法`
(fireflytxy): narrow-range consolidation (MA13/34/55 mutually within 3%
at two historical checkpoints) followed by a breakout above the 30-day
high, with a bullish moving-average stack.

## Why it was selected

T-01 in the terminal strategy audit. This project's own strategy audit
(conducted before this batch) identified the trend/breakout cluster as
the most significant mechanism gap in the current roster: the only
existing trend representative, `e5c`, is a complex embedded factor
model with a -8.4% historical annualized return, and the audit could
not distinguish "e5c's specific formula is weak" from "trend has no
alpha in this data" without a second, independently-constructed trend
strategy. This is that second strategy.

## What is NOT claimed

- A source window-labelling ambiguity exists (see the strategy card's
  `point_in_time_risks` and this package's `known_issues`) and is not
  silently resolved in either direction.
- No prior backtest evidence exists anywhere for this exact
  construction that this project can independently verify.
- The source's path-dependent exit and rebuy cooldown are not modeled.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or a high PnL correlation
with `e5c` (which would mean this strategy failed to provide the
independent trend-cluster test it was built for).
