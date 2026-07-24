# Evidence summary: industry_composite_rotation_v1

## What this is
Port of analysis_v2's H_eps_reversal -- the recommended strategy from its
industry-rotation research. Two layers: industry composite_3f (reversal +
anti-crowding + prosperity) picks the weakest industries; within them a
0.5*EPS-growth + 0.5*reversal stock score picks names. Batch3 Group A flagship.

## Evidence quality (highest of batch3)
2020-2026 (6.5y): +15.64% annual / Sharpe 0.691 / MDD -29.68% vs equal-weight
+4.13%/0.289/-45%. IS Sharpe 0.495 -> OOS Sharpe 1.539 (OOS beats IS, non-overfit).
An ablation (`J_no_industry_reversal` -> -6.92%) proves the industry-reversal
layer is the core alpha, not a decoration.

## Two substitutions
1. SW L2 not L1 -- "bottom-3 industries" becomes bottom-20% of the ~91 L2 buckets.
2. Per-stock EPS growth proxied by `netprofit_yoy` (fina_indicator has no raw EPS).

## What is NOT claimed
The source numbers were SW L1 full-A with a 0.20%/side cost model; this project
runs SW L2 CSI1000 with its own cost model and the EPS proxy. Reference numbers
are directional context, not an expectation for the admission run.

## Falsification (from the card)
Unified-cost net return non-positive; or removing the industry layer does NOT
hurt (industry layer adds nothing); or OOS materially weaker than the source.
