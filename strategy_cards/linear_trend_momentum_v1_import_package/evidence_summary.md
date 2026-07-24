# Evidence summary: linear_trend_momentum_v1

## What this is

A source-level port of jk2bt's `15 苦咖啡上涨趋势策略修改版`: a rolling
120-day OLS trend-quality ranking (slope/intercept ratio and R²
thresholds), weekly rebalance, concentrated Top-2 selection.

## Why it was selected

T-02 in the terminal strategy audit. Registered alongside T-01
(`ma_consolidation_breakout_v1`) as the second, deliberately different
trend/breakout mechanism -- continuous regression-based trend quality
versus a discrete breakout event -- so a correlation check between the
two (and against `e5c`) can distinguish "trend cluster has no alpha
here" from "this one trend formula has no alpha here".

## What is NOT claimed

- The source title's "267%年化 13%回撤" is a self-reported headline with
  no verifiable methodology and is explicitly flagged
  `self_reported_not_independently_verified` in
  `reference_metrics.json` -- not treated as expected performance.
- The source's path-dependent exit is not modeled.
- CSI1000 domain substituted for the source's HS300 constituents.
- The rolling OLS implementation may be slow at full-universe scale
  (see `known_issues` in `import_manifest.json`) -- this is a
  performance concern, not a correctness concern for the formula
  itself.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or high PnL correlation
with `e5c` / `ma_consolidation_breakout_v1`.
