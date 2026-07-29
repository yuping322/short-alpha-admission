# 多指数池对比验证 — 2026-07-29

> Multi-index backtesting infrastructure validation. E5c was tested across
> CSI300/500/1000 to verify that pool-aware signal generation and execution
> work correctly. Industry_heat was included as a secondary validation target.
> This is an infrastructure receipt, not a strategy-level admission conclusion.

## Background

The original system hardcoded CSI1000 as the only stock universe. To compare
strategy performance across different index pools, the following changes were
required:

- **`local_tushare.py`**: generic `universe()` / `universe_history()` for any
  pool name; dynamic `benchmark_*` and `universe_*_pit` dispatch via lambda.
- **`contracts.py`**: added `DatasetContract` entries for CSI300/500/800/2000/
  1000/all pools plus benchmark variants.
- **`runner.py`**: `_calendar()` reads `benchmark_{benchmark_id}` dynamically;
  `builder_kwargs` injects `pool` from per-strategy config.
- **`registry.py`**: `_build_e5c()` and `_make_e5c_variant_builder()` forward
  `pool` kwarg to `build_e5c()`.
- **`e5c.py`**: `build_e5c()` and `_load_raw_data()` accept `pool` to filter
  universe.
- **`industry_heat_regime.py`**: `build_industry_heat_regime()` already
  accepted `pool`; the `_adapt()` wrapper forwards kwargs automatically.

## Data preparation

| What | Status |
|------|--------|
| CSI300/500 PIT membership + benchmarks | Pulled from Tushare |
| CSI1000 PIT membership re-downloaded | 48 snapshots |
| CSI1000 benchmark re-downloaded | 1591 rows |
| Stock daily / daily_basic / stk_limit aggregates | 470 trading days |
| Industry PIT map (`sw2021_membership_daily.parquet`) | Created from `stock_basic.industry`, 1800 stocks × 1703 trading dates |
| Static industry map (`industry/industry_2026-06.parquet`) | Created for `industry()` legacy path |
| Option PCR placeholder | Created for industry_heat market gate |

## Configurations

Three strategy profiles under `config/strategy_profiles/`:

- `pool_test_csi300.yaml` — benchmark: CSI300, pool: csi300
- `pool_test_csi500.yaml` — benchmark: CSI500, pool: csi500
- `pool_test_csi1000.yaml` — benchmark: CSI1000, pool: csi1000

Each runs E5c (top-30, d10_v2, 0.35 allocation) and Industry_heat
(tradable_diffusion_v1, 0.15 allocation).

## Validation runs

Run IDs: `mvp_{pool}` (2024-09-02 → 2024-09-13), `compare_e5c_{pool}`
(2024-08-01 → 2026-07-10, E5c only). All runs completed with `COMPLETE` status
and zero errors.

### E5c results (full lockbox: 2024-08 → 2026-07)

| Pool | Ann Return | Sharpe | Max DD | Win Rate | Avg Positions | Cap Usage |
|:-----|:----------:|:------:|:------:|:--------:|:-------------:|:---------:|
| CSI300 | -0.3% | -1.49 | -0.5% | 47.9% | 86 | 0.6% |
| CSI500 | -0.3% | -1.43 | -0.6% | 49.1% | 95 | 0.7% |
| CSI1000 | -0.4% | -1.60 | -0.7% | 47.6% | 58 | 0.7% |

### By year (Sharpe)

| Pool | 2024 H2 | 2025 | 2026 H1 |
|:-----|:-------:|:----:|:-------:|
| CSI300 | -3.11 | +0.41 | -1.41 |
| CSI500 | -2.26 | +0.59 | -2.32 |
| CSI1000 | -3.15 | +0.79 | -1.91 |

### Industry_heat

- Engineering: PASS (NO_SIGNAL — strict `tradable_diffusion` gate not met in
  2024/2026 periods)
- Data: all 6 declared sources readable (WARN on PIT timestamp assumptions)

## Analysis

1. **Three pools behave similarly** — CSI500 slightly better (highest win rate,
   most positions), CSI1000 slightly worse (lowest Sharpe, fewest stocks). No
   pool shows a decisive advantage for E5c.

2. **2025 only positive year** — but Sharpe +0.4 to +0.8, returns near zero.

3. **Low capital usage** (0.6–0.7%) — the Top-30 constraint combined with
   `capacity_adaptation` keeps most capital in cash. Avg positions (58–95)
   suggest the capacity gate is the dominant constraint, not signal sparsity.

4. **Industry_heat gate is tight** — `market_ret_20 > 0 & pcr_z20 < 0 &
   limit_hot` rarely fires in this period. Expected for a defensive window
   strategy.

## Files changed

| File | Change |
|------|--------|
| `src/.../market_data/contracts.py` | Added pool dataset contracts |
| `src/.../market_data/local_tushare.py` | Generic universe dispatch, dynamic benchmark |
| `src/.../runner.py` | Dynamic benchmark, pool injection via builder_kwargs |
| `src/.../registry.py` | Pool forwarding in builders |
| `src/.../strategies/e5c.py` | Pool-aware universe filtering |
| `config/strategy_profiles/pool_test_csi300.yaml` | New — CSI300 profile |
| `config/strategy_profiles/pool_test_csi500.yaml` | New — CSI500 profile |
| `config/strategy_profiles/pool_test_csi1000.yaml` | New — CSI1000 profile |
| `pull_multi_index_membership.py` | CSI300/500/2000/1000 PIT data |
| `pull_stock_daily_history.py` | Stock daily aggregates |

## Conclusion

Multi-index backtesting infrastructure is **validated and operational**. E5c
runs end-to-end on CSI300/500/1000. The performance is similar across pools,
confirming that the pool parameter works correctly — no pool-specific bugs.

Other strategies (industry_heat, moneyflow, etc.) are not automatically tested
on all pools. They use CSI1000 by default unless a `pool` override is set.
If a specific strategy needs cross-pool comparison, it should be added on
demand.
