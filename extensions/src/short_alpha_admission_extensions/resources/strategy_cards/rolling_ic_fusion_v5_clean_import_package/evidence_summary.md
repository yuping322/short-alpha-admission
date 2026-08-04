# Rolling IC Fusion v5-clean — Evidence Summary

## Source Project
**QSearch** (qsearch.git) — `rolling_ic_fusion_v5_clean/`
- Strategy builder: `rolling_ic_fusion_v5_clean/run.py`
- Factor engine: `rolling_ic_fusion_v5_clean/factor_engine.py`
- IC engine: `rolling_ic_fusion_v5_clean/ic_engine.py`
- Config: `rolling_ic_fusion_v5_clean/config.py`
- Design doc: `rolling_ic_fusion_v5_clean/docs/V5_DESIGN.md`
- Backtest results: `rolling_ic_fusion_v5_clean/results/metrics.json`

## Strategy Logic
```
Three factors (v5-v8best route):
  F1_amount = -amount_ma5                          (liquidity premium, IC=-0.0455)
  F2_mom20  = -cumret_20                           (20-day reversal, IC=-0.0184)
  F3_lowvol20 = -ts_std(ret, 20)                   (20-day low volatility, IC=+0.0402)

Per-factor processing:
  1. Cross-sectional z-score by trade_date
  2. Industry demean (Shenwan level-2, ~34 industries)
  3. Missing industry -> fallback to raw z-score

Fusion: Rolling IC-weighted with 30-day EWM, halflife=7, min_periods=20
  - Rank IC per factor per day (Spearman correlation vs fwd_ret)
  - IC -> weights: max(IC, 0), normalize, clip [0.05, 0.70]
  - Composite score = sum(weight_j * rank_pct(factor_j))

Selection: Top 50 per day from CSI1000, equal weight
Hold: 5 trading days

Volatility risk control (CSI500 benchmark):
  - <50th pctile: 1.0 (normal)
  - >=80th pctile: 0.75
  - >=90th pctile: 0.50
  - >=95th pctile: 0.25
  Recovery: <50th pctile -> return to 1.0

Price limit filter: remove stocks with |pct_change| >= 9.5%
```

## Research Versions (6 explored, v1-v5/v5-v8best)

| Version | Variant | IS Sharpe | Note |
|:--------|:--------|:---------:|:-----|
| v1 | Single F7 | ~0.55 | Abandoned: F7 IC=0 |
| v2 | F7+F15 | ~0.65 | F15 t=-2.349 |
| v3 | F7+F15+F3 | ~0.76 | v4-best triple |
| v4-best | Triple + risk | ~0.76 | F7 IC=0 discovered |
| v5-clean | F3+IndNeutral | 1.091 | Best single-factor result |
| v5-v8best | F1+F2+F3+IC fusion | ~1.0 | **This import** |

## Key Findings from Diagnostic (V5_DESIGN.md)
- **F7 IC=0**: Not statistically significant (t=-0.005). Excluded from v5.
- **F15 IC negative**: t=-2.349 significant negative. Excluded from v5.
- **F3 significant**: t=4.279, mean_IC=+0.01794. Only clean signal.
- **Benchmark dependence**: Raw strategy vs CSI500 r=0.786, beta=0.671 (79% market beta from v4).
- **Latest 60d IC**: F3 IC turning negative (-0.142 as of 2026-06). Lowvol factor may be decaying.
- **Industry neutralization**: Critical for isolating true alpha from bank/utility industry beta.

## Cross-Branch Context
- From config.py NOTES_REDUNDANCY: "v5-v8best 路线: 基于全repo唯一验证有alpha的v8_best因子集"
- F1 amount IC=-0.0455: low-amount liquidity premium (reversal-like behavior)
- F2 mom20 IC=-0.0184: short-term reversal effect
- F3 lowvol IC=+0.0402: low-volatility anomaly
- Final three-factor set: F1+F2+F3, no moneyflow dependency, no F7/F15 contamination
