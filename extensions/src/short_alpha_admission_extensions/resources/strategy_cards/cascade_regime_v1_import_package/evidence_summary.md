# Evidence summary: cascade_regime_v1

## What this is

Phase B of the Cascade research channel: an independent, tradeable
strategy that gates a simple momentum/low-vol base selection with
analysis_v2's Cascade regime-transition predictor (P(TD) > 0.75 ->
full cash). Phase A (`cascade_features.py` + `cascade_model.py`) only
formerly produced an OBSERVE_ONLY research signal in the retired regime tool
-- this is the first place Cascade's output can actually become a
position.

## Why this is a NEW strategy, not an optimization

Per the user's own framing when this batch was scoped: Cascade Phase B
elevates a research signal into an independently tradeable sleeve with
its own `strategy_id`, its own card, and its own PnL -- it does not
refine any existing strategy's alpha source. This distinguishes it from
`micro_cap_core_v2` (an optimization of `micro_cap_core_v1`'s existing
alpha source) and groups it with `broken_board_reversal_v1` (also a new
strategy) in that sense.

## Why this strategy cannot currently run -- and why that is correct

`build_cascade_sleeve()` calls
`load_cascade_model(cascade_config, require_frozen=True)`. The only
artifact shipped with this project,
`config/regime/cascade_lr_v1.json`, is an explicit
`PLACEHOLDER_NOT_FOR_ADMISSION_USE` (all-zero coefficients). Calling
this strategy's builder -- including through the exact registry-wired
path a real admission run would use -- raises `CascadeModelError`.
`tests/test_cascade_sleeve.py::TestRegistryIntegration::test_registry_builder_fails_closed_with_default_registry_wiring`
exercises precisely that path.

This is why `forward_paper_batch2_v1.yaml` lists this strategy with
`run_state: ARCHIVED`, not `SHADOW` -- `ARCHIVED` strategies are
excluded from `is_runnable` (see `config.py`), so a batch2 admission
run for the other 13 strategies is not blocked by this one's
guaranteed exception.

## What is NOT claimed

- No claim that the simplified momentum/low-vol base selection has any
  edge on its own -- it exists only to give the override mechanism
  something to act on.
- No claim that this project's substituted CSI1000 domain, or its
  from-scratch feature/scoring implementation, would reproduce
  analysis_v2's reported AUC 0.82 / OOS Sharpe 2.66 even with real
  coefficients -- that can only be checked once a real artifact exists.

## Falsification conditions (from the strategy card)

Once a real artifact is supplied: unified-cost net return non-positive,
or the predictor's AUC deviating from analysis_v2's reported 0.82 in a
way that cannot be attributed to a documented substitution (domain,
feature construction, or data window).
