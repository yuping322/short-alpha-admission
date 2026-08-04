# Evidence summary: s5_top2pct_v1

## What this is

qsearch's own "S5_低波动率动量" 5-factor composite (moneyflow strength +
52-week-high + 10d/5d momentum + 20d low-vol), run at the "Top-2% +
linear weighting" configuration that qsearch's own cross-branch
iteration (v5 -> v6 -> v7) identified as the best risk-adjusted point.

## Why selected (Tier 2 #4 in the ammunition plan)

This is the lowest-friction Tier-2 candidate: the data (moneyflow +
daily OHLCV) is already fully available, and the source has already
done its own internal parameter search so no new search is needed
inside this project -- only a re-verification under this project's
unified execution model.

## Domain mismatch (must be checked before trusting reference numbers)

The qsearch source ran this on **CSI500**; this builder defaults to
**CSI1000** for consistency with the rest of this registry. This is a
fifth domain substitution alongside the four already documented for
`c7_regime_adaptive_v1`. The reference Sharpe (0.86) and returns are
not directly comparable until re-verified on CSI1000.

## What is NOT claimed

- Top-2% is an extreme concentration relative to this project's other
  Window strategies (typically Top 30-75); capacity at the CNY
  10,000,000 paper capital base is unverified.
- The qsearch source's own OOS-2026 Sharpe (0.269) is disclosed, not
  hidden -- this is explicitly weaker than the IS/OOS-2025 numbers and
  the card's falsification condition treats further deterioration as
  a rejection signal, not noise.
- A related variant (Top-3%+7%-stop-loss, reported at 47% annual) is
  **excluded** from this import because qsearch's own source
  documents a confirmed look-ahead bias in that variant's stop-loss
  implementation.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or OOS-2026-style
weakness worsening into a negative return on this project's data.
