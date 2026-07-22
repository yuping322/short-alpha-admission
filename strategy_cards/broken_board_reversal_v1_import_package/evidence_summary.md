# Evidence summary: broken_board_reversal_v1

## What this is

The "炸板反转" (broken-board reversal) half of the limit-up-ecology
family flagged as P0 in `NEXT_STAGE_BLUEPRINT.md` §2.2: buy stocks that
had a short (1-2 day) board through yesterday's close but are not
locked at limit-up today, betting on a post-break rebound.

## How this came to exist as its own strategy

While completing the remaining ammunition-plan candidates, the original
`limit_up_continuation_v1` code was found to have this exact mechanic
implemented under the "continuation" name -- an economically backwards
label, since a stock that is *not* locked today cannot be "continuing"
a board. `limit_up_continuation_v1` was corrected to require the name
be *currently locked* (a genuine continuation bet), and this
already-implemented, already-tested reversal logic was moved here as
its own registered strategy with the correct name and card.

## Relationship to limit_up_continuation_v1

Selection-disjoint by construction on any given day: continuation
requires `locked_today=True`, reversal requires `locked_today=False`,
for the same `board_height_as_of_yesterday` band. `test_limit_up_ecology.py`
has an explicit test proving these two eligibility conditions can never
both be true for the same row.

## What is NOT claimed

- No prior backtest evidence exists anywhere for this exact
  construction; this admission run is the first test.
- Gap-down breaks (weak open) and intraday breaks (failed defense
  after a normal open) are not distinguished, though they likely have
  different forward-return characteristics -- a future version could
  split them if intraday data becomes available.

## Falsification conditions (from the strategy card)

Unified-cost net return non-positive, or a clear recurrence of the
"high-open + board-lock + liquidity-limited" failure pattern already
falsified for the existing LHB family.
