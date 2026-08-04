# Evidence summary: industry_reversal_v1

## What this is
analysis_v2's registered production factor `industry_reversal_20d/60d`: factor =
-(SW industry trailing N-day cumulative return). Buy stocks in the most
beaten-down industries. Batch3 Group A, source #A1.

## Why it is orthogonal
The registry's existing `industry_heat` family bets on sector momentum/diffusion
(buy hot sectors). This is the opposite mechanism (buy weak sectors). The
falsification condition explicitly flags high correlation with `industry_heat` as
a reason to reject.

## Evidence and its limits
CSI1000 walk-forward (IS 2023-2025 / OOS 2026): 20d OOS IC +0.055/IR +0.49; 60d
OOS IC +0.132/IR +1.05. OOS IC exceeded IS -- the effect did not decay. But this
is factor-level Rank IC, not a strategy-level backtest under this project's cost
model; the admission run is the first joint test.

## Substitution
SW L2 (~91 industries) not L1 (~31); equal-weight industry return proxies the
industry index (as the source's own conservative estimate did).

## Falsification (from the card)
Unified-cost lockbox net return non-positive, or high PnL correlation with
`industry_heat`.
