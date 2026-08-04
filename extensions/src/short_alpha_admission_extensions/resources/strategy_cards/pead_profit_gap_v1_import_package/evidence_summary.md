# Evidence summary: pead_profit_gap_v1

## What this is

A source-level port of jk2bt's `73 实现净利润跳空策略` (金融界懒羊羊):
post-earnings-announcement drift via a literal price gap following
strong net-profit YoY growth, restricted to the industries with the
most qualifying names that day.

## Why it was selected

E-01 in the terminal strategy audit -- the event-calendar (E) cluster
was previously entirely empty in this registry. This project's own
audit specifically identified E-cluster strategies as the segment most
likely to be genuinely low-correlation with the market-sentiment-driven
D/R-cluster strategies that dominate the current roster, making this
the highest-priority correlation check in this whole batch once real
data is available.

## What is NOT claimed

- This project previously assumed E-01 was blocked on a true
  announcement-timestamp PIT pipeline. Source review found it only
  needs the existing `fina_indicator` contract, so it is migrated now
  -- but `pub_date` is still only a policy assumption for true
  disclosure timing, the same standing caveat already applied to the
  LHB event family (`pit_status: assumption_pending_source_timestamp`).
- The YoY threshold is unit-adapted (JQ decimal 0.2 -> this project's
  percentage-point field, > 20), not re-searched.
- No prior backtest evidence exists anywhere for this exact
  construction.

## Falsification conditions (from the strategy card)

Unified-cost lockbox net return non-positive, or a same-day-loss
correlation with the D/R-cluster strategies high enough to undercut the
low-correlation premise this strategy was selected for.
