# Evidence summary: max_lottery_demand_v1

## What this is

An independently-authored implementation of the standard MAX
(Bali-Cakici-Whitelaw) lottery-demand factor: the maximum daily return
over a trailing 20-day window, ranked cross-sectionally.

## Why it was selected, and why the source changed mid-course

F-06 in the terminal strategy audit, which pointed to
`78 国盛多因子系列选股体系...(9大类共59个因子).txt` as the source. Direct
review of that file during this batch found the referenced
`return_max_20d` column exists only inside a commented-out block, with
values sourced from an external precomputed CSV not present in this
repository -- there is no portable formula to migrate. The file's
actual active factor combo uses a low-volatility tilt (`ivr_1m`), not
MAX. Rather than silently substitute a different factor under the same
audit label, this is documented as an independent implementation of the
standard MAX definition, not a port.

## What is NOT claimed

- This is not a migration of any source file's code -- there is nothing
  to migrate (see above).
- No prior backtest evidence exists anywhere for this exact
  construction in either sign direction. The terminal strategy audit's
  economic narrative (retail lottery demand during sentiment-diffusion
  windows favors high-MAX) is not assumed to be correct; whether high-
  or low-MAX performs better in this market/period is exactly the open
  question an admission run must answer.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive under the current
(high-MAX-preferred) sign convention. If negative, the natural next
step is testing the negated (low-MAX-preferred) direction as a new,
separately-registered version -- not silently flipping this card's sign.
