# Evidence summary: pv_short_cycle_v1

## What this is

An equal-weight fusion of four independently-surfaced daily
price-volume factors: three from QuantGPT's published out-of-sample
walk-forward validation table, one (TeamCoin) from the jk2bt digest in
analysis_v2. This is **not** a migration of a single external strategy
-- it is an assembly performed inside this project, per
`AMMUNITION_SOURCING_PLAN_20260720.md` source #4 (short-cycle
price-volume cross-section).

## Why assembled this way

The ammunition plan noted that `rolling_ic_fusion_v5_clean`,
`f7_f15_resonance`, and the QuantGPT factors all sit on the same
"short-cycle price-volume" alpha source and should not be double-counted
as independent sleeves. `pv_short_cycle_v1` is the single representative
for the QuantGPT+jk2bt corner of that source; `rolling_ic_fusion_v5_clean`
remains the representative already in the registry. The Phase 2 plan
requires checking their PnL correlation once both have an admission run
under `forward_paper_batch2_v1.yaml` -- if correlation exceeds 0.7, one
must be retired, not both kept as if independent.

## What is NOT claimed

- No fused-strategy backtest exists prior to this project's admission
  run; the reference metrics are single-factor OOS numbers from two
  separate pipelines.
- QuantGPT's mining search space is large and undocumented from this
  project's side; trial census is marked `incomplete`, and DSR/PBO/FDR
  must be reported as degraded, not computed as if the full search
  history were known.
- The industry-demean step reuses `rolling_ic_fusion.py`'s
  `_industry_neutralize` helper verbatim; no new neutralization logic
  was written for this strategy.

## Falsification conditions (from the strategy card)

PnL correlation with `rolling_ic_fusion_v5_clean` above 0.7 (same-source
double-count), or unified-cost lockbox net return non-positive.
