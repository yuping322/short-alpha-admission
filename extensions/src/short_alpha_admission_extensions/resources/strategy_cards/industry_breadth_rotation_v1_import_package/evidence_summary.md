# Evidence summary: industry_breadth_rotation_v1

## What this is
Rotate into SW L2 industries with the highest internal breadth (% of member stocks
above their own MA20); buy stocks in those industries. Batch3 Group D. From
webcli's audit (#92, "unique industry-rotation alpha source").

## Relationship to industry_reversal_v1
Economically opposite: industry_reversal buys beaten-down industries; this buys
industries with broadening participation. Running both isolates whether the
industry dimension carries alpha in either direction. Their correlation should be
measured.

## Evidence
webcli lists it as a unique rotation alpha source but never OOS-tested it (未测).
Exploratory -- the admission run is the first evidence.

## Substitution
SW L2 aggregation (no L1 in the data contract).

## Falsification (from the card)
Unified-cost net return non-positive, or both this and industry_reversal_v1 lose
(industry dimension carries no alpha in either direction).
