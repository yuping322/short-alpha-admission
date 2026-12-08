# Candidate queue — returns summary

Generated: `candidate_returns_20261208_104138`

## Status counts

- data_blocked: 18
- excluded: 8
- computed: 7
- card_evidence: 2

## All candidates

| strategy_id | status | total | sharpe | mdd | days | source |
|---|---:|---:|---:|---:|---:|---|
| `ETFRotation_Beta` | computed | 51.85% | 1.44 | -5.14% | 1924 | proxy_etf_macro_tsmom_10bp |
| `bbic_conditional_ic_top` | excluded | — | — | — | 0 | stoplist |
| `block_premium_event_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `cb_double_low_rotation_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `cgo_disposition_v1` | excluded | — | — | — | 0 | stoplist |
| `csi500_ind_pv_val_20d_v1` | card_evidence | 30.89% | 0.60 | — | 0 | strategy_card:csi500_ind_pv_val_20d_v1.yaml |
| `dt_strength_cross_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `e5c_core` | excluded | — | — | — | 0 | stoplist |
| `emac_conditional_ic_top` | excluded | — | — | — | 0 | stoplist |
| `etf_defense_momentum_no_equity` | data_blocked | — | — | — | 0 | error |
| `etf_multi_asset_macro_tsmom_v1` | computed | 42.52% | 1.22 | -5.32% | 1924 | tushare_cross_asset_simulate |
| `etf_rate_duration_rotation_v1` | computed | 15.93% | 1.24 | -4.67% | 1924 | tushare_cross_asset_simulate |
| `event_cancellation_buyback_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `event_distress_first_profit_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `event_insider_cluster_value_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `event_open_gap_recovery_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `g2_microstructure_bundle` | data_blocked | — | — | — | 0 | requires_local_pit |
| `g3_event_diffusion_bundle` | data_blocked | — | — | — | 0 | requires_local_pit |
| `index_rebalance_passive_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `limit_down_washout_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `macro_ah_premium_sniper_v1` | data_blocked | — | — | — | 0 | requires_local_pit |
| `macro_northbound_regime_v1` | computed | 20.06% | 0.27 | -18.51% | 1924 | tushare_moneyflow_hsgt |
| `panic_rebound_v1` | excluded | — | — | — | 0 | stoplist |
| `quality_cashflow_lowvol_v1` | excluded | — | — | — | 0 | stoplist |
| `slow_analyst_rev_uncrowded_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `slow_holder_count_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `small_cap_fusion_v1` | excluded | — | — | — | 0 | stoplist |
| `sniper_basis_etf_discount_v1` | computed | 22.88% | 0.32 | -20.54% | 1924 | tushare_cross_asset_simulate |
| `sniper_margin_liquidation_rebound_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `sniper_panic_pcr_breadth_v1` | card_evidence | 44.50% | 1.21 | -7.60% | 0 | strategy_card:sniper_panic_pcr_breadth_v1.yaml |
| `sniper_slow_bleed_first_yang_v1` | data_blocked | — | — | — | 0 | pit_missing |
| `strategy_lottery_limit20_v1` | computed | -4.27% | -0.14 | -15.93% | 1924 | tushare_limit_list_breadth_proxy |
| `strategy_sue_pead_sparse_v1` | computed | -5.64% | -0.34 | -6.56% | 1924 | tushare_fina_sample_proxy |
| `theme_temp_composite` | excluded | — | — | — | 0 | stoplist |
| `unlock_absorb_v1` | data_blocked | — | — | — | 0 | requires_local_pit |

## Notes

- **computed**: daily `net_return` from TuShare snapshot simulation, ETF defense backtest, or macro/factor proxy.
- **card_evidence**: strict replay metrics documented on strategy card (SHADOW sleeves); not re-simulated here.
- **data_blocked**: missing PIT tables (`UNBACKTESTED`); no fabricated returns.
- **excluded**: stoplist / C-tier; intentionally not run.
