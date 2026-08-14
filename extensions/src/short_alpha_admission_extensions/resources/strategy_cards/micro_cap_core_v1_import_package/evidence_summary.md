# Evidence summary: micro_cap_core_v1

## What this is

A large-capacity, single-factor (ascending market-cap) representative
of the ~60 JQ-community micro-cap strategy variants found in
`mycomgroup/stock-website-crawler/jk2bt-main/strategies/`. This is
**deliberately not** a migration of any individual JQ file.

## Why one representative instead of many variants

`AMMUNITION_SOURCING_PLAN_20260720.md` and the follow-up factor-level
review concluded that the ~60 micro-cap files collapse to one
independent alpha source (#1 of 8): market-cap size. The variants
differ mainly in risk-control overlays -- calendar cash months, joint
stop-loss, fundamental (national-nine-articles) screens -- not in the
underlying factor. Migrating all 60 would not add independent evidence;
this project imports the factor once and registers the overlays as
separate research candidates (`config/regime/micro_cap_overlay_candidates.yaml`)
for the activation gate to evaluate on its own governance track.

## Deviations from the JQ originals (all intentional, all documented)

| JQ original convention | This card | Reason |
|---|---|---|
| All-A universe | CSI1000 | `LocalTushareProvider.universe()` only implements csi1000 today -- a data-engineering gap, tracked as a defect, not silently worked around with a different universe source. |
| 4-10 name concentration | Top 75 | The paper book's CNY 10,000,000 capital base cannot absorb 4-10-name concentration at meaningful size; capacity was prioritized per docs/archive/onboarding/STRATEGY_ONBOARDING_PLAN_20260720.md Phase 3. |
| National-nine-articles fundamental screen | Not implemented (v1) | Requires a financial-data pipeline this project does not yet automate. No proxy data was substituted to fake this filter. |
| Cash months / joint stop-loss overlays | Not in strategy body | Kept out so the strategy's own PnL stays attributable; registered separately for the gate. |
| True listing-date filter | Trading-day-count-in-window proxy | No `list_date` field is available in the current data contract; documented as an approximation, not a true filter. |

## What is NOT claimed

- The 60-135% annual returns reported by JQ community authors are
  unaudited, single-backtest, high-concentration numbers. This card
  makes no claim that the Top-75/CSI1000 version will approach them.
- Trial census is `missing` in the formal sense (no line-by-line
  backtest reproduction of the ~60 variants); DSR/PBO/FDR must not be
  computed for this strategy.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or a 2017-style /
2024-01-style micro-cap tail-risk episode producing drawdown beyond the
card's declared risk budget that the activation gate cannot absorb.
