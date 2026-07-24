# Evidence summary: panic_rebound_v1

## What this is

A source-level port of jk2bt's `30 错杀反弹` (养家大哥), with a disclosed
mechanism adaptation: the source builds a synthetic index from a fixed
5-name held basket's own daily returns and uses it, stateful and
path-dependent, to judge market-wide panic and to size a trailing stop.
This project's builder protocol (`validate_inputs`/`build_signals`) must
be stateless and cross-sectional per day, so this port redefines the
same two frozen thresholds (85% panic ratio, 22% drawdown-from-10-day-
high) at the CSI1000 bottom-market-cap-quartile pool level instead.

## Why it was selected

R-01 in the terminal strategy audit's cluster taxonomy -- the panic-
reversal mechanism was previously entirely absent from this registry.
It is designed to be active during the exact regime (systematic
sell-off) where this project's existing D-cluster (打板/情绪) strategies
lose money, making it a candidate for genuine diversification rather
than a same-day-loss duplicate.

## What is NOT claimed

- This is not a faithful reproduction of the source. The held-basket
  mechanism is fundamentally different from a pool-level cross-
  sectional gate, and this project has not verified the two produce
  similar signal timing or frequency.
- No source backtest numbers exist to compare against -- the source
  file does not report a verifiable annualized return figure this
  project can independently check.
- The source's path-dependent trailing stop and variable hold length
  are not modeled.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or the pool-level panic
definition turning out to be effectively uncorrelated with what the
source's held-basket construction would have flagged (which this
project cannot directly test without also implementing the stateful
version, and has chosen not to for now).
