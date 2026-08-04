# Evidence summary: limit_up_continuation_v1

## What this is

A first implementation of the "涨停生态延续/炸板反转" (limit-up-ecology
continuation/broken-board-reversal) direction flagged as P0 in
`NEXT_STAGE_BLUEPRINT.md` §2.2. This is **not** a migration of any
external strategy or validated result -- there is no prior backtest of
this exact idea anywhere in the reviewed sources (qsearch, analysis_v2,
QuantGPT, or the jk2bt digest).

## Why this counts as "ammunition" despite having zero prior evidence

The ammunition review found the *ingredients* for this family already
sitting in analysis_v2 (`factors/defense_event.py`, `factors/events.py`:
limit-up flags, consecutive-board counters, broken-board divergence
signals) but never assembled into a strategy anywhere. This module
assembles the continuation half using only data this project already
has (`stock_daily` + `stk_limit`) -- no new data pipeline required.

## Correction made during batch2 wave-3

The original v1 code required the selected name to be **not** locked
at limit-up on the signal date -- which is actually the
broken-board-reversal mechanic, not continuation (you cannot bet on a
board "continuing" if it already broke). This has been fixed: the
strategy now requires the name to be **locked at limit-up on the
signal date itself** (board height including today in [1, 2]). The
original (reversal) mechanic was moved to its own strategy,
`broken_board_reversal_v1`, which is selection-disjoint from this one
by construction on any given day.

## Deliberate scope limits

- **Continuation only.** Broken-board reversal is now a separate,
  independently-registered strategy (`broken_board_reversal_v1`), not
  a parameter of this one -- the two mechanisms bet in opposite
  directions and should be evaluated separately.
- **Board height capped at 2.** This project's own LHB research
  (`RESEARCH_EVIDENCE_MEMO_20260718.md`) found tradeability degrades
  sharply at higher board heights (tradeability=C tier: ~41.6% average
  fill rate, worse gaps). This strategy does not bet on extended
  streaks without further evidence.

## What is NOT claimed

- No claim of positive expected return -- this admission run is the
  actual first test, not a confirmation of an existing result.
- Fill quality after a limit-up close is unverified without auction or
  minute-bar data; the T+1 VWAP entry model is applied uniformly with
  the rest of this project but its realism for this specific event
  type has the same caveat already attached to the existing LHB family.

## Falsification conditions (from the strategy card)

Unified-cost net return non-positive, or a D1-vs-D3 pattern mirroring
the existing LHB finding (D1 less negative than D3, but both non-positive).
