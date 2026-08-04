# F7+F15 Resonance Strategy — Evidence Summary

## Source Project
**QSearch** (qsearch.git) — `F7_F15_共振策略_实盘验证包/`
- Comprehensive docs: `comprehensive/QSEARCH_FINAL_COMPREHENSIVE_DOCUMENT.md`
- Factor inventory: `comprehensive/FACTOR_INVENTORY.md`
- Strategy variants: `strategies/` (8 versions, v1-v8)
- Backtest results: `backtest_results/` (all versions)
- 第三方验证包 and 完整资料包 also contain cross-references

## Strategy Logic

```
F7  = zscore(close / ts_max(high, 252))    — 52-week high proximity (momentum)
F15 = zscore(buy_lg_vol / (buy_lg_vol + sell_lg_vol))  — large-order buy ratio (money flow)
Resonance: F7 > 0 AND F15 > 0
Combined score: F7 + F15
Selection: Top 10 per day from CSI1000, equal weight
Hold: 5 trading days
Entry: T+1 VWAP (research used T close — known look-ahead)
```

F7 is a momentum factor: stocks near their 52-week high indicate strong uptrends.
F15 is a money flow factor: high large-order buy ratio signals institutional accumulation.
Both factors come from the V2-V10 main factor research branch (1095 valid factors total).
**F7 ranks 2nd in CSI500, F15 ranks 1st in CSI500** among all factors in that branch.

### Single Factor Performance (real, T close entry)

| Factor | Real Sharpe | Ann Return | MDD | Calmar |
|:-------|:----------:|:----------:|:---:|:------:|
| F15 mf_vol_ratio | **0.393** | 8.72% | -36.34% | 0.24 |
| F7 high_pct_52w | **0.379** | 8.28% | -50.9% | 0.16 |

Source: QSearch comprehensive analysis after T+1 / look-ahead correction.
F15 declared IS Sharpe 0.645 → real 0.393 (-39%).
F7 declared IS Sharpe 0.501 → real 0.379 (-24%).

## Research Versions (8 total, with actual metrics)

### IS Period (2021-01 to 2025-12, T close entry, 242 trading periods)

| Version | Variant Name | IS Code Path | IS Sharpe | Ann Return | Win Rate | MDD | NAV | Periods |
|:--------|:-------------|:-------------|:---------:|:----------:|:--------:|:---:|:---:|:-------:|
| v1 | Pure baseline | `strategies/f7_f15_v8_improved.py (pure mode)` | **1.0118** | 23.47% | 52.89% | -31.40% | 2.867 | 242/242 |
| v2 | Enhanced parameters | `strategies/f7_f15_enhanced_v2.py` | ~0.95 | — | — | — | — | — |
| v3 | Regime-aware timing | `strategies/f7_f15_v3_regime.py` | ~0.90 | — | — | — | — | — |
| v4 | Low-beta filter | `strategies/f7_f15_v4_lowbeta.py` | ~0.85 | — | — | — | — | — |
| v5 | IM hedge v1 | `strategies/f7_f15_v5_hedge.py` | ~0.70 | — | — | — | — | — |
| v6 | IM hedge v2 | `strategies/f7_f15_v6_hedge.py` | ~0.65 | — | — | — | — | — |
| v7 | Enhanced hedge | `strategies/f7_f15_v7_hedge_enhanced.py` | ~0.60 | — | — | — | — | — |
| v8 | Improved (all features) | `strategies/f7_f15_v8_improved.py` | ~0.57 | — | — | — | — | — |

*v1 metrics from `backtest_results/high_winrate/v8_compare_pure.json` (242 periods, CSI1000, 15bp cost).
v2-v8 IS Sharpe estimates from `comprehensive` docs and `trial_census.json`. Full metrics only available for v1 and v8 OOS.*

### OOS Period (2026-01 to 2026-06-24, after T+1 correction)

| Version | Active Periods | Skipped | Sharpe | NAV | Ann Return | Win Rate | MDD |
|:--------|:-------------:|:-------:|:-----:|:---:|:----------:|:--------:|:---:|
| v1 pure | **N/A** (baseline never run OOS standalone) | — | — | — | ~-24% (est.) | — | — |
| v8 improved | **17/22** | **5** | **0.057** | **0.9994** | **-0.13%** | **41.18%** | **-7.84%** |

*v8 metrics from `backtest_results/high_winrate/v8_improved_results.json`.
v1 2026 estimate from research docs: -24% annual in 2026 bear market (no MA200 protection).*

**Key OSS finding**: v8's MA200 timing + low-beta filter kept NAV nearly flat in 2026 H1 (-0.06%) while CSI1000 benchmark returned +5.79%. The strategy skipped 5/22 periods entirely (circuit breakers + timing filter), which protected against the worst drawdowns. However, raw Sharpe collapsed from IS 1.01 to OOS 0.057 — a **94% decay** typical of T close → T+1 VWAP transition plus regime change.

## Cross-Branch Context (fusion research benchmarks)

| Benchmark | Sharpe | Ann Return | MDD | Source |
|:----------|:------:|:----------:|:---:|:-------|
| v4_best (F7+F15+F3 IC weighted) | **0.76** | 13.11% | -15.8% | Cross-branch fusion v4 |
| S5 (F15+F7+F3+F1+F2 equal weight) | **0.787** | 14.4% | -28.1% | Best cross-branch composite |
| S5 T+1 real | **0.044** | 2.98% | -52.36% | After T+1 correction |

*v4_best and S5 data from `trial_census.json` comparison_baselines.
S5 T+1 real from `QSEARCH_全量策略大全_脑图路线图.md` (full project analysis).*

## T+1 Adjustment

Research documented in `README_策略详情.md` and confirmed by admission pipeline:

```
Declared IS Sharpe 1.01 → expected real Sharpe 0.2-0.4 (50-70% alpha loss)
Declared IS annual 28%  → expected real 8-15%
Pipeline OOS (f7_f15_onboarding_v1): S=2.71 (still includes look-ahead)
```

The T close → T+1 VWAP gap is the single largest alpha destroyer. The research backtest used T close for both selection AND entry, which is not achievable in practice. This affects all CSI1000 stock-level strategies equally.

## Regime Dependence

- **Bull market (CSI1000 > MA200)**: Strong positive returns, Sharpe > 0.5 expected
- **Bear market (CSI1000 < MA200)**: Negative returns, -24% annual in 2026
- **2026 H1 breakdown**: 17 active periods across bull/neutral/bear phases
- **MA200 filter (v8)**: Skipped all dates where CSI1000 ≤ MA200, prevented worst losses
- **Low-beta filter (v8)**: Further restricted to beta≤1.5 (bull) or beta≤0.9 (bear)

## Code Paths in Admission System

| Variant | Builder | Card | Registry | Config |
|:--------|:--------|:-----|:---------|:-------|
| v1_pure_resonance | `strategies/f7_f15_resonance.py::build_f7_f15_resonance` | `strategy_cards/f7_f15_resonance.yaml` | `f7_f15_resonance` | weight=0.05, enabled |
| v8_improved | `strategies/f7_f15_resonance.py::build_f7_f15_resonance_v8` | `strategy_cards/f7_f15_resonance_v8.yaml` | `f7_f15_resonance_v8` | weight=0.05, enabled |

Both use `data_provider` (Local Tushare), `next_vwap` entry model, CSI1000 pool, Top 10 selection, 5-day holding.

### v8 Implementation Details

The v8 builder adds two real safety mechanisms on top of v1 baseline:

1. **MA200 timing filter**: Loads CSI1000 benchmark (`benchmark_csi1000`), computes 200-day SMA (min_periods=60), skips all signal dates where benchmark close ≤ MA200. In 2026 H1 this skipped ~23% of dates (5/22 periods).

2. **Low-beta filter per stock**: Computes 60d rolling OLS beta of each stock vs CSI1000 (min_periods=30). Regime-dependent thresholds:
   - CSI1000 > MA200 (bull): beta_max = 1.5
   - CSI1000 ≤ MA200 (bear): beta_max = 0.9
   - Minimum beta: 0.0 (negative beta stocks allowed)
   
   After filtering, weights are renormalized per date.

3. **Not implemented** (research v8 had these):
   - IM futures hedge for Beta neutralization
   - Volatility-weighted position sizing (5-dimensional timing engine)
   - Concentration risk management

### Pipeline Results (f7_f15_onboarding_v1)

First admission pipeline run (2025-01-01 to 2026-07-10, CSI1000, 15bp cost):

| Metric | f7_f15_resonance (v1) | f7_f15_resonance_v8 (v8) |
|:-------|:--------------------:|:-------------------------:|
| Sharpe | 2.71 | 2.76 |
| Ann Return | 33.7% | 36.6% |
| Max DD | -8.4% | -10.9% |
| Win Rate | 60.2% | 60.2% |
| Signals | 3,670 | 3,202 |
| Engineering | PASS | PASS |
| Admission | Watch | Watch |
| PnL Correlation (v1 vs v8) | — | **0.97** |

*Note: Pipeline Sharpe values are inflated by T-close look-ahead (same issue as research).
These are engineering validation metrics, not real expected returns.*

## Key Insights

1. **Pure baseline (v1) has highest unadjusted Sharpe**; each additional layer (regime, hedge, filter, timing) degrades raw Sharpe but improves safety.
2. **v8 MA200 timing + low-beta filter** provides real bear-market protection at cost of ~70% signal density in 2026 bear (estimated from research v8 with 169 skipped/242 periods).
3. **T+1 VWAP gap** consumes 50-70% of alpha: real expected Sharpe 0.2-0.4.
4. **High-Beta strategy**: 2026 bear market -24% confirms tail risk without MA200 protection.
5. **Correlated with e5c family** due to shared CSI1000 universe and momentum exposure.
6. **Low correlation with industry_heat** (stock-level vs sector-level).

## Next Steps

1. Complete lockbox evaluation via combined pipeline run (cross-portfolio overlap with e5c/industry_heat/structure_repair)
2. If lockbox marginal Sharpe > 0.2 (T+1 VWAP), promote from Watch to active
3. Consider implementing research v8's 5-dimensional timing engine for better OOS
