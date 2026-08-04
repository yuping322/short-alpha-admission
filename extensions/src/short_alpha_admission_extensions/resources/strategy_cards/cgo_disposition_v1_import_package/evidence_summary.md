# Evidence summary: cgo_disposition_v1 / cgo_disposition_v1_d10

## What this is

A digested port of the jk2bt `TC_CGO` strategy (capital-gain-overhang /
disposition-effect reversal), reaching this project through
`analysis_v2/docs/jk2bt_factors_design.md` and
`analysis_v2/factors/capital_gain_overhang.py` rather than a direct read
of the jk2bt source (the jk2bt repository, `mycomgroup/stock-website-crawler`,
was not directly consulted for this factor's implementation -- see
`AMMUNITION_SOURCING_PLAN_20260720.md` §1 on jk2bt access).

## Why it was selected (Tier 1, #2 in the ammunition plan)

Of the eight independent alpha sources identified in
`AMMUNITION_SOURCING_PLAN_20260720.md`, this is the representative of
source #3 (behavioral/disposition-effect reversal). It was prioritized
in Wave 1 because:

- it needs only `stock_daily` + `daily_basic.turnover_rate_f_pct`, both
  already available in this project's data contract (no new data
  pipeline required);
- the source digest reports a counter-trend feature in 2026H1
  (+39.7%), which is exactly the risk-contraction-regime weakness
  shared by the current four-strategy roster (see
  `RESEARCH_EVIDENCE_MEMO_20260718.md`).

## What is NOT claimed

- The reference metrics in `reference_metrics.json` are **not** this
  project's numbers. They come from a Top-30/20-day/0.8bp-cost
  backtest run outside this project. This project's admission run
  (T+1 VWAP, 15bp, D5 and D10 variants) is the first independent test.
- The 2026H1 counter-trend feature is the entire reason this candidate
  was selected. If it does not survive the unified execution model,
  the correct outcome is to downgrade the card to SHADOW, not to keep
  searching for a cost assumption that preserves the number.
- Trial census completeness is `partial`: it documents the upstream
  jk2bt 7-factor comparison, not an in-project search. DSR/PBO/FDR must
  not be computed as if this project searched 7 variants itself.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or the 2026H1
counter-trend feature disappearing under T+1 VWAP + 15bp execution.
