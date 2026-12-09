# Admission / Lockbox 证据：`ind_neutral_quality_cashflow_20d_v1`

- **Admission run 目录**：`/agent/repos/short-alpha-admission/var/short_alpha_review/runs/ind_neutral_qcf_evidence_tushare`
- **主场景**：`next_vwap_20bp_2pct` ｜ **压力场景**：`next_vwap_25bp_2pct`
- **Pure-alpha 总判定**：**FAIL**
- **Gate 3（相对 12 ACTIVE 残差相关）**：**FAIL** （mean=0.3930735299652676, max=0.8054654720176487）

## 分段回放（候选策略 standalone）

| 区间 | 交易日 | 有持仓日 | 资金利用率 | 复利净收益 | 周双边换手 | 最大回撤 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| research | 0 | 0 | 0.0% | — | — | — |
| validation | 80 | 20 | 25.0% | -2.88% | 1.00x | -3.73% |
| lockbox | 557 | 557 | 100.0% | -3.13% | 51.48x | -20.14% |
| admission_window | 637 | 577 | 90.6% | -5.92% | 52.48x | -20.14% |

## Pure-alpha 四门（stock / resident）

### pit_cost
```json
{
  "pass": true,
  "reason": "ok",
  "accounting": "apply_execution",
  "cost_bps": 20,
  "stress_cost_bps": 25
}
```

### turnover_or_frequency
```json
{
  "pass": false,
  "reason": "stress-cost sample is not profitable",
  "weekly_turnover": 0.3803145694589637,
  "stress_total": -0.08353288517292157,
  "positive_year_share": 0.6666666666666666,
  "years": {
    "2024": 0.03349429958408123,
    "2025": 0.01876090308942291,
    "2026": -0.1295646289591772
  },
  "profit_concentration": 0.4051762178197035
}
```

### dispersion
```json
{
  "pass": false,
  "reason": "residual correlation is too high",
  "mean": 0.3930735299652676,
  "max": 0.8054654720176487,
  "by_engine": {
    "cgo_disposition_v1_d15": 0.31622665045198467,
    "csi500_ind_pv_val_20d_v1": 0.8054654720176487,
    "industry_composite_rotation_v1": 0.45575032401727,
    "panic_rebound_v1": -0.15299605365637672,
    "pead_profit_gap_v1": 0.25908520030585164,
    "regime_continuous_allocation_v1": 0.5250863633940697,
    "regime_timing_sleeve_v1": 0.35215710168424535,
    "small_val_lowvol_rev_20d_v1": 0.7167783392476308,
    "sniper_panic_pcr_breadth_v1": -0.014743395834151088,
    "structure_repair_d15": 0.5185805385989509,
    "sue_pead_v1": 0.3737760337613772,
    "val_lowvol_liquid_20d_v1": 0.5617157855947097
  }
}
```

### pure_alpha
```json
{
  "pass": false,
  "reason": "five PIT factors are not in the snapshot"
}
```

## Gate 3：按引擎残差相关（stress 场景）

| 引擎 ID | 残差相关 |
| :--- | ---: |
| `csi500_ind_pv_val_20d_v1` | 0.805 |
| `small_val_lowvol_rev_20d_v1` | 0.717 |
| `val_lowvol_liquid_20d_v1` | 0.562 |
| `regime_continuous_allocation_v1` | 0.525 |
| `structure_repair_d15` | 0.519 |
| `industry_composite_rotation_v1` | 0.456 |
| `sue_pead_v1` | 0.374 |
| `regime_timing_sleeve_v1` | 0.352 |
| `cgo_disposition_v1_d15` | 0.316 |
| `pead_profit_gap_v1` | 0.259 |
| `sniper_panic_pcr_breadth_v1` | -0.015 |
| `panic_rebound_v1` | -0.153 |

## 与 12 ACTIVE 的重叠（overlap_risk_board 子集）

| 对照引擎 | PnL相关(both active) | 同跌日 Jaccard | 持仓 Jaccard |
| :--- | ---: | ---: | ---: |
| `csi500_ind_pv_val_20d_v1` | 0.936 | 0.568 | 0.025 |
| `sue_pead_v1` | 0.892 | 0.356 | 0.009 |
| `industry_composite_rotation_v1` | 0.874 | 0.429 | 0.009 |
| `regime_timing_sleeve_v1` | 0.845 | 0.154 | 0.011 |
| `pead_profit_gap_v1` | 0.829 | 0.271 | 0.011 |
| `cgo_disposition_v1_d15` | 0.823 | 0.356 | 0.006 |
| `small_val_lowvol_rev_20d_v1` | 0.814 | 0.415 | 0.007 |
| `structure_repair_d15` | 0.787 | 0.419 | 0.009 |
| `regime_continuous_allocation_v1` | 0.731 | 0.333 | 0.019 |
| `sniper_panic_pcr_breadth_v1` | 0.616 | 0.057 | 0.002 |
| `val_lowvol_liquid_20d_v1` | 0.469 | 0.261 | 0.011 |
| `panic_rebound_v1` | 0.198 | 0.000 | 0.000 |
