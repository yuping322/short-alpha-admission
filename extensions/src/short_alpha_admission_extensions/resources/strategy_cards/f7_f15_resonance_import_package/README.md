# F7+F15 Resonance Strategy — Import Package

## Strategy Overview

**F7+F15 共振策略** 是一个基于量价共振的短线选股策略。

| Component | Factor | Role | Real Sharpe |
|:----------|:-------|:-----|:-----------:|
| F7 | close / ts_max(high, 252) | 52周新高动量 | 0.379 |
| F15 | buy_lg_vol / (buy_lg_vol + sell_lg_vol) | 大单资金流强度 | 0.393 |
| Resonance | F7 > 0 AND F15 > 0 | 量价共振降低假信号 | ~0.2-0.4(T+1修正) |

**Universe**: CSI1000 | **Selection**: Top 10/day | **Hold**: 5 trading days | **Entry**: next_vwap

## 8 Research Variants

| Version | Name | Key Feature | Implemented in Admission |
|:--------|:-----|:------------|:------------------------:|
| v1 | Pure baseline | F7>0 & F15>0, Top 10 | ✅ `build_f7_f15_resonance` |
| v2 | Enhanced params | Optimized thresholds | ❌ |
| v3 | Regime-aware | Market regime filter | ❌ |
| v4 | Low-beta filter | Beta constraint | ❌ (superseded by v8) |
| v5 | IM hedge v1 | Futures hedge | ❌ |
| v6 | IM hedge v2 | Improved hedge | ❌ |
| v7 | Enhanced hedge | Vol-weighted sizing | ❌ |
| v8 | Improved | **MA200 + low-beta** | ✅ `build_f7_f15_resonance_v8` |

## Code Locations in Admission System

| Artifact | Path |
|:---------|:-----|
| Strategy builder (v1) | `extensions/src/short_alpha_admission_extensions/strategies/f7_f15_resonance.py::build_f7_f15_resonance` |
| Strategy builder (v8) | `extensions/src/short_alpha_admission_extensions/strategies/f7_f15_resonance.py::build_f7_f15_resonance_v8` |
| Card (v1) | `strategy_cards/f7_f15_resonance.yaml` |
| Card (v8) | `strategy_cards/f7_f15_resonance_v8.yaml` |
| Registry | `src/short_alpha_admission/registry.py` (f7_f15_resonance, f7_f15_resonance_v8) |
| Config | Python preset `paper_roster_v1` (v8 weight=0.05; v1 retained as evidence) |
| Tests | `tests/test_f7_f15_strategy.py` (27 tests, all PASS) |
| Import package | `strategy_cards/f7_f15_resonance_import_package/` |

## Status

| Check | Status |
|:------|:-------|
| Registry | ✅ Registered |
| Builder | ✅ Implemented (v1 + v8) |
| Card | ✅ Created and validated |
| Tests | ✅ 27/27 PASS |
| Config | ✅ Enabled (weight=0.05) |
| Pipeline | ✅ f7_f15_onboarding_v1 completed |
| Admission Decision | Watch |
| Promotion | Pending lockbox combined pipeline run |

## Quick Start

### Run the strategy standalone
```bash
cd /path/to/short-alpha-admission
short-alpha-admission admission \
  --strategies f7_f15_resonance,f7_f15_resonance_v8 \
  --start 2025-01-01 --end 2026-07-10 \
  --run-id f7_f15_manual_check
```

### Run tests
```bash
.venv/bin/python -m pytest tests/test_f7_f15_strategy.py -v
```

### View pipeline results
Latest pipeline: `f7_f15_onboarding_v1` under `output/short_alpha_review/runs/`

## Known Limitations

1. **T+1 VWAP gap** consumes 50-70% of alpha: real Sharpe ~0.2-0.4
2. **High-Beta**: amplified losses in bear markets without MA200 filter
3. **MoneyFlow dependency**: only 669 days of data vs 1311 for stock_daily
4. **Capacity**: Top 10 selection limited to ~¥2M/day per stock at 2% participation
5. **Research v8 extra features** (IM hedge, volatility sizing) not ported

## Source

Research packages in qsearch root:
- `F7_F15_共振策略_完整资料包/`
- `F7_F15_共振策略_实盘验证包/`
- `F7_F15_共振策略_第三方验证包/`
