# Evidence summary: sue_pead_v1

## What this is
A post-earnings-announcement-drift (PEAD) sleeve via a SUE proxy. Genuinely
orthogonal to every batch1/2 sleeve (all price-volume/size/event). Batch3 Group B.

## The proxy and why
True SUE = (EPS - E[EPS])/sigma needs a quarterly EPS-level history to form the
seasonal-random-walk expectation and the surprise sigma. This project's
`fina_indicator` exposes only `netprofit_yoy` (net-profit YoY growth). So this
strategy uses `netprofit_yoy` cross-sectional z-score as the surprise proxy. The
card and defect_tags label it a proxy; a true SUE build waits on quarterly EPS data.

## Evidence
No in-project or source strategy-level backtest for this exact construction. PEAD
is a well-established academic anomaly; analysis_v2's pure-price-volume report
attributes its composite's real alpha to "champion factors + SUE" and recommends
folding SUE into the fundamental bucket. Exploratory -- admission run is first evidence.

## Fail-closed
A stock with no PIT fundamental data gets a NaN score and is excluded, not passed
through (same discipline as micro_cap_core_v2).

## Falsification (from the card)
Unified-cost net return non-positive, or no incremental value beyond existing
quality/fundamental exposure. A proxy failure does not falsify true SUE.
