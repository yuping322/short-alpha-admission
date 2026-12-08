# Pure Alpha candidate pipeline — candidate_pipeline_20261208_092626

Queue: `resources/candidate_queue/candidate_queue.csv`

## Tier1 event formula smoke

```json
{
  "pass": true,
  "mode": "tushare",
  "start": "2023-01-01",
  "end": "2026-12-08",
  "bar_rows": 9520,
  "symbols": 10,
  "slow_bleed_rows": 3,
  "distress_rows": 0
}
```

## Cross-asset Tier2/3

exit_code=0

- **etf_multi_asset_macro_tsmom_v1_biweekly_gate**: verdict=PASS gates={'pit_cost': True, 'turnover_or_frequency': True, 'dispersion': True, 'pure_alpha': True}
- **etf_multi_asset_macro_tsmom_v1_monthly_gate**: verdict=PASS gates={'pit_cost': True, 'turnover_or_frequency': True, 'dispersion': True, 'pure_alpha': True}
- **etf_rate_duration_rotation_v1_biweekly_gate**: verdict=PASS gates={'pit_cost': True, 'turnover_or_frequency': True, 'dispersion': True, 'pure_alpha': True}
- **etf_rate_duration_rotation_v1_weekly_gate**: verdict=PASS gates={'pit_cost': True, 'turnover_or_frequency': True, 'dispersion': True, 'pure_alpha': True}
- **sniper_basis_etf_discount_v1_hold7_gate**: verdict=FAIL gates={'pit_cost': True, 'turnover_or_frequency': False, 'dispersion': True, 'pure_alpha': False}

## Per-candidate status

| strategy_id | tier_hint | status | tier1 |
|---|---:|---|---|
| `ETFRotation_Beta` | A | tier1_ok_data_blocked | tier1_ok |
| `bbic_conditional_ic_top` | C | tier1_fail | stoplist_or_C_tier |
| `block_premium_event_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `cb_double_low_rotation_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `cgo_disposition_v1` | C | tier1_fail | stoplist_or_C_tier |
| `csi500_ind_pv_val_20d_v1` | shadow | shadow_baseline | tier1_ok |
| `dt_strength_cross_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `e5c_core` | C | tier1_fail | stoplist_or_C_tier |
| `emac_conditional_ic_top` | C | tier1_fail | stoplist_or_C_tier |
| `etf_defense_momentum_no_equity` | A | tier1_ok_data_blocked | tier1_ok |
| `etf_multi_asset_macro_tsmom_v1` | A | tier3_gate_pass | tier1_ok |
| `etf_rate_duration_rotation_v1` | B | tier3_gate_pass | tier1_ok |
| `event_cancellation_buyback_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `event_distress_first_profit_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `event_insider_cluster_value_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `event_open_gap_recovery_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `g2_microstructure_bundle` | B | tier1_ok_data_blocked | tier1_ok |
| `g3_event_diffusion_bundle` | B | tier1_ok_data_blocked | tier1_ok |
| `index_rebalance_passive_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `limit_down_washout_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `macro_ah_premium_sniper_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `macro_northbound_regime_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `panic_rebound_v1` | C | tier1_fail | stoplist_or_C_tier |
| `quality_cashflow_lowvol_v1` | C | tier1_fail | stoplist_or_C_tier |
| `slow_analyst_rev_uncrowded_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `slow_holder_count_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `small_cap_fusion_v1` | C | tier1_fail | stoplist_or_C_tier |
| `sniper_basis_etf_discount_v1` | A | tier2_or_gate_fail | tier1_ok |
| `sniper_margin_liquidation_rebound_v1` | B | tier1_ok_data_blocked | tier1_ok |
| `sniper_panic_pcr_breadth_v1` | A | tier1_ok_data_blocked | tier1_ok |
| `sniper_slow_bleed_first_yang_v1` | A | tier1_ok_pending_replay | tier1_ok |
| `strategy_lottery_limit20_v1` | A | tier1_ok_av2_strategy_pending | tier1_ok |
| `strategy_sue_pead_sparse_v1` | A | tier1_ok_av2_strategy_pending | tier1_ok |
| `theme_temp_composite` | C | tier1_fail | stoplist_or_C_tier |
| `unlock_absorb_v1` | B | tier1_ok_data_blocked | tier1_ok |

## UNBACKTESTED blockers (SAA formulas)

- `sniper_margin_liquidation_rebound_v1`: 没有带公告时点的两融余额日频 PIT，公式在 margin_liquidation_rebound，没有回测。
- `sniper_slow_bleed_first_yang_v1`: 没有接到 replay_event_snipers 的整手成交，公式在 slow_bleed_first_yang，没有回测。
- `event_cancellation_buyback_v1`: 没有回购目的和公告日的历史 PIT，公式在 cancellation_buybacks，没有回测。
- `event_distress_first_profit_v1`: 没有带公告日的连续报告期净利润，公式在 distress_first_profit，没有回测。
- `slow_holder_count_v1`: 没有股东户数公告日和当时总市值，公式在 holder_count_decline，没有回测。
- `cb_double_low_rotation_v1`: 没有历史时点的转股价和转股价值，double_low 不能回填当前溢价。
- `slow_analyst_rev_uncrowded_v1`: 没有带公告日的一致预期 EPS 序列，analyst_revision_acceleration 没有回测。
- `event_insider_cluster_value_v1`: 公开增持没有独立公告时间，也没有进入 replay_event_snipers，Gate 1 不通过。
