# Evidence summary: regime_timing_sleeve_v1

## What this is
A momentum/low-vol base selection gated by the bull-bear indicator (realized-vol /
turnover ratio + MA20/MA60 crossover): cash on bear days, base selection on bull
days. Batch3 Group C. Same base+gate pattern as cascade_sleeve.py.

## Why it matters vs cascade_regime_v1
cascade_regime_v1 fails closed -- its gate needs a frozen LR model this project
does not have. This sleeve's gate (bull-bear) is fully computable from data, so it
**actually runs**. It is the runnable member of the regime-timing family.

## Evidence
webcli reports the bull-bear ratio ~-0.55 correlated with the market and
"uncorrelated with all existing alpha sources", but it was NOT OOS-tested there
(marked 未测). Exploratory -- the admission run is the first evidence for the gate.

## Proxy
The doc's bull-bear uses index-level free-float turnover; this project has none, so
it aggregates a universe-mean `turnover_rate_f_pct` as the turnover proxy. The base
selection is intentionally untuned -- its only role is to give the gate an object.

## Falsification (from the card)
Gated selection shows no improvement over ungated (gate adds nothing), or net
return non-positive.
