# Evidence summary: oversold_rebound_v1

## What this is

A source-level port of jk2bt's `93 超跌反弹v1.0` (_查尔斯葱_): a
right-side-confirmed oversold rebound. Unlike `panic_rebound_v1` (which
buys into an ongoing panic drawdown), this strategy waits for
confirmation -- a fresh MA55 upcross after 1-3 crossings in 40 days,
plus a 10-day low equal to the 60-day low (no new low made outside the
recent window) -- before entering.

## Why it was selected

R-02 in the terminal strategy audit's cluster taxonomy. Registered
alongside R-01 (`panic_rebound_v1`) as the audit's two named R-cluster
representatives, deliberately keeping both so left-side (immediate) and
right-side (confirmed) reversal mechanisms can be compared once real
data is available.

## What is NOT claimed

- The source's title claims "3年2.3倍" (2.3x over 3 years); this
  project has no visibility into the backtest universe, cost model, or
  exact period behind that number, so it is not recorded as a
  reference metric and must not be treated as evidence.
- The ROE-based Top-10-then-Top-5 two-stage selection was simplified to
  a single Top-5-by-ROE ranking; this is a structural simplification,
  not a parameter change.
- The `circ_mv_cny > 50e8` floor is this project's disclosed
  interpretation of an ambiguous source threshold ("circulating_cap
  >50"), not a verified unit match.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or the right-side
confirmation signal turning out to be no better than an unconfirmed
simple MA55 upcross (which would suggest the confirmation logic adds
lag without adding edge).
