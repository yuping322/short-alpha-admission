# Evidence summary: c7_regime_adaptive_v1

## What this is

A port of analysis_v2's C7/RAMA (Regime-Adaptive Multi-Family Alpha)
production strategy: five factor families dynamically weighted by
70%-trailing-IC + 30%-regime-prior, where the regime is a
self-contained volatility/trend classification (HIGH_VOL / BEAR /
QUIET_UP / QUIET_NORMAL).

## Four documented substitutions (see module docstring for full detail)

This project's data contract does not have CSI800, cross-asset QVIX
data, or a sentiment factor. Rather than skip C7 entirely or fake the
missing inputs with proxies pretending to be the original, this port:

1. Uses **CSI1000** (this project's only benchmark) instead of CSI800.
2. Substitutes **20-day price momentum** for the original's
   cross-asset QVIX-correlated momentum factor.
3. Substitutes **5-day price reversal** for the original's
   Baker-Wurgler-style sentiment factor.
4. Uses a **literal close-amount correlation** for the "low-vol/
   stability" family name, not a verified reproduction of the
   original's exact `corr_c10_amt20` formula (which was not available
   for direct inspection).

The quality (ROE + net-profit growth + OCF/profit, via this project's
existing `quality_factors.merge_quality_into_panel`) and value (-PB)
families are close matches to the original.

## Why this is explicitly a small-weight-sleeve candidate, not core

analysis_v2 reports C7 standalone at +78.4% annual / Sharpe 1.698 /
**MDD -80.1%**, and the fused F2 (P6+C7+P7) at +72.3% / 1.856 / -63.5%.
This project imports only the standalone C7 factor family, without the
P6/P7 fusion layer that does the real work of taming that drawdown --
so if anything, this import should be expected to have a *worse*
drawdown profile than even the -80.1% reference, not a better one. The
strategy card sets `max_portfolio_weight: 0.05` for exactly this
reason.

## What is NOT claimed

- No claim that this project's substituted factors reproduce the
  original's IC or return characteristics.
- No trial census exists for this project's specific substitution
  choices (they were made once, not searched).
- The self-contained regime classifier in this module is scoped only
  to this strategy's own factor weighting; it does not feed, and is
  not validated against, this project's canonical `regime.py` state
  machine used for cross-strategy activation.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or MDD exceeding the
card's risk budget in a way the activation gate cannot absorb.
