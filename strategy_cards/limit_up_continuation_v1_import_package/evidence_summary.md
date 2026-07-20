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

## Deliberate scope limits

- **Continuation only.** Broken-board reversal (buying after a board
  breaks) is a distinct, harder-to-verify signal that would need a way
  to distinguish "failed continuation" from "healthy profit-taking" --
  out of scope for v1.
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
