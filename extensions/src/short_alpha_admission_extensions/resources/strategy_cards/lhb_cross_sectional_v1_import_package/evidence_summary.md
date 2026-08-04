# Evidence summary: lhb_cross_sectional_v1

## What this is

A new, first-of-its-kind rolling cross-sectional LHB net-buy score,
distinct from this registry's existing event-following `lhb_*` family
(already `PAUSE_CANDIDATE` at -58.9% unified annual per
`RESEARCH_EVIDENCE_MEMO_20260718.md`). It is loosely inspired by
analysis_v2's noted "P3: DT Alpha cross-section (IC=0.13, IR=10.5)"
finding, but is **not** a reproduction of that exact signal -- the
original construction was not available for direct inspection.

## Why this is a genuinely different mechanism, not a re-run of the failed family

| | Existing `lhb_overlay` family | `lhb_cross_sectional_v1` |
|---|---|---|
| Trigger | Single-day board appearance | Rolling 10-day accumulated net-buy |
| Universe | All board appearances that day | Cross-sectional rank within the sparse "recently active" subset |
| Semantics | Event entry (buy because it just happened) | Smart-money accumulation score (buy because the trend of buying is strong) |

If this strategy's PnL turns out to correlate highly with
`lhb_overlay`'s, the honest conclusion is that both draw on the same
underlying (negative) vendor-data alpha, not that this is independent
evidence -- the strategy card's falsification condition says this
explicitly.

## What is NOT claimed

- No independent backtest exists prior to this project's admission
  run -- analysis_v2's P3 number is a directional concept reference,
  not a validated reference metric for this exact construction.
- The same `lhb_detail_summary` PIT timestamp uncertainty
  (`pit_quality: WARN`) that applies to every other LHB-derived
  strategy in this registry applies here without modification.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or high PnL correlation
with the existing `lhb_overlay` family.
