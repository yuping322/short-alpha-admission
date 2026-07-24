# Evidence summary: micro_cap_core_v2

## What this is

`micro_cap_core_v1` plus a national-nine-articles-style fundamental
screen (`roe_waa > 0` and `ocf_to_profit > 0`, via this project's
existing `quality_factors.merge_quality_into_panel`). This is an
**optimization of an existing strategy**, not a new independent alpha
source -- both versions select on the same underlying factor
(ascending market-cap rank); v2 just narrows the candidate pool before
ranking.

## Fail-closed on missing data

A stock with no `fina_indicator` coverage at all is **excluded**, not
silently included. This matches this project's general convention
(`block_st`, `block_suspended`, etc. in the execution config) of
treating "cannot verify" as "not eligible" rather than "eligible by
default."

## What is NOT claimed

- No claim that the screen improves return or reduces drawdown --
  that must be measured by running v1 and v2 side by side, not assumed.
- The screen is narrower than a true national-nine-articles filter
  (no audit opinion, no dividend history) -- see the strategy card's
  `expected_defects`.
- No threshold sweep was performed; `roe_waa > 0` and
  `ocf_to_profit > 0` are the simplest possible cutoffs, not tuned.

## Falsification conditions (from the strategy card)

No improvement in net return/drawdown relative to v1 under unified
cost, or the screen shrinking the eligible universe enough to undermine
v1's large-capacity design goal.
